// Package netw loads one service day of a GTFS feed into arrays the router and simulator share.
//
// Times are seconds after the service day's midnight (GTFS: noon minus 12 h), and can pass 24 h.
// Trips from the previous service day that are still running after midnight are included with
// negative start times, so a query at 00:30 sees them.
package netw

import (
	"archive/zip"
	"encoding/csv"
	"errors"
	"fmt"
	"io"
	"math"
	"sort"
	"strconv"
	"strings"
	"time"
)

const (
	ChangeS   = 60    // seconds to get off one bus and be ready for the next at the same stop
	WalkMps   = 1.25  // walking speed
	Detour    = 1.3   // streets are longer than straight lines
	TransferM = 400.0 // furthest straight-line walk between two buses
	AccessM   = 1000.0
)

type Stop struct {
	ID, Name string
	Lat, Lon float64
}

type Route struct{ ID, Short, Long, Color string }

type Trip struct {
	ID, Headsign, Shape string
	Route, Pattern      int32
	PrevDay             bool    // belongs to the previous service day
	Arr, Dep            []int32 // scheduled, per stop
	Seq                 []int32 // GTFS stop_sequence, per stop
	Timepoint           []bool
	Prev, Next          int32 // same vehicle's trip before and after (its block), or -1
	Leader, Follower    int32 // trip before and after on the same pattern, or -1
}

func (t *Trip) Start() int32 { return t.Dep[0] }
func (t *Trip) End() int32   { return t.Arr[len(t.Arr)-1] }

// Pattern is a set of trips that visit exactly the same stops in the same order.
type Pattern struct {
	Route int32
	Stops []int32
	Trips []int32 // by start time
}

type Edge struct {
	Stop int32
	Secs int32
}

type At struct{ Pattern, Idx int32 }

type Network struct {
	Date     string // YYYYMMDD
	Midnight int64  // unix seconds of the service day's origin
	Stops    []Stop
	Routes   []Route
	Trips    []Trip // by start time: every dependency (block, leader) points backwards
	Patterns []Pattern
	AtStop   [][]At   // patterns serving each stop
	Walk     [][]Edge // other stops within TransferM, with ChangeS included
	StopIdx  map[string]int32
	tripIdx  map[string]int32
	prevIdx  map[string]int32
	Events   int
	grid     map[[2]int32][]int32
}

// FindTrip looks a trip up by id. GTFS trip ids repeat every service day.
func (n *Network) FindTrip(id string, prevDay bool) (int32, bool) {
	m := n.tripIdx
	if prevDay {
		m = n.prevIdx
	}
	i, ok := m[id]
	return i, ok
}

type table struct {
	r   *csv.Reader
	col map[string]int
	c   io.Closer
}

func open(z *zip.ReadCloser, name string, need ...string) (*table, error) {
	f, err := z.Open(name)
	if err != nil {
		return nil, err
	}
	r := csv.NewReader(f)
	r.ReuseRecord = true
	head, err := r.Read()
	if err != nil {
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	t := &table{r: r, col: map[string]int{}, c: f}
	for i, h := range head {
		t.col[strings.TrimPrefix(strings.TrimSpace(h), "\ufeff")] = i
	}
	for _, c := range need {
		if _, ok := t.col[c]; !ok {
			return nil, fmt.Errorf("%s: missing column %s", name, c)
		}
	}
	return t, nil
}

func (t *table) each(fn func(get func(string) string) error) error {
	defer t.c.Close()
	for {
		rec, err := t.r.Read()
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err
		}
		get := func(c string) string {
			if i, ok := t.col[c]; ok {
				return strings.Clone(rec[i])
			}
			return ""
		}
		if err := fn(get); err != nil {
			return err
		}
	}
}

func hms(s string) (int32, error) {
	p := strings.Split(strings.TrimSpace(s), ":")
	if len(p) != 3 {
		return 0, fmt.Errorf("bad time %q", s)
	}
	v := 0
	for _, x := range p {
		n, err := strconv.Atoi(x)
		if err != nil {
			return 0, fmt.Errorf("bad time %q", s)
		}
		v = v*60 + n
	}
	return int32(v), nil
}

