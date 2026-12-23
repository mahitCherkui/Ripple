package server

import (
	"encoding/json"
	"fmt"
	"math"
	"net/http"
	"runtime"
	"slices"
	"sort"
	"strconv"
	"sync"

	"ripple/engine/delay"
	"ripple/engine/events"
	"ripple/engine/netw"
	"ripple/engine/rely"
	"ripple/engine/route"
	"ripple/engine/sim"
)

type obj = map[string]any

func r3(x float64) float64 { return math.Round(x*1000) / 1000 }
func r1(x float64) float64 { return math.Round(x*10) / 10 }

func (s *Server) health(*http.Request) (any, error) {
	m := s.live.Load()
	// ages are taken now, not from the last picture: a stuck refresh must show
	now := s.Clock()
	_, newest := s.Log.Bounds()
	age, behind := now-newest, now-m.now
	unmatched := 0
	for _, b := range m.buses {
		if b.Index < 0 {
			unmatched++
		}
	}
	status := "ok"
	switch {
	case behind > 60:
		status = "refresh_failing"
	case age > 300:
		status = "feed_stale"
	case m.noService:
		status = "no_timetable_for_today"
	case unmatched*5 > len(m.buses) && len(m.buses) > 10:
		status = "timetable_mismatch"
	}
	stale, _ := s.stale.Load().(string)
	return obj{"status": status, "update_problem": stale, "now": now, "feed_age_s": age, "refresh_age_s": behind, "buses_not_in_timetable": unmatched, "buses": len(m.buses), "service_date": m.day.net.Date,
		"events_stored": s.Log.Len(), "trained_on": m.day.model.TrainedOn, "trips_today": len(m.day.net.Trips)}, nil
}

type busOut struct {
	Vehicle  string  `json:"vehicle"`
	Trip     string  `json:"trip"`
	Route    string  `json:"route"`
	Headsign string  `json:"headsign"`
	Lat      float64 `json:"lat"`
	Lon      float64 `json:"lon"`
	DelayS   *int32  `json:"delay_s"`
	AgeS     int64   `json:"age_s"`
	Waiting  bool    `json:"waiting,omitempty"`
}

func (s *Server) vehicles(m *moment) any {
	n := m.day.net
	out := make([]busOut, 0, len(m.buses))
	for _, b := range m.buses {
		x := busOut{Vehicle: b.Vehicle, Trip: b.Trip, Lat: math.Round(float64(b.Lat)*1e5) / 1e5, Lon: math.Round(float64(b.Lon)*1e5) / 1e5, AgeS: m.now - b.TS}
		if b.Index >= 0 {
			t := &n.Trips[b.Index]
			d := b.Delay
			x.Route, x.Headsign, x.Waiting = n.Routes[t.Route].Short, t.Headsign, b.Sched <= t.Dep[0]
			if d > -1800 && d < 7200 {
				x.DelayS = &d
			}
		}
		out = append(out, x)
	}
	return obj{"kind": "observed", "now": m.now, "feed_age_s": m.feedAge, "buses": out}
}

func (s *Server) network(*http.Request) (any, error) { return s.live.Load().day.drawing() }

func draw(d *day) (json.RawMessage, error) {
	n := d.net
	// the two busiest patterns of each route draw it well enough
	most := map[int32]map[string]int{}
	for i := range n.Trips {
		t := &n.Trips[i]
		if most[t.Route] == nil {
			most[t.Route] = map[string]int{}
		}
		most[t.Route][t.Shape]++
	}
	want := map[string]bool{}
	for _, m := range most {
		var ids []string
		for k := range m {
			ids = append(ids, k)
		}
		sort.Slice(ids, func(a, b int) bool { return m[ids[a]] > m[ids[b]] || (m[ids[a]] == m[ids[b]] && ids[a] < ids[b]) })
		for _, k := range ids[:min(2, len(ids))] {
			want[k] = true
		}
	}
	shapes, err := netw.Shapes(d.gtfs, want)
	if err != nil {
		return nil, err
	}
	routes := []obj{}
	for i, r := range n.Routes {
		if most[int32(i)] == nil {
			continue
		}
		lines := [][][2]float64{}
		for k := range most[int32(i)] {
			if l := shapes[k]; l != nil {
				lines = append(lines, l)
			}
		}
		routes = append(routes, obj{"id": r.Short, "name": r.Long, "color": "#" + r.Color, "lines": lines})
	}
	sort.Slice(routes, func(a, b int) bool {
		x, _ := strconv.Atoi(routes[a]["id"].(string))
		y, _ := strconv.Atoi(routes[b]["id"].(string))
		return x < y
	})
	stops := []obj{}
	for i, x := range n.Stops {
		if len(n.AtStop[i]) > 0 {
			stops = append(stops, obj{"id": x.ID, "name": x.Name, "lat": x.Lat, "lon": x.Lon})
		}
	}
	out := obj{"service_date": n.Date, "midnight": n.Midnight, "routes": routes, "stops": stops, "trips": len(n.Trips)}
	b, err := json.Marshal(out)
	if err != nil {
		return nil, err
	}
	return json.RawMessage(b), nil
}

