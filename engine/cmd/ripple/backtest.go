package main

import (
	"flag"
	"fmt"
	"log"
	"math"
	"math/rand"
	"runtime"
	"slices"
	"sort"
	"strings"
	"sync"

	"ripple/engine/delay"
	"ripple/engine/events"
	"ripple/engine/netw"
	"ripple/engine/rely"
	"ripple/engine/route"
)

func parallel(n int, fn func(i int)) {
	var wg sync.WaitGroup
	ch := make(chan int)
	for range max(1, runtime.GOMAXPROCS(0)-3) { // leave room for the recorder and live predictor
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := range ch {
				fn(i)
			}
		}()
	}
	for i := 0; i < n; i++ {
		ch <- i
	}
	close(ch)
	wg.Wait()
}

type versus struct {
	What    string      `json:"what"`
	Score   calibration `json:"score"`
	Skill   float64     `json:"ripple_brier_reduction,omitempty"`
	SkillCI [2]float64  `json:"ci95,omitempty"`
}

type probReport struct {
	Cases    int     `json:"cases"`
	Clusters int     `json:"independent_groups"`
	BaseRate float64 `json:"event_rate"`
	Ripple   calibration
	Against  []versus           `json:"baselines"`
	Alert    map[string]float64 `json:"alert_at_50pct,omitempty"`
}

type sample struct {
	aheadBin               int // ten-minute steps until the change
	bin, liveBin           int // planned gap, and the gap after current delays, for the historical-rate baselines
	hit                    bool
	p, sched, live, chance float64
	cluster                int32
}

func b2f(b bool) float64 {
	if b {
		return 1
	}
	return 0
}

func report(xs, history []sample) probReport {
	type cnt struct{ hit, n float64 }
	rate, liveRate, aheadRate := map[int]cnt{}, map[int]cnt{}, map[[2]int]cnt{}
	var all cnt
	for _, h := range history {
		c := rate[h.bin]
		c.hit, c.n = c.hit+b2f(h.hit), c.n+1
		rate[h.bin] = c
		c = liveRate[h.liveBin]
		c.hit, c.n = c.hit+b2f(h.hit), c.n+1
		liveRate[h.liveBin] = c
		k := [2]int{h.liveBin, h.aheadBin}
		c = aheadRate[k]
		c.hit, c.n = c.hit+b2f(h.hit), c.n+1
		aheadRate[k] = c
		all.hit, all.n = all.hit+b2f(h.hit), all.n+1
	}
	get := func(f func(sample) float64) []guess {
		g := make([]guess, len(xs))
		for i, x := range xs {
			g[i] = guess{f(x), x.hit, x.cluster}
		}
		return g
	}
	ours := get(func(s sample) float64 { return s.p })
	r := probReport{Cases: len(xs), Ripple: calibrate(ours)}
	cl := map[int32]bool{}
	tp, fp, fn := 0.0, 0.0, 0.0
	for _, x := range xs {
		cl[x.cluster] = true
		r.BaseRate += b2f(x.hit) / float64(len(xs))
		switch {
		case x.p >= 0.5 && x.hit:
			tp++
		case x.p >= 0.5:
			fp++
		case x.hit:
			fn++
		}
	}
	r.Clusters = len(cl)
	r.Alert = map[string]float64{"precision": tp / max(1, tp+fp), "recall": tp / max(1, tp+fn), "alerts": tp + fp}
	for _, b := range []struct {
		name string
		f    func(sample) float64
	}{
		{"timetable (certain)", func(s sample) float64 { return s.sched }},
		{"current delay carried forward (certain)", func(s sample) float64 { return s.live }},
		{"historical rate for the same planned gap", func(s sample) float64 {
			c := rate[s.bin]
			return (c.hit + 5*all.hit/all.n) / (c.n + 5)
		}},
		{"historical rate for the same gap after current delays", func(s sample) float64 {
			c := liveRate[s.liveBin]
			return (c.hit + 5*all.hit/all.n) / (c.n + 5)
		}},
		{"the same, and the same time until the change", func(s sample) float64 {
			c, wide := aheadRate[[2]int{s.liveBin, s.aheadBin}], liveRate[s.liveBin]
			return (c.hit + 5*(wide.hit+all.hit/all.n)/(wide.n+1)) / (c.n + 5)
		}},
	} {
		g := get(b.f)
		c := calibrate(g)
		c.Bins = nil
		s, ci := skill(ours, g)
		r.Against = append(r.Against, versus{b.name, c, s, ci})
	}
	return r
}