// Load reads the feed's service on date (YYYYMMDD).
func Load(path, date string, loc *time.Location) (*Network, error) {
	day, err := time.ParseInLocation("20060102", date, loc)
	if err != nil {
		return nil, err
	}
	y, m, d := day.Date()
	prev := time.Date(y, m, d-1, 0, 0, 0, 0, loc).Format("20060102")
	z, err := zip.OpenReader(path)
	if err != nil {
		return nil, err
	}
	defer z.Close()
	n := &Network{
		Date: date, Midnight: time.Date(y, m, d, 12, 0, 0, 0, loc).Unix() - 12*3600,
		StopIdx: map[string]int32{}, tripIdx: map[string]int32{}, prevIdx: map[string]int32{},
	}

	today, yest := map[string]bool{}, map[string]bool{}
	days := map[string]map[string]bool{date: today, prev: yest}
	weekly, err := open(z, "calendar.txt", "service_id", "start_date", "end_date", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
	if err == nil {
		if err = weekly.each(func(g func(string) string) error {
			for d, on := range days {
				at, err := time.Parse("20060102", d)
				if err != nil {
					return err
				}
				if g(strings.ToLower(at.Weekday().String())) == "1" && g("start_date") <= d && d <= g("end_date") {
					on[g("service_id")] = true
				}
			}
			return nil
		}); err != nil {
			return nil, err
		}
	}
	// the weekly calendar is optional when every day is listed, as CapMetro does
	t, err := open(z, "calendar_dates.txt", "service_id", "date", "exception_type")
	if err != nil {
		return nil, err
	}
	if err = t.each(func(g func(string) string) error {
		if on := days[g("date")]; on != nil {
			on[g("service_id")] = g("exception_type") == "1"
		}
		return nil
	}); err != nil {
		return nil, err
	}
	if len(today) == 0 {
		return nil, fmt.Errorf("no service on %s in %s", date, path)
	}

	if t, err = open(z, "stops.txt", "stop_id", "stop_name", "stop_lat", "stop_lon"); err != nil {
		return nil, err
	}
	if err = t.each(func(g func(string) string) error {
		lat, e1 := strconv.ParseFloat(g("stop_lat"), 64)
		lon, e2 := strconv.ParseFloat(g("stop_lon"), 64)
		if e1 != nil || e2 != nil {
			return nil
		}
		n.StopIdx[g("stop_id")] = int32(len(n.Stops))
		n.Stops = append(n.Stops, Stop{g("stop_id"), g("stop_name"), lat, lon})
		return nil
	}); err != nil {
		return nil, err
	}

	routeIdx := map[string]int32{}
	if t, err = open(z, "routes.txt", "route_id"); err != nil {
		return nil, err
	}
	if err = t.each(func(g func(string) string) error {
		routeIdx[g("route_id")] = int32(len(n.Routes))
		n.Routes = append(n.Routes, Route{g("route_id"), g("route_short_name"), g("route_long_name"), g("route_color")})
		return nil
	}); err != nil {
		return nil, err
	}

	type draft struct {
		trip                Trip
		block               string
		stops               []int32
		arr, dep, seq       []int32
		tp                  []bool
		onToday, onPrevious bool
	}
	drafts := map[string]*draft{}
	if t, err = open(z, "trips.txt", "trip_id", "route_id", "service_id"); err != nil {
		return nil, err
	}
	if err = t.each(func(g func(string) string) error {
		s := g("service_id")
		if !today[s] && !yest[s] {
			return nil
		}
		r, ok := routeIdx[g("route_id")]
		if !ok {
			return fmt.Errorf("trip %s: unknown route %s", g("trip_id"), g("route_id"))
		}
		drafts[g("trip_id")] = &draft{
			trip:  Trip{ID: g("trip_id"), Headsign: g("trip_headsign"), Shape: g("shape_id"), Route: r},
			block: g("block_id"), onToday: today[s], onPrevious: yest[s],
		}
		return nil
	}); err != nil {
		return nil, err
	}

	if t, err = open(z, "stop_times.txt", "trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"); err != nil {
		return nil, err
	}
	if err = t.each(func(g func(string) string) error {
		d := drafts[g("trip_id")]
		if d == nil {
			return nil
		}
		s, ok := n.StopIdx[g("stop_id")]
		if !ok {
			return nil
		}
		a, e1 := hms(g("arrival_time"))
		b, e2 := hms(g("departure_time"))
		q, e3 := strconv.Atoi(g("stop_sequence"))
		if e := errors.Join(e1, e2, e3); e != nil {
			return e
		}
		d.stops, d.arr, d.dep = append(d.stops, s), append(d.arr, a), append(d.dep, b)
		d.seq, d.tp = append(d.seq, int32(q)), append(d.tp, g("timepoint") == "1")
		return nil
	}); err != nil {
		return nil, err
	}

	type pending struct {
		trip  Trip
		stops []int32
		block string
	}
	var ps []pending
	shift := int32(time.Date(y, m, d-1, 12, 0, 0, 0, loc).Unix() - 12*3600 - n.Midnight)
	for _, d := range drafts {
		if len(d.stops) < 2 {
			continue
		}
		ord := make([]int, len(d.seq))
		for i := range ord {
			ord[i] = i
		}
		sort.Slice(ord, func(a, b int) bool { return d.seq[ord[a]] < d.seq[ord[b]] })
		stops := make([]int32, len(ord))
		add := func(shift int32, prevDay bool) {
			tr := d.trip
			tr.PrevDay = prevDay
			tr.Arr, tr.Dep, tr.Seq = make([]int32, len(ord)), make([]int32, len(ord)), make([]int32, len(ord))
			tr.Timepoint = make([]bool, len(ord))
			for i, o := range ord {
				stops[i], tr.Arr[i], tr.Dep[i] = d.stops[o], d.arr[o]+shift, d.dep[o]+shift
				tr.Seq[i], tr.Timepoint[i] = d.seq[o], d.tp[o]
			}
			key := ""
			if d.block != "" {
				// one bus can switch service_id between trips, so the block alone names it
				key = fmt.Sprintf("%s|%v", d.block, prevDay)
			}
			ps = append(ps, pending{tr, stops, key})
		}
		if d.onToday {
			add(0, false)
		}
		// yesterday's trips stay while a late bus could still be running them; the two days' clocks
		// are 23 or 25 hours apart when daylight saving changes
		if d.onPrevious && d.arr[ord[len(ord)-1]]+shift > -MaxLateS {
			add(shift, true)
		}
	}
	sort.Slice(ps, func(a, b int) bool {
		x, y := &ps[a].trip, &ps[b].trip
		if x.Dep[0] != y.Dep[0] {
			return x.Dep[0] < y.Dep[0]
		}
		if x.ID != y.ID {
			return x.ID < y.ID
		}
		return x.PrevDay && !y.PrevDay
	})
	trips, stops, blocks := make([]Trip, len(ps)), make([][]int32, len(ps)), make([]string, len(ps))
	for i, p := range ps {
		trips[i], stops[i], blocks[i] = p.trip, p.stops, p.block
	}
	n.Finish(trips, stops, blocks)
	return n, nil
}

// Finish links trips (already sorted by start) into patterns, blocks and walks. Tests and
// synthetic networks call it directly.
func (n *Network) Finish(trips []Trip, stops [][]int32, blocks []string) {
	if n.tripIdx == nil {
		n.tripIdx, n.prevIdx = map[string]int32{}, map[string]int32{}
	}
	n.Trips = trips
	pats := map[string]int32{}
	last := map[string]int32{}
	var key []byte
	for i := range trips {
		t := &trips[i]
		t.Prev, t.Next, t.Leader, t.Follower = -1, -1, -1, -1
		if t.PrevDay {
			n.prevIdx[t.ID] = int32(i)
		} else {
			n.tripIdx[t.ID] = int32(i)
		}
		n.Events += len(t.Arr)
		key = strconv.AppendInt(key[:0], int64(t.Route), 10)
		for _, s := range stops[i] {
			key = append(key, ',')
			key = strconv.AppendInt(key, int64(s), 10)
		}
		p, ok := pats[string(key)]
		if !ok {
			p = int32(len(n.Patterns))
			pats[string(key)] = p
			n.Patterns = append(n.Patterns, Pattern{Route: t.Route, Stops: stops[i]})
		}
		pt := &n.Patterns[p]
		if len(pt.Trips) > 0 {
			t.Leader = pt.Trips[len(pt.Trips)-1]
			trips[t.Leader].Follower = int32(i)
		}
		pt.Trips = append(pt.Trips, int32(i))
		t.Pattern = p
		if b := blocks[i]; b != "" {
			if j, ok := last[b]; ok && trips[j].End() <= t.Start() {
				t.Prev, trips[j].Next = j, int32(i)
			}
			last[b] = int32(i)
		}
	}
	n.AtStop = make([][]At, len(n.Stops))
	for p := range n.Patterns {
		for i, s := range n.Patterns[p].Stops {
			n.AtStop[s] = append(n.AtStop[s], At{int32(p), int32(i)})
		}
	}
	n.grid = map[[2]int32][]int32{}
	for i, s := range n.Stops {
		if len(n.AtStop[i]) > 0 {
			c := cell(s.Lat, s.Lon)
			n.grid[c] = append(n.grid[c], int32(i))
		}
	}
	n.Walk = make([][]Edge, len(n.Stops))
	for i, s := range n.Stops {
		if len(n.AtStop[i]) == 0 {
			continue
		}
		for _, e := range n.Near(s.Lat, s.Lon, TransferM) {
			if int(e.Stop) != i {
				n.Walk[i] = append(n.Walk[i], Edge{e.Stop, e.Secs + ChangeS})
			}
		}
	}
}

// MaxLateS is the latest a bus is believed to run; anything beyond is a bad match.
const MaxLateS = 7200

const cellDeg = 0.005 // about 500 m

func cell(lat, lon float64) [2]int32 {
	return [2]int32{int32(math.Floor(lat / cellDeg)), int32(math.Floor(lon / cellDeg))}
}

// Dist is the straight-line distance in metres (equirectangular: exact enough inside one city).
func Dist(aLat, aLon, bLat, bLon float64) float64 {
	const r = 6371000 * math.Pi / 180
	dy := (bLat - aLat) * r
	dx := (bLon - aLon) * r * math.Cos((aLat+bLat)/2*math.Pi/180)
	return math.Hypot(dx, dy)
}

func WalkSecs(m float64) int32 { return int32(math.Ceil(m * Detour / WalkMps)) }

// Near returns served stops within radius metres and the walk to each, nearest first.
func (n *Network) Near(lat, lon, radius float64) []Edge {
	c := cell(lat, lon)
	k := int32(radius/(cellDeg*111000*math.Cos(lat*math.Pi/180))) + 1
	var out []Edge
	for dy := -k; dy <= k; dy++ {
		for dx := -k; dx <= k; dx++ {
			for _, s := range n.grid[[2]int32{c[0] + dy, c[1] + dx}] {
				if m := Dist(lat, lon, n.Stops[s].Lat, n.Stops[s].Lon); m <= radius {
					out = append(out, Edge{s, WalkSecs(m)})
				}
			}
		}
	}
	sort.Slice(out, func(a, b int) bool {
		if out[a].Secs != out[b].Secs {
			return out[a].Secs < out[b].Secs
		}
		return out[a].Stop < out[b].Stop
	})
	return out
}

// Shapes reads and thins the given route shapes for drawing.
func Shapes(path string, want map[string]bool) (map[string][][2]float64, error) {
	z, err := zip.OpenReader(path)
	if err != nil {
		return nil, err
	}
	defer z.Close()
	t, err := open(z, "shapes.txt", "shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence")
	if err != nil {
		return nil, err
	}
	type pt struct {
		q        int
		lat, lon float64
	}
	raw := map[string][]pt{}
	defer t.c.Close()
	id, la, lo, sq := t.col["shape_id"], t.col["shape_pt_lat"], t.col["shape_pt_lon"], t.col["shape_pt_sequence"]
	for {
		rec, err := t.r.Read()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, err
		}
		if !want[rec[id]] {
			continue
		}
		lat, e1 := strconv.ParseFloat(rec[la], 64)
		lon, e2 := strconv.ParseFloat(rec[lo], 64)
		q, e3 := strconv.Atoi(rec[sq])
		if e1 != nil || e2 != nil || e3 != nil {
			continue
		}
		k := strings.Clone(rec[id])
		raw[k] = append(raw[k], pt{q, lat, lon})
	}
	out := map[string][][2]float64{}
	for k, p := range raw {
		sort.Slice(p, func(a, b int) bool { return p[a].q < p[b].q })
		var line [][2]float64
		for i, x := range p {
			if i > 0 && i < len(p)-1 {
				l := line[len(line)-1]
				if Dist(l[1], l[0], x.lat, x.lon) < 60 {
					continue
				}
			}
			line = append(line, [2]float64{math.Round(x.lon*1e5) / 1e5, math.Round(x.lat*1e5) / 1e5})
		}
		out[k] = line
	}
	return out, nil
}