type place struct {
	Lat float64 `json:"lat"`
	Lon float64 `json:"lon"`
}

func (p place) check() error {
	if !(p.Lat > 29.5 && p.Lat < 31.2 && p.Lon > -98.7 && p.Lon < -96.8) {
		return bad("That place is outside the Austin area.")
	}
	return nil
}

type tripReq struct {
	From       place   `json:"from"`
	To         place   `json:"to"`
	Depart     int64   `json:"depart"`
	Deadline   int64   `json:"deadline"`
	Confidence float64 `json:"confidence"`
	Objective  string  `json:"objective"`
	MaxWalkM   float64 `json:"max_walk_m"`
}

// at gives the network picture to plan with at a moment: the live one today, the timetable on
// other days.
func (s *Server) at(unix int64) (*moment, error) {
	m := s.live.Load()
	if unix == 0 || s.date(unix) == m.day.net.Date {
		return m, nil
	}
	if unix < m.now-3600 || unix > m.now+60*86400 {
		return nil, bad("Pick a time within the next 60 days.")
	}
	d, err := s.Day(s.date(unix))
	if err != nil {
		return nil, bad("No service is published for that day.")
	}
	// just after midnight tomorrow, tonight's late buses are still running: carry them over
	var buses []events.Bus
	shift := int32(d.net.Midnight - m.day.net.Midnight)
	if shift > 0 && shift < 2*86400 {
		for _, b := range m.buses {
			if b.Index < 0 || m.day.net.Trips[b.Index].PrevDay {
				continue
			}
			if id, ok := d.net.FindTrip(m.day.net.Trips[b.Index].ID, true); ok {
				b.Index, b.Sched = id, b.Sched-shift
				buses = append(buses, b)
			}
		}
	}
	// "now" stays the real present: draws are conditioned on what has not happened by now
	return s.moment(d, buses, m.now), nil
}

func (s *Server) request(r *http.Request) (tripReq, route.Query, error) {
	var q tripReq
	if err := body(r, &q); err != nil {
		return q, route.Query{}, err
	}
	if err := q.From.check(); err != nil {
		return q, route.Query{}, err
	}
	if err := q.To.check(); err != nil {
		return q, route.Query{}, err
	}
	if q.MaxWalkM == 0 {
		q.MaxWalkM = 800
	}
	q.MaxWalkM = min(max(q.MaxWalkM, 200), netw.AccessM*1.5)
	return q, route.Query{}, nil
}

func (s *Server) walks(n *netw.Network, q tripReq) (route.Query, error) {
	rq := route.Query{Access: n.Near(q.From.Lat, q.From.Lon, q.MaxWalkM), Egress: n.Near(q.To.Lat, q.To.Lon, q.MaxWalkM)}
	if len(rq.Access) == 0 {
		return rq, bad("No stop is within walking distance of the start.")
	}
	if len(rq.Egress) == 0 {
		return rq, bad("No stop is within walking distance of the destination.")
	}
	return rq, nil
}

type legOut struct {
	Route        string       `json:"route"`
	Headsign     string       `json:"headsign"`
	Trip         string       `json:"trip"`
	Board        string       `json:"board"`
	Alight       string       `json:"alight"`
	Scheduled    int64        `json:"scheduled"`
	Expected     int64        `json:"expected"`
	Arrive       int64        `json:"arrive"`
	Live         bool         `json:"live"`
	Miss         float64      `json:"miss_probability"`
	WalkBeforeS  int32        `json:"walk_before_s"`
	Path         [][2]float64 `json:"path"`
	NextOptions  []int64      `json:"next_options"`
	NextOptionOn []string     `json:"next_option_routes"`
}

func (s *Server) planOut(m *moment, p *rely.Plan, hasDeadline bool) obj {
	n := m.day.net
	z := n.Midnight
	legs := []legOut{}
	for i, l := range p.Journey.Legs {
		t := &n.Trips[l.Trip]
		x := m.planner.TT.Times(l.Trip)
		st := n.Patterns[t.Pattern].Stops
		_, live := m.view.Obs[l.Trip]
		w := p.Journey.Access
		if i > 0 {
			w = p.Journey.Walks[i-1]
		}
		o := legOut{Route: n.Routes[t.Route].Short, Headsign: t.Headsign, Trip: t.ID, Board: n.Stops[st[l.Board]].Name, Alight: n.Stops[st[l.Alight]].Name,
			Scheduled: z + int64(t.Dep[l.Board]), Expected: z + int64(x.Dep[l.Board]), Arrive: z + int64(x.Arr[l.Alight]),
			Live: live, Miss: r3(p.Miss[i]), WalkBeforeS: w, NextOptions: []int64{}, NextOptionOn: []string{}}
		for k := l.Board; k <= l.Alight; k++ {
			o.Path = append(o.Path, [2]float64{n.Stops[st[k]].Lon, n.Stops[st[k]].Lat})
		}
		for _, a := range m.planner.Alternatives(l) { // the backup if this bus is missed
			if d := m.planner.TT.Times(a.Trip).Dep[a.Board]; a.Trip != l.Trip && d > x.Dep[l.Board] && len(o.NextOptions) < 2 {
				o.NextOptions = append(o.NextOptions, z+int64(d))
				o.NextOptionOn = append(o.NextOptionOn, n.Routes[n.Trips[a.Trip].Route].Short)
			}
		}
		legs = append(legs, o)
	}
	out := obj{"kind": "predicted", "legs": legs, "transfers": len(legs) - 1, "walk_s": p.WalkS, "egress_s": p.Journey.Egress,
		"arrive_low": z + int64(p.P10), "arrive": z + int64(p.P50), "arrive_high": z + int64(p.P90), "arrive_mean": z + int64(p.Mean),
		"worst_tenth": z + int64(p.CVaR90), "transfer_risk": r3(p.TransferRisk()), "stranded": r3(p.Stranded),
		"extra_if_missed_s": math.Round(max(0, p.BackupS)),
		"leave_by":          z + int64(m.planner.LeaveBy(p))}
	if hasDeadline {
		out["on_time"] = r3(p.OnTime)
	}
	return out
}