// transfers samples real pairs of buses a rider could have changed between.
func transfers(t *truth, m *delay.Model, draws int) []sample {
	n := t.net
	from, to := t.span()
	var nows []int32
	for x := from + 900; x < to-2700; x += 300 {
		nows = append(nows, x)
	}
	res := make([][]sample, len(nows))
	parallel(len(nows), func(i int) {
		now := nows[i]
		v := t.view(m, now, 7)
		r := rand.New(rand.NewSource(int64(now)))
		trips := make([]int32, 0, len(v.Obs))
		for a := range v.Obs {
			trips = append(trips, a)
		}
		sort.Slice(trips, func(x, y int) bool { return trips[x] < trips[y] })
		for _, a := range trips {
			ta, o := &n.Trips[a], v.Obs[a]
			stops := n.Patterns[ta.Pattern].Stops
			var ks []int
			for k := range ta.Arr {
				if h := ta.Arr[k] - o.Sched; h >= 180 && h <= 2400 && t.actual[a][k] != unseen && ta.Arr[k]+o.Delay > now { // chosen by what was known then
					ks = append(ks, k)
				}
			}
			if len(ks) == 0 {
				continue
			}
			for try := 0; try < 3; try++ {
				k := ks[r.Intn(len(ks))]
				es := append([]netw.Edge{{Stop: stops[k], Secs: netw.ChangeS}}, n.Walk[stops[k]]...)
				e := es[r.Intn(len(es))]
				ats := n.AtStop[e.Stop]
				at := ats[r.Intn(len(ats))]
				p := &n.Patterns[at.Pattern]
				if p.Route == ta.Route || int(at.Idx) == len(p.Stops)-1 {
					continue
				}
				ready := ta.Arr[k] + e.Secs
				j := sort.Search(len(p.Trips), func(i int) bool { return n.Trips[p.Trips[i]].Dep[at.Idx] >= ready })
				if j == len(p.Trips) {
					continue
				}
				b := p.Trips[j]
				tb := &n.Trips[b]
				slack := tb.Dep[at.Idx] - ready
				if slack > 900 || t.actual[b][at.Idx] == unseen || v.Cancelled[b] {
					continue
				}
				db := int32(0)
				if o, ok := v.Obs[b]; ok {
					db = o.Delay
				}
				if tb.Dep[at.Idx]+db < now {
					continue
				}
				s := sample{bin: int(slack / 60), liveBin: int(math.Floor(float64(min(max(slack+db-o.Delay, -900), 1800)) / 60)), cluster: now / 1800, sched: 1,
					aheadBin: int(min(3, (ta.Arr[k]-o.Sched)/600)),
					hit:      t.actual[b][at.Idx] >= t.actual[a][k]+e.Secs,
					live:     b2f(slack+db-o.Delay >= 0)}
				if draws > 0 {
					s.p = rely.Connection(v, a, int32(k), b, at.Idx, e.Secs, draws)
				}
				res[i] = append(res[i], s)
				break
			}
		}
	})
	return flat(res)
}

func flat(xs [][]sample) (out []sample) {
	for _, x := range xs {
		out = append(out, x...)
	}
	return
}

const bunched = 0.25 // of the scheduled gap