func (s *Server) plan(r *http.Request) (any, error) {
	q, _, err := s.request(r)
	if err != nil {
		return nil, err
	}
	m, err := s.at(q.Depart)
	if err != nil {
		return nil, err
	}
	rq, err := s.walks(m.day.net, q)
	if err != nil {
		return nil, err
	}
	z := m.day.net.Midnight
	rq.Depart = int32(max(q.Depart, m.now) - z)
	has := q.Deadline > 0
	if has && (q.Deadline < z || q.Deadline > z+3*86400) {
		return nil, bad("The deadline must be on the same day as the trip.")
	}
	dl := int32(q.Deadline - z)
	if !has {
		dl = math.MaxInt32
	}
	walkOnly := netw.WalkSecs(netw.Dist(q.From.Lat, q.From.Lon, q.To.Lat, q.To.Lon))
	ps := m.planner.Plans(rq, dl)
	out := obj{"now": m.now, "feed_age_s": m.feedAge, "walk_only_s": walkOnly, "plans": []obj{}, "service_date": m.day.net.Date}
	if len(ps) == 0 {
		return out, nil
	}
	fast := rely.Pick(ps, rely.Fastest)
	labels := map[int][]string{}
	for _, o := range rely.Objectives {
		if o == rely.OnTime && !has {
			continue
		}
		k := rely.Pick(ps, o)
		labels[k] = append(labels[k], o)
	}
	obv := q.Objective
	if obv == "" {
		obv = rely.Fastest
		if has {
			obv = rely.OnTime
		}
	}
	known := false
	for _, o := range rely.Objectives {
		known = known || o == obv
	}
	if !known {
		return nil, bad("Unknown objective %q.", obv)
	}
	pick := rely.Pick(ps, obv)
	list := []obj{}
	add := func(i int) {
		x := s.planOut(m, &ps[i], has)
		x["best_for"], x["why"], x["recommended"] = labels[i], rely.Explain(&ps[i], &ps[fast], has), i == pick
		if labels[i] == nil {
			x["best_for"] = []string{}
		}
		list = append(list, x)
	}
	add(pick)
	for i := range ps {
		if i != pick && len(list) < 6 && (i == fast || len(labels[i]) > 0) {
			add(i)
		}
	}
	out["plans"] = list
	return out, nil
}

func (s *Server) arriveBy(r *http.Request) (any, error) {
	q, _, err := s.request(r)
	if err != nil {
		return nil, err
	}
	if q.Deadline == 0 {
		return nil, bad("A deadline is needed.")
	}
	if q.Confidence == 0 {
		q.Confidence = 0.95
	}
	if !(q.Confidence >= 0.5 && q.Confidence <= 0.99) {
		return nil, bad("Confidence must be between 50%% and 99%%.")
	}
	m, err := s.at(q.Deadline)
	if err != nil {
		return nil, err
	}
	rq, err := s.walks(m.day.net, q)
	if err != nil {
		return nil, err
	}
	z := m.day.net.Midnight
	dl := int32(q.Deadline - z)
	early := max(dl-3*3600, int32(m.now-z))
	if dl <= early {
		return nil, bad("That deadline has passed.")
	}
	tried, ok := m.planner.ArriveBy(rq, dl, q.Confidence, early)
	curve := []obj{}
	best := -1
	for i, t := range tried {
		if len(curve) == 0 && t.Plan.OnTime < 0.005 {
			continue // too late to matter
		}
		curve = append(curve, obj{"leave": z + int64(t.Depart), "on_time": r3(t.Plan.OnTime)})
		if best < 0 || t.Plan.OnTime > tried[best].Plan.OnTime {
			best = i
		}
	}
	out := obj{"kind": "predicted", "reached": ok, "confidence": q.Confidence, "curve": curve, "now": m.now, "deadline": q.Deadline}
	if best >= 0 {
		if ok {
			best = len(tried) - 1
		}
		p := s.planOut(m, &tried[best].Plan, true)
		out["plan"] = p
		// the departure whose chance is shown, not a later one that would only just catch the bus
		p["leave_by"] = z + int64(tried[best].Depart)
		out["leave_by"] = p["leave_by"]
	}
	return out, nil
}