// bunching asks, for each bus and the one ahead: will the gap at a later stop fall under a
// quarter of what is scheduled? Only pairs that are not bunched yet count.
func bunching(t *truth, m *delay.Model, draws int) []sample {
	n := t.net
	from, to := t.span()
	var nows []int32
	for x := from + 900; x < to-1800; x += 300 {
		nows = append(nows, x)
	}
	res := make([][]sample, len(nows))
	parallel(len(nows), func(i int) {
		now := nows[i]
		v := t.view(m, now, 11)
		for f := int32(0); f < int32(len(n.Trips)); f++ {
			o, ok := v.Obs[f]
			l := n.Trips[f].Leader
			if !ok || l < 0 {
				continue
			}
			ol, ok := v.Obs[l]
			if !ok {
				continue
			}
			tf, tl := &n.Trips[f], &n.Trips[l]
			k := sort.Search(len(tf.Arr), func(k int) bool { return tf.Arr[k] >= o.Sched+900 })
			if k == len(tf.Arr) || t.actual[f][k] == unseen || t.actual[l][k] == unseen || t.actual[l][k] < now {
				continue
			}
			h := float64(tf.Arr[k] - tl.Arr[k])
			gap := h + float64(o.Delay-ol.Delay)
			if h < 300 || h > 1800 || gap < bunched*h {
				continue
			}
			s := sample{bin: int(h / 120), liveBin: int(gap / h * 10), cluster: now / 1800, live: 0,
				hit: float64(t.actual[f][k]-t.actual[l][k]) < bunched*h}
			for d := 0; d < draws; d++ {
				if float64(v.Time(f, tf.Arr[k], d)-v.Time(l, tl.Arr[k], d)) < bunched*h {
					s.p += 1 / float64(draws)
				}
			}
			res[i] = append(res[i], s)
		}
	})
	return flat(res)
}

// filled is when a trip was at a stop. Where the recorder missed the stop, the delay seen at the
// nearest recorded stop of the same trip is used, and for a trip never seen, what was expected of
// it at planning time. guessed says the time was not observed.
func (t *truth) filled(pl *rely.Planner, trip, stop int32) (at int32, guessed bool) {
	if x := t.actual[trip][stop]; x != unseen {
		return x, false
	}
	if t.gone[trip] {
		return rely.Gone, false // cancelled: it never came
	}
	plan := t.net.Trips[trip].Arr
	for d := 1; d < len(plan); d++ {
		for _, k := range []int{int(stop) - d, int(stop) + d} {
			if k > 0 && k < len(plan) && t.actual[trip][k] != unseen {
				return plan[stop] + t.actual[trip][k] - plan[k], true
			}
		}
	}
	if e := pl.TT.Times(trip).Arr; len(e) > 0 {
		return e[stop], true
	}
	return rely.Gone, true
}

// ride plays a plan against what really happened, by the planner's own boarding rule. With strict
// set, a plan that names a bus the recorder missed cannot be scored (ok is false). Cancelled buses
// never come, in both.
func (t *truth) ride(pl *rely.Planner, j route.Journey, strict bool) (arrive int32, missed, ok bool) {
	at := j.Depart + j.Access
	for i, l := range j.Legs {
		if i > 0 {
			at += j.Walks[i-1]
		}
		if strict && !t.gone[l.Trip] && (t.actual[l.Trip][l.Board] == unseen || t.actual[l.Trip][l.Alight] == unseen) {
			return 0, false, false
		}
		took, _, gone := pl.Board(l, at, func(trip, stop int32) int32 {
			x, _ := t.filled(pl, trip, stop) // a backup the recorder missed still came
			return x
		})
		missed = missed || (i > 0 && gone)
		if took.Trip < 0 {
			return j.Arrive + rely.FailS, missed, true
		}
		x, _ := t.filled(pl, took.Trip, took.Alight)
		at = max(at, x)
	}
	return at + j.Egress, missed, true
}

type outcome struct {
	OnTime    float64 `json:"on_time"`
	MissedAny float64 `json:"missed_a_transfer,omitempty"`
	MeanMin   float64 `json:"mean_travel_min,omitempty"`
	P95Min    float64 `json:"p95_travel_min,omitempty"`
	Changes   float64 `json:"mean_transfers,omitempty"`
	HeadStart float64 `json:"mean_head_start_min,omitempty"`
}

func summarise(late []int32, travel []int32, missed int) outcome {
	n := float64(len(travel))
	o := outcome{MissedAny: float64(missed) / n}
	s := append([]int32(nil), travel...)
	sort.Slice(s, func(a, b int) bool { return s[a] < s[b] })
	for i := range travel {
		o.MeanMin += float64(travel[i]) / 60 / n
		o.OnTime += b2f(late[i] <= 0) / n
	}
	o.P95Min = float64(s[len(s)*95/100]) / 60
	return o
}