// reach answers "how far can I get?" as a grid of walking minutes around every stop reached.
func (s *Server) reach(r *http.Request) (any, error) {
	var q struct {
		From       place   `json:"from"`
		Depart     int64   `json:"depart"`
		Mode       string  `json:"mode"`
		Confidence float64 `json:"confidence"`
		Minutes    int     `json:"minutes"`
	}
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if err := q.From.check(); err != nil {
		return nil, err
	}
	m, err := s.at(q.Depart)
	if err != nil {
		return nil, err
	}
	n := m.day.net
	dep := int32(max(q.Depart, m.now) - n.Midnight)
	if q.Minutes == 0 {
		q.Minutes = 60
	}
	q.Minutes = min(max(q.Minutes, 10), 60)
	rq := route.Query{Depart: dep, Access: n.Near(q.From.Lat, q.From.Lon, netw.AccessM)}
	if len(rq.Access) == 0 {
		return nil, bad("No stop is within walking distance.")
	}
	var at []int32
	kind := "predicted"
	switch q.Mode {
	case "scheduled":
		at, kind = m.day.tt.Reach(rq), "scheduled"
	case "", "expected":
		at = m.planner.TT.Reach(rq)
	case "confident":
		if q.Confidence == 0 {
			q.Confidence = 0.9
		}
		if !(q.Confidence >= 0.5 && q.Confidence <= 0.95) {
			return nil, bad("Confidence must be between 50%% and 95%%.")
		}
		at = s.confident(m, rq, q.Confidence, int32(q.Minutes)*60)
	default:
		return nil, bad("Mode must be scheduled, expected or confident.")
	}
	cells, km2, stops := grid(n, q.From, at, dep, q.Minutes)
	return obj{"kind": kind, "mode": q.Mode, "depart": n.Midnight + int64(dep), "cells": cells, "cell_m": cellM, "area_km2": km2, "stops": stops}, nil
}

// confident samples futures of the network and keeps, per stop, the time met in the wanted share
// of them. Each future is routed with hindsight, so this is what a rider who always picks the
// right bus can count on: an upper bound on reach.
func (s *Server) confident(m *moment, rq route.Query, want float64, horizon int32) []int32 {
	const futures = 40
	n := m.day.net
	var ids []int32
	stops := 0
	for i := range n.Trips {
		if t := &n.Trips[i]; t.Start() <= rq.Depart+horizon && t.End() >= rq.Depart-netw.MaxLateS && !m.view.Cancelled[int32(i)] {
			ids = append(ids, int32(i))
			stops += len(t.Arr)
		}
	}
	all := make([][]int32, futures)
	var wg sync.WaitGroup
	sem := make(chan struct{}, max(1, runtime.GOMAXPROCS(0)/2))
	for d := range futures {
		wg.Add(1)
		go func() {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()
			ch := make(map[int32]route.Times, len(ids)+len(m.view.Cancelled))
			for id := range m.view.Cancelled {
				ch[id] = route.Times{}
			}
			buf := make([]int32, 2*stops) // one block per future, not two per trip
			for _, id := range ids {
				t := &n.Trips[id]
				k := len(t.Arr)
				x := route.Times{Arr: buf[:k:k], Dep: buf[k : 2*k : 2*k]}
				buf = buf[2*k:]
				last := int32(math.MinInt32)
				for k := range t.Arr {
					x.Arr[k] = max(last, m.view.Time(id, t.Arr[k], d))
					x.Dep[k] = x.Arr[k] + t.Dep[k] - t.Arr[k]
					last = x.Dep[k]
				}
				ch[id] = x
			}
			all[d] = m.day.tt.With(ch).Reach(rq)
		}()
	}
	wg.Wait()
	out := make([]int32, len(n.Stops))
	col := make([]int32, futures)
	for st := range out {
		for d := range all {
			col[d] = all[d][st]
		}
		sort.Slice(col, func(a, b int) bool { return col[a] < col[b] })
		out[st] = col[min(futures-1, int(math.Ceil(want*futures))-1)]
	}
	return out
}

const cellM = 250.0

func grid(n *netw.Network, from place, at []int32, dep int32, minutes int) (cells [][3]float64, km2 map[string]float64, stops map[string]int) {
	dLat := cellM / 111320.0
	dLon := dLat / math.Cos(from.Lat*math.Pi/180)
	best := map[[2]int]float64{}
	paint := func(lat, lon float64, secs int32) {
		left := float64(int32(minutes)*60 - secs)
		if left < 0 {
			return
		}
		rad := min(left*netw.WalkMps/netw.Detour, netw.AccessM)
		k := int(rad/cellM) + 1
		cy, cx := int(math.Floor(lat/dLat)), int(math.Floor(lon/dLon))
		for y := cy - k; y <= cy+k; y++ {
			for x := cx - k; x <= cx+k; x++ {
				d := netw.Dist(lat, lon, (float64(y)+.5)*dLat, (float64(x)+.5)*dLon)
				if d > rad+cellM/2 {
					continue
				}
				v := float64(secs+netw.WalkSecs(d)) / 60
				if v > float64(minutes) {
					continue
				}
				if o, ok := best[[2]int{y, x}]; !ok || v < o {
					best[[2]int{y, x}] = v
				}
			}
		}
	}
	paint(from.Lat, from.Lon, 0)
	marks := []int{10, 20, 30, 45, 60}
	km2, stops = map[string]float64{}, map[string]int{}
	for i, a := range at {
		if a < route.Inf {
			paint(n.Stops[i].Lat, n.Stops[i].Lon, a-dep)
			for _, k := range marks {
				if k <= minutes && a-dep <= int32(k)*60 {
					stops[strconv.Itoa(k)]++
				}
			}
		}
	}
	for k, v := range best {
		cells = append(cells, [3]float64{math.Round((float64(k[1])+.5)*dLon*1e5) / 1e5, math.Round((float64(k[0])+.5)*dLat*1e5) / 1e5, math.Ceil(v)})
		for _, x := range marks {
			if x <= minutes && v <= float64(x) {
				km2[strconv.Itoa(x)] += cellM * cellM / 1e6
			}
		}
	}
	for k := range km2 {
		km2[k] = r1(km2[k])
	}
	sort.Slice(cells, func(a, b int) bool {
		if cells[a][1] != cells[b][1] {
			return cells[a][1] < cells[b][1]
		}
		return cells[a][0] < cells[b][0]
	})
	return
}

type eventReq struct {
	Kind    string  `json:"kind"`
	Route   string  `json:"route"`
	Trip    string  `json:"trip"`
	Lat     float64 `json:"lat"`
	Lon     float64 `json:"lon"`
	RadiusM float64 `json:"radius_m"`
	From    int64   `json:"from"`
	To      int64   `json:"to"`
	Value   float64 `json:"value"`
}

type scenReq struct {
	At     int64      `json:"at"` // any moment of the service day to simulate
	Seed   uint64     `json:"seed"`
	Runs   int        `json:"runs"`
	Events []eventReq `json:"events"`
}

func (s *Server) events(d *day, es []eventReq) ([]sim.Event, error) {
	n := d.net
	var out []sim.Event
	for _, e := range es {
		x := sim.Event{Kind: e.Kind, Route: -1, Trip: -1, Lat: e.Lat, Lon: e.Lon, Radius: e.RadiusM, Value: e.Value,
			From: int32(e.From - n.Midnight), To: int32(e.To - n.Midnight)}
		if e.From == 0 {
			return nil, bad("Every event needs a start time.")
		}
		if e.To == 0 {
			x.To = 30 * 3600
		}
		if e.Route != "" {
			r, ok := d.routes[e.Route]
			if !ok {
				return nil, bad("There is no route %s.", e.Route)
			}
			x.Route = r
		}
		if e.Kind == sim.Late || e.Kind == sim.Breakdown {
			if e.Trip != "" {
				id, ok := n.FindTrip(e.Trip, false)
				// after midnight a trip still on the road is last night's run, not tonight's
				if old, on := n.FindTrip(e.Trip, true); on && n.Trips[old].End()+netw.MaxLateS > x.From && (!ok || n.Trips[id].Start() > x.From) {
					id, ok = old, true
				}
				if !ok {
					return nil, bad("That trip does not run on this day.")
				}
				x.Trip = id
			} else if x.Route >= 0 { // the route's bus nearest the middle of its trip at that time
				best := int32(math.MaxInt32)
				for i := range n.Trips {
					t := &n.Trips[i]
					if t.Route == x.Route && t.Start() <= x.From && t.End() > x.From {
						if d := abs(t.Start() + (t.End()-t.Start())/3 - x.From); d < best {
							best, x.Trip = d, int32(i)
						}
					}
				}
				if x.Trip < 0 {
					return nil, bad("Route %s has no bus on the road at that time.", e.Route)
				}
			}
		}
		out = append(out, x)
	}
	return out, nil
}

func abs(x int32) int32 {
	if x < 0 {
		return -x
	}
	return x
}

func (s *Server) scenario(r *http.Request) (any, error) {
	var q scenReq
	if err := body(r, &q); err != nil {
		return nil, err
	}
	if q.At == 0 {
		q.At = s.live.Load().now
	}
	if q.Runs == 0 {
		q.Runs = 32
	}
	if now := s.live.Load().now; q.At < now-30*86400 || q.At > now+60*86400 {
		return nil, bad("Pick a day within the next 60 days.")
	}
	d, err := s.Day(s.date(q.At))
	if err != nil {
		return nil, bad("No service is published for that day.")
	}
	es, err := s.events(d, q.Events)
	if err != nil {
		return nil, err
	}
	key := fmt.Sprintf("scenario|%d|%d|%d|%+v", d.gen, q.Seed, q.Runs, es)
	if v, ok := s.cache.get(key); ok {
		return v, nil
	}
	leave, err := s.enter(r.Context(), s.sims)
	if err != nil {
		return nil, err
	}
	defer leave()
	if v, ok := s.cache.get(key); ok {
		return v, nil
	}
	tw := d.twin
	if q.Seed != 0 && q.Seed != tw.Seed {
		x := &sim.Twin{Net: d.net, Model: d.model, Seed: q.Seed, Conns: tw.Conns}
		tw = x.Live(nil, nil)
	}
	rep, err := tw.Study(es, q.Runs)
	if err != nil {
		return nil, bad("%v", err)
	}
	out := s.reportOut(d, rep, es, es[0].From+1800)
	b, err := json.Marshal(out)
	if err != nil {
		return nil, err
	}
	s.cache.put(key, json.RawMessage(b))
	return json.RawMessage(b), nil
}