type od struct {
	access, egress []netw.Edge
	depart         int32
}

func ods(t *truth, count int, seed int64, from, to int32) []od {
	n := t.net
	r := rand.New(rand.NewSource(seed))
	var served []int32
	for s := range n.Stops {
		if len(n.AtStop[s]) > 0 {
			served = append(served, int32(s))
		}
	}
	var out []od
	for len(out) < count {
		a, b := n.Stops[served[r.Intn(len(served))]], n.Stops[served[r.Intn(len(served))]]
		if d := netw.Dist(a.Lat, a.Lon, b.Lat, b.Lon); d < 2500 || d > 15000 {
			continue
		}
		out = append(out, od{n.Near(a.Lat, a.Lon, 600), n.Near(b.Lat, b.Lon, 600), from + int32(r.Intn(int(to-from)))})
	}
	return out
}

func backtest(w *world, fs *flag.FlagSet, args []string) error {
	date := fs.String("date", "20261222", "service day to test on; the model must not have seen it")
	hist := fs.String("history", "20261217,20261218", "service days the historical rates learn from; the last also tunes the twin and the padded rival")
	model := fs.String("model", "delay_backtest.json", "delay tables, in the data folder")
	count := fs.Int("journeys", 4000, "random journeys to plan")
	out := fs.String("out", "docs/results/engine_backtest.json", "")
	if err := w.parse(fs, args); err != nil {
		return err
	}
	m, err := delay.Load(w.path(*model))
	if err != nil {
		return err
	}
	for _, d := range m.TrainedOn {
		if d >= *date {
			log.Fatalf("model was trained on %s, not before %s", d, *date)
		}
	}
	l, err := events.ReadLog(w.path("events.log"))
	if err != nil {
		return err
	}
	defer l.Close()
	load := func(d string) (*truth, error) {
		n, err := w.net(d)
		if err != nil {
			return nil, err
		}
		t, err := loadTruth(w.path("arrivals.csv"), n, l)
		if err != nil {
			return nil, err
		}
		return t, t.announcements(w.raw)
	}
	t, err := load(*date)
	if err != nil {
		return err
	}
	var h *truth
	var pastT, pastB []sample
	for _, d := range strings.Split(*hist, ",") {
		if d >= *date {
			return fmt.Errorf("history day %s is not before %s", d, *date)
		}
		if h, err = load(d); err != nil {
			return err
		}
		pastT, pastB = append(pastT, transfers(h, m, 0)...), append(pastB, bunching(h, m, 0)...)
	}
	res := map[string]any{"test_day": *date, "trained_on": m.TrainedOn, "observed_arrivals": len(t.order)}
	first, last := t.span()
	hm := func(x int32) string { return fmt.Sprintf("%02d:%02d", x/3600, x/60%60) }
	seenStops, stops := 0, 0
	for i, x := range t.actual {
		if tr := &t.net.Trips[i]; tr.PrevDay || tr.Start() < first || tr.End() > last {
			continue
		}
		for _, a := range x[1:] {
			stops++
			if a != unseen {
				seenStops++
			}
		}
	}
	res["test_hours"], res["stops_recorded_share"] = hm(first)+" to "+hm(last), float64(seenStops)/float64(stops)
	tr := report(transfers(t, m, 400), pastT)
	tr.Alert = nil
	res["transfers"] = tr
	log.Printf("transfers: %d cases, Brier %.4f, ECE %.4f", tr.Cases, tr.Ripple.Brier, tr.Ripple.ECE)
	for _, a := range tr.Against {
		log.Printf("   vs %-45s Brier %.4f  -> %.1f%% lower [%.1f, %.1f]", a.What, a.Score.Brier, 100*a.Skill, 100*a.SkillCI[0], 100*a.SkillCI[1])
	}
	bu := report(bunching(t, m, 400), pastB)
	res["bunching"] = bu
	log.Printf("bunching: %d cases, rate %.3f, Brier %.4f, ECE %.4f, alerts %v", bu.Cases, bu.BaseRate, bu.Ripple.Brier, bu.Ripple.ECE, bu.Alert)
	for _, a := range bu.Against {
		log.Printf("   vs %-45s Brier %.4f  -> %.1f%% lower [%.1f, %.1f]", a.What, a.Score.Brier, 100*a.Skill, 100*a.SkillCI[0], 100*a.SkillCI[1])
	}
	m.Dyn.Tune = tune(h, m)
	log.Printf("twin tuned on %s: %+v", h.net.Date, m.Dyn.Tune)
	if err := save(w.path("twin_tuning.json"), m.Dyn.Tune); err != nil {
		return err
	}
	res["twin_tuning"] = m.Dyn.Tune
	res["twin_vs_reality"] = twinCheck(t, m)
	res["knock_on"] = knockOn(t, m)
	cancelled := 0
	for _, g := range t.gone {
		if g {
			cancelled++
		}
	}
	res["trips_cancelled"] = cancelled
	log.Printf("%d of %d trips were cancelled; choosing the padded rival on %s", cancelled, len(t.net.Trips), h.net.Date)
	pad := padding(departAt(h, m, *count/2, 0))
	log.Printf("padded rival: %d s", pad)
	res["depart_at"] = departAt(t, m, *count, pad)
	log.Printf("arrive by, recorded buses only")
	ab := arriveBy(t, m, *count, true).(map[string]any)
	log.Printf("arrive by, every journey")
	ab["every_journey"] = arriveBy(t, m, *count, false)
	res["arrive_by"] = ab
	return save(*out, res)
}