// cascade isolates what one late bus is causing right now: the network from its present state,
// with and without that bus's delay.
func (s *Server) cascade(r *http.Request) (any, error) {
	m := s.live.Load()
	n := m.day.net
	// a daily trip has the same id yesterday and today: take the one that is on the road
	id, ok := n.FindTrip(r.URL.Query().Get("trip"), true)
	o, seen := m.view.Obs[id]
	if !ok || !seen {
		id, ok = n.FindTrip(r.URL.Query().Get("trip"), false)
		o, seen = m.view.Obs[id]
	}
	if !ok || !seen {
		return nil, apiError{http.StatusNotFound, "That bus is not on the road right now."}
	}
	if o.Delay < 120 {
		return obj{"trip": n.Trips[id].ID, "delay_s": o.Delay, "on_time": true}, nil
	}
	if v, ok := m.cascades.Load(id); ok {
		return v, nil
	}
	leave, err := s.enter(r.Context(), s.sims)
	if err != nil {
		return nil, err
	}
	defer leave()
	if v, ok := m.cascades.Load(id); ok { // finished while this one waited
		return v, nil
	}
	v, err := s.ripple(m, id, o)
	if err == nil {
		m.cascades.Store(id, v)
	}
	return v, err
}

func (s *Server) ripple(m *moment, id int32, o delay.Obs) (any, error) {
	n := m.day.net
	obs := make(map[int32]delay.Obs, len(m.view.Obs))
	for k, v := range m.view.Obs {
		obs[k] = v
	}
	obs[id] = delay.Obs{Sched: o.Sched, Delay: 0, Age: o.Age}
	e := []sim.Event{{Kind: sim.Late, Trip: id, Route: -1, From: -6 * 3600, To: 30 * 3600, Value: float64(o.Delay)}}
	rep, err := m.day.twin.Live(obs, m.view.Cancelled).Study(e, 32)
	if err != nil {
		return nil, err
	}
	// the study counts from the event's start; a rider wants minutes from now
	past := float64(m.now-n.Midnight-int64(e[0].From)) / 60
	rep.RecoveryMin, rep.RecoveryHigh = max(0, rep.RecoveryMin-past), max(0, rep.RecoveryHigh-past)
	out := s.reportOut(m.day, rep, e, int32(m.now-n.Midnight))
	out["trip"], out["delay_s"], out["route"] = n.Trips[id].ID, o.Delay, n.Routes[n.Trips[id].Route].Short
	b, err := json.Marshal(out)
	return json.RawMessage(b), err
}

const mapTrips = 400