// The padded rivals are the live fastest route that leaves some minutes spare at every change:
// what careful routing without probabilities can do.
var pads = []int32{180, 300, 420}

var planners = []string{"timetable_fastest", "live_fastest", "live_3_min_spare", "live_5_min_spare", "live_7_min_spare", "ripple_on_time"}

const (
	liveFast = 1
	ours     = 5
)

// padding is the spare time that got most people there on time on an earlier day.
func padding(res map[string]any) int32 {
	best, at := -1.0, int32(0)
	for i, p := range pads {
		if o := res["every_journey"].(map[string]any)[planners[2+i]].(outcome).OnTime; o > best {
			best, at = o, p
		}
	}
	return at
}

type played struct {
	late, travel, changes [6]int32
	missed                [6]bool
	p                     float64
	block                 int32 // half hour of departure: journeys in it share buses and traffic
}

// departAt: leave now. Does planning by probability get people there on time more often than the
// fastest route, and what does it cost? Scored twice: on journeys whose buses were all recorded,
// and on every journey with the missing times filled in.
func departAt(t *truth, m *delay.Model, count int, pad int32) map[string]any {
	from, to := t.span()
	qs := ods(t, count, 3, from+900, to-7200)
	base := route.New(t.net)
	strict, every := make([]*played, count), make([]*played, count)
	parallel(count, func(i int) {
		q := qs[i]
		v := t.view(m, q.depart, uint64(i))
		pl := rely.NewPlanner(v, base)
		rq := route.Query{Depart: q.depart, Access: q.access, Egress: q.egress}
		s := base.Raptor(rq)
		l := pl.TT.Raptor(rq)
		if len(s) == 0 || len(l) == 0 {
			return
		}
		sched, live := s[len(s)-1], l[len(l)-1]
		deadline := sched.Arrive + 600
		var spare []route.Journey
		for _, p := range pads {
			x := rq
			x.Slack = p
			if js := pl.TT.Raptor(x); len(js) > 0 {
				spare = append(spare, js[len(js)-1])
			} else {
				spare = append(spare, live)
			}
		}
		ps := pl.Plans(rq, deadline)
		k := rely.Pick(ps, rely.OnTime)
		if k < 0 {
			return
		}
		play := func(only bool) *played {
			r := &played{p: ps[k].OnTime, block: q.depart / 1800}
			for c, j := range append(append([]route.Journey{sched, live}, spare...), ps[k].Journey) {
				a, miss, ok := t.ride(pl, j, only)
				if !ok {
					return nil
				}
				r.late[c], r.travel[c], r.missed[c], r.changes[c] = a-deadline, a-q.depart, miss, int32(len(j.Legs)-1)
			}
			return r
		}
		strict[i], every[i] = play(true), play(false)
	})
	a := tally(strict, count, pad)
	a["note"] = "journeys whose buses were all recorded"
	a["goal"] = "arrive within 10 minutes of the timetable's fastest journey"
	b := tally(every, count, pad)
	b["note"] = "every journey; a time the recorder missed is filled in from the same trip's nearest recorded stop, or from what was expected"
	a["every_journey"] = b
	return a
}