func (s *Server) reportOut(d *day, rep *sim.Report, es []sim.Event, at int32) obj {
	n := d.net
	z := n.Midnight
	hits := []obj{}
	for i, h := range rep.Hits {
		if i == mapTrips {
			break
		}
		t := &n.Trips[h.Trip]
		x := obj{"trip": t.ID, "route": n.Routes[t.Route].Short, "headsign": t.Headsign, "probability": r3(h.Prob), "added_s": math.Round(h.AddedS),
			"lost": r3(h.Cancelled), "cause": h.Cause.Kind, "depth": h.Cause.Depth}
		if h.Cause.From >= 0 && int(h.Cause.From) < len(n.Trips) {
			x["from_trip"] = n.Trips[h.Cause.From].ID
		}
		if h.First < sim.Never {
			x["first"] = z + int64(h.First)
		}
		// one typical simulated future, for the animation: [time, lon, lat, added delay], -1 when lost
		ex, base := rep.Example, rep.ExampleBase
		path := [][4]float64{}
		st := n.Patterns[t.Pattern].Stops
		for k := range t.Arr {
			at, was := ex.Arr[h.Trip][k], base.Arr[h.Trip][k]
			add := float64(at - was)
			if at >= sim.Never {
				if was >= sim.Never {
					continue
				}
				at, add = was, -1
			}
			path = append(path, [4]float64{float64(z + int64(at)), n.Stops[st[k]].Lon, n.Stops[st[k]].Lat, add})
		}
		x["path"] = path
		hits = append(hits, x)
	}
	pairs := []obj{}
	for _, p := range rep.Pairs[:min(12, len(rep.Pairs))] {
		pairs = append(pairs, obj{"from": n.Routes[p.A].Short, "to": n.Routes[p.B].Short, "extra_missed": r1(p.Extra)})
	}
	routes := []obj{}
	for _, c := range rep.Routes[:min(15, len(rep.Routes))] {
		routes = append(routes, obj{"route": n.Routes[c.Route].Short, "on_time_before": r3(c.Before), "on_time_after": r3(c.After),
			"wait_before_s": math.Round(c.WaitBefore), "wait_after_s": math.Round(c.WaitAfter)})
	}
	curve := []obj{}
	for _, p := range rep.Curve {
		curve = append(curve, obj{"t": z + int64(p.T), "added_min": r1(p.AddedMin), "buses": r1(p.Buses)})
	}
	out := obj{"kind": "simulated", "service_date": n.Date, "runs": rep.Runs, "affected_trips": len(rep.Hits),
		"likely_affected": countLikely(rep.Hits), "lost_trips": r1(rep.Lost), "added_bus_minutes": math.Round(rep.AddedMin),
		"missed_connections":       r1(rep.BrokenAfter - rep.BrokenBefore),
		"missed_connections_range": [2]float64{rep.BrokenLow, rep.BrokenHigh},
		"missed_connections_usual": math.Round(rep.BrokenBefore),
		"planned_connections":      rep.ConnectionsTotal,
		"recovery_min":             math.Round(rep.RecoveryMin),
		"recovery_min_high":        math.Round(rep.RecoveryHigh),
		"wait_before_s":            math.Round(rep.WaitBefore),
		"wait_after_s":             math.Round(rep.WaitAfter),
		"trips_recomputed":         math.Round(rep.TripsRecomputed),
		"trips_total":              rep.TripsTotal,
		"hits":                     hits,
		"pairs":                    pairs,
		"routes":                   routes,
		"curve":                    curve,
		"assumptions": []string{
			"Connections are planned chances to change, not people. CapMetro does not publish ridership in its feed.",
			fmt.Sprintf("Extra riders add %.0f seconds per stop for every doubling of demand. This is assumed, not measured.", sim.DwellPerDemand)},
	}
	for _, e := range es {
		if e.Kind == sim.MoreBuses {
			return out // the reach timetable has no added trips, so it would show no gain
		}
	}
	// how far a rider gets in 45 minutes from the eight busiest places, half an hour in
	if at < 0 {
		at = 0
	}
	tb, tx := d.tt.With(all(rep.ExampleBase, len(n.Trips))), d.tt.With(all(rep.Example, len(n.Trips)))
	var closed []int32
	for _, e := range es {
		if e.Kind == sim.CloseStop || e.Kind == sim.CloseRoad {
			for i, x := range n.Stops {
				if at >= e.From && at <= e.To && netw.Dist(e.Lat, e.Lon, x.Lat, x.Lon) <= e.Radius {
					closed = append(closed, int32(i))
				}
			}
		}
	}
	if len(closed) > 0 {
		tx = tx.Closing(closed)
	}
	var b, a float64
	for _, h := range d.hubs {
		q := route.Query{Depart: at, Access: n.Near(n.Stops[h].Lat, n.Stops[h].Lon, 400)}
		b += float64(within(tb.Reach(q), at+2700)) / float64(len(d.hubs))
		a += float64(within(tx.Reach(q), at+2700)) / float64(len(d.hubs))
	}
	out["reach_stops_before"], out["reach_stops_after"] = math.Round(b), math.Round(a)
	return out
}

func all(r *sim.Run, trips int) map[int32]route.Times {
	out := make(map[int32]route.Times, trips)
	for i := range trips {
		out[int32(i)] = sim.Passable(r.Arr[i], r.Dep[i])
	}
	return out
}

func within(at []int32, by int32) (n int) {
	for _, a := range at {
		if a <= by {
			n++
		}
	}
	return
}

func countLikely(hs []sim.Hit) (n int) {
	for _, h := range hs {
		if h.Prob >= 0.5 {
			n++
		}
	}
	return
}

// bunching lists pairs of buses on one route that are, or may soon be, too close together.
func (s *Server) bunching(*http.Request) (any, error) {
	m := s.live.Load()
	n := m.day.net
	const draws = 200
	out := []obj{}
	watched := 0
	var h, h2, cnt float64
	for f, o := range m.view.Obs {
		t := &n.Trips[f]
		if t.Leader < 0 {
			continue
		}
		ol, ok := m.view.Obs[t.Leader]
		if !ok {
			continue
		}
		l := &n.Trips[t.Leader]
		k := sort.Search(len(t.Arr), func(k int) bool { return t.Arr[k] >= o.Sched+900 })
		if k == len(t.Arr) {
			k--
		}
		plan := t.Arr[k] - l.Arr[k]
		if plan < 300 || plan > 1800 {
			continue
		}
		watched++
		gap := plan + o.Delay - ol.Delay
		ratio := float64(gap) / float64(plan)
		h, h2, cnt = h+ratio, h2+ratio*ratio, cnt+1
		p, after := 0.0, 0.0
		for d := range draws {
			g := float64(m.view.Time(f, t.Arr[k], d) - m.view.Time(t.Leader, l.Arr[k], d))
			after += math.Abs(g) / draws
			if g < 0.25*float64(plan) {
				p += 1.0 / draws
			}
		}
		if p < 0.05 && ratio > 0.4 {
			continue
		}
		st := n.Patterns[t.Pattern].Stops
		out = append(out, obj{"route": n.Routes[t.Route].Short, "headsign": t.Headsign, "trip": t.ID, "ahead": l.ID,
			"planned_gap_s": plan, "gap_s": gap, "probability_15min": r3(p), "stop": n.Stops[st[k]].Name,
			"bunched_now": ratio < 0.25,
			// holding the follower until 60% of the planned gap opens, as the twin's hold rule does
			"suggested_hold_s": max(0, min(180, int32(0.6*float64(plan))-gap))})
	}
	sort.Slice(out, func(a, b int) bool {
		x, y := out[a], out[b]
		if x["probability_15min"] != y["probability_15min"] {
			return x["probability_15min"].(float64) > y["probability_15min"].(float64)
		}
		return x["trip"].(string) < y["trip"].(string)
	})
	cv := 0.0
	if cnt > 0 {
		cv = math.Sqrt(max(0, h2/cnt-(h/cnt)*(h/cnt)))
	}
	return obj{"kind": "predicted", "now": m.now, "pairs": out, "watched": watched, "gap_variation": r3(cv)}, nil
}