func tally(all []*played, planned int, pad int32) map[string]any {
	var rows []*played
	blocks := map[int32][]*played{}
	for _, r := range all {
		if r != nil {
			rows = append(rows, r)
			blocks[r.block] = append(blocks[r.block], r)
		}
	}
	res := map[string]any{"planned": planned, "scored": len(rows), "half_hours": len(blocks)}
	var g []guess
	for c, name := range planners {
		var late, travel []int32
		miss, changes := 0, 0.0
		for _, r := range rows {
			late, travel = append(late, r.late[c]), append(travel, r.travel[c])
			changes += float64(r.changes[c]) / float64(len(rows))
			if r.missed[c] {
				miss++
			}
			if c == ours {
				g = append(g, guess{r.p, r.late[c] <= 0, r.block})
			}
		}
		o := summarise(late, travel, miss)
		o.Changes = changes
		res[name] = o
		log.Printf("   %-18s on time %.1f%%  missed transfer %.1f%%  changes %.2f  mean %.1f min  p95 %.1f", name, 100*o.OnTime, 100*o.MissedAny, changes, o.MeanMin, o.P95Min)
	}
	res["ripple_probability"] = calibrate(g)
	log.Printf("   promised vs kept: ECE %.4f over %d journeys", res["ripple_probability"].(calibration).ECE, len(g))
	// paired bootstrap over whole half hours
	var keys []int32
	for k := range blocks {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(a, b int) bool { return keys[a] < keys[b] })
	r := rand.New(rand.NewSource(5))
	rival := liveFast
	if i := slices.Index(pads, pad); i >= 0 {
		rival = 2 + i
	}
	res["padded_rival"] = planners[rival]
	gain, mg, pg, pm := make([]float64, 1000), make([]float64, 1000), make([]float64, 1000), make([]float64, 1000)
	for b := range gain {
		n := 0.0
		for range keys {
			for _, x := range blocks[keys[r.Intn(len(keys))]] {
				n++
				gain[b] += b2f(x.late[ours] <= 0) - b2f(x.late[liveFast] <= 0)
				pg[b] += b2f(x.late[ours] <= 0) - b2f(x.late[rival] <= 0)
				pm[b] += b2f(x.missed[ours]) - b2f(x.missed[rival])
				mg[b] += b2f(x.missed[ours]) - b2f(x.missed[liveFast])
			}
		}
		gain[b], mg[b], pg[b], pm[b] = gain[b]/n, mg[b]/n, pg[b]/n, pm[b]/n
	}
	sort.Float64s(gain)
	sort.Float64s(mg)
	sort.Float64s(pg)
	sort.Float64s(pm)
	res["on_time_gain_vs_padded_ci95"] = [2]float64{pg[25], pg[975]}
	res["missed_change_vs_padded_ci95"] = [2]float64{pm[25], pm[975]}
	log.Printf("   vs %s: on time %+.1f..%+.1f pts, missed %+.1f..%+.1f pts", planners[rival], 100*pg[25], 100*pg[975], 100*pm[25], 100*pm[975])
	res["on_time_gain_vs_live_ci95"] = [2]float64{gain[25], gain[975]}
	res["missed_change_vs_live_ci95"] = [2]float64{mg[25], mg[975]}
	log.Printf("   %d of %d journeys; vs live fastest: on time %+.1f..%+.1f pts, missed %+.1f..%+.1f pts", len(rows), planned, 100*gain[25], 100*gain[975], 100*mg[25], 100*mg[975])
	return res
}

// arriveBy: be there by a deadline, planned 100 minutes ahead. A cautious rider can always leave
// earlier, so the fair question is whether Ripple is on time more often for the same head start.
func arriveBy(t *truth, m *delay.Model, count int, strict bool) any {
	from, to := t.span()
	const ahead = 6000
	qs := ods(t, count, 9, from+900+ahead, to-1800)
	base := route.New(t.net)
	buffers := []int32{0, 300, 600, 900, 1200, 1800}
	wants := []float64{0.8, 0.9, 0.95}
	nc := len(buffers) + len(wants)
	type cell struct{ late, head int32 }
	rows := make([][]cell, count)
	short := make([]int, count)
	parallel(count, func(i int) {
		deadline := qs[i].depart
		v := t.view(m, deadline-ahead, uint64(i))
		pl := rely.NewPlanner(v, base)
		rq := route.Query{Access: qs[i].access, Egress: qs[i].egress}
		row := make([]cell, 0, nc)
		play := func(j route.Journey) bool {
			a, _, ok := t.ride(pl, j, strict)
			row = append(row, cell{a - deadline, deadline - j.Depart})
			return ok
		}
		for _, b := range buffers {
			found := false
			for d := deadline - b - 300; d >= deadline-ahead && !found; d -= 300 {
				rq.Depart = d
				if js := pl.TT.Raptor(rq); len(js) > 0 && js[len(js)-1].Arrive <= deadline-b {
					if found = true; !play(js[len(js)-1]) {
						return
					}
				}
			}
			if !found {
				return
			}
		}
		for _, p := range wants {
			tried, ok := pl.ArriveBy(rq, deadline, p, deadline-ahead)
			if len(tried) == 0 {
				return
			}
			best := len(tried) - 1
			if !ok { // cannot promise it: the rider is told so and offered the likeliest departure
				short[i]++
				for k := range tried {
					if tried[k].Plan.OnTime > tried[best].Plan.OnTime {
						best = k
					}
				}
			}
			if !play(tried[best].Plan.Journey) {
				return
			}
		}
		rows[i] = row
	})
	agg := make([]outcome, nc)
	n, refused := 0, 0
	for i, r := range rows {
		if r == nil {
			continue
		}
		n++
		if short[i] > 0 {
			refused++
		}
		for c, x := range r {
			agg[c].OnTime += b2f(x.late <= 0)
			agg[c].HeadStart += float64(x.head) / 60
		}
	}
	for c := range agg {
		agg[c].OnTime /= float64(n)
		agg[c].HeadStart /= float64(n)
	}
	conv, ours := map[string]outcome{}, []any{}
	for c, b := range buffers {
		conv[fmt.Sprintf("%02d_min_buffer", b/60)] = agg[c]
		log.Printf("   live fastest, %2d min buffer: on time %.1f%%, head start %.1f min", b/60, 100*agg[c].OnTime, agg[c].HeadStart)
	}
	for c, p := range wants {
		a := agg[len(buffers)+c]
		same := math.NaN()
		for k := 1; k < len(buffers); k++ { // conventional on-time rate at Ripple's head start
			x, y := agg[k-1], agg[k]
			if a.HeadStart >= x.HeadStart && a.HeadStart <= y.HeadStart {
				same = x.OnTime + (a.HeadStart-x.HeadStart)/(y.HeadStart-x.HeadStart)*(y.OnTime-x.OnTime)
			}
		}
		e := map[string]any{"asked_for": p, "on_time": a.OnTime, "mean_head_start_min": a.HeadStart}
		if !math.IsNaN(same) {
			e["fixed_buffer_on_time_at_same_head_start"] = same
		}
		ours = append(ours, e)
		log.Printf("   ripple asked for %.0f%%: on time %.1f%%, head start %.1f min (fixed buffer at the same head start: %.1f%%)", 100*p, 100*a.OnTime, a.HeadStart, 100*same)
	}
	return map[string]any{"planned": count, "scored": n, "some_level_not_promised": refused, "planned_ahead_min": ahead / 60, "fixed_buffer": conv, "ripple": ours}
}