func (s *Server) reliability(*http.Request) (any, error) {
	now := map[string][]int32{}
	m := s.live.Load()
	for id, o := range m.view.Obs {
		k := m.day.net.Routes[m.day.net.Trips[id].Route].Short
		now[k] = append(now[k], o.Delay)
	}
	out := []obj{}
	for k, h := range *s.history.Load() {
		if h.n < 200 {
			continue
		}
		q := func(p float64) float64 { return h.delays[int(p*float64(len(h.delays)-1))] }
		days := []obj{}
		for d, c := range h.byDay {
			if c[1] >= 50 {
				days = append(days, obj{"date": d, "on_time": r3(float64(c[0]) / float64(c[1])), "n": c[1]})
			}
		}
		sort.Slice(days, func(a, b int) bool { return days[a]["date"].(string) < days[b]["date"].(string) })
		x := obj{"route": k, "arrivals": h.n, "on_time": r3(float64(h.ok) / float64(h.n)), "median_delay_s": q(0.5), "p90_delay_s": q(0.9), "days": days}
		if d := now[k]; len(d) > 0 {
			sort.Slice(d, func(a, b int) bool { return d[a] < d[b] })
			x["delay_now_s"], x["buses_now"] = d[len(d)/2], len(d)
		}
		out = append(out, x)
	}
	sort.Slice(out, func(a, b int) bool {
		x, y := out[a]["on_time"].(float64), out[b]["on_time"].(float64)
		return x > y || (x == y && out[a]["route"].(string) < out[b]["route"].(string))
	})
	return obj{"kind": "observed", "on_time_means": "between 1 minute early and 5 minutes late", "routes": out}, nil
}

func (s *Server) replayRange(*http.Request) (any, error) {
	a, b := s.Log.Bounds()
	// the recorder was not always on: list the stretches with data, so nobody lands in a gap
	s.spanMu.Lock()
	spans := slices.Clone(s.spans)
	s.spanMu.Unlock()
	return obj{"from": a, "to": b, "events": s.Log.Len(), "spans": spans}, nil
}

// replay rebuilds the network as it was known at a past moment and, where the plan of that moment
// can be checked, says how the engine's own forecasts turned out.
func (s *Server) replay(r *http.Request) (any, error) {
	at, err := strconv.ParseInt(r.URL.Query().Get("at"), 10, 64)
	lo, hi := s.Log.Bounds()
	if at > hi && at <= s.Clock() && at-hi <= events.StaleS {
		at = hi // "now": the newest report is always a few seconds old
	}
	if err != nil || at < lo || at > hi {
		return nil, bad("Pick a moment between the first and last recorded event.")
	}
	d, err := s.Day(s.date(at))
	if err != nil {
		return nil, bad("No service is published for that day.")
	}
	st, err := s.Log.Replay(at)
	if err != nil {
		return nil, err
	}
	v := Observe(d.net, d.model, st.Buses(d.net, at), nil, int32(at-d.net.Midnight), 42)
	m := &moment{day: d, now: at, buses: st.Buses(d.net, at), view: v}
	out := s.vehicles(m).(obj)
	var late, n float64
	var ds []float64
	for _, o := range v.Obs {
		n++
		late += map[bool]float64{true: 1}[o.Delay > 300]
		ds = append(ds, float64(o.Delay))
	}
	if n > 0 {
		sort.Float64s(ds)
		out["late_share"], out["median_delay_s"] = r3(late/n), ds[len(ds)/2]
	}
	// what the engine would have said then about ten minutes later, and what happened
	if at+900 <= hi {
		later, err := s.Log.Replay(at + 600)
		if err != nil {
			return nil, err
		}
		var miss, keep, c float64
		for _, b := range later.Buses(d.net, at+600) {
			o, ok := v.Obs[b.Index]
			if b.Index < 0 || !ok || b.Sched <= o.Sched {
				continue
			}
			var ps []float64
			for k := range 60 {
				ps = append(ps, v.Delay(b.Index, b.Sched, k))
			}
			sort.Float64s(ps)
			miss += math.Abs(ps[30] - float64(b.Delay))
			keep += math.Abs(float64(o.Delay - b.Delay))
			c++
		}
		if c > 0 {
			out["check"] = obj{"buses": c, "forecast_error_s": math.Round(miss / c), "same_delay_error_s": math.Round(keep / c)}
		}
	}
	return out, nil
}
