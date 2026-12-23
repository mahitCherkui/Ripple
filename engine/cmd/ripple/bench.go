package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"math"
	"math/rand"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"ripple/engine/events"
	"ripple/engine/netw"
	"ripple/engine/rely"
	"ripple/engine/route"
	"ripple/engine/server"
	"ripple/engine/sim"
)

type lat struct {
	N      int     `json:"n"`
	Median float64 `json:"median_ms"`
	P95    float64 `json:"p95_ms"`
	P99    float64 `json:"p99_ms"`
	Mean   float64 `json:"mean_ms"`
}

func lats(ds []time.Duration) lat {
	if len(ds) == 0 {
		return lat{}
	}
	sort.Slice(ds, func(a, b int) bool { return ds[a] < ds[b] })
	ms := func(d time.Duration) float64 { return math.Round(float64(d)/1e3) / 1e3 }
	var sum time.Duration
	for _, d := range ds {
		sum += d
	}
	return lat{len(ds), ms(ds[len(ds)/2]), ms(ds[len(ds)*95/100]), ms(ds[len(ds)*99/100]), ms(sum / time.Duration(len(ds)))}
}

func timed(fn func()) time.Duration { t := time.Now(); fn(); return time.Since(t) }

func heapMB() float64 {
	runtime.GC()
	var m runtime.MemStats
	runtime.ReadMemStats(&m)
	return math.Round(float64(m.HeapAlloc)/1e5) / 10
}

// bench measures one area at a time and merges it into the results file, so each make target can
// run alone.
func bench(w *world, fs *flag.FlagSet, args []string) error {
	only := fs.String("only", "routing,ingestion,predictions,simulation,load", "areas to measure")
	date := fs.String("date", "20261222", "service day")
	out := fs.String("out", "docs/results/engine_bench.json", "")
	if err := w.parse(fs, args); err != nil {
		return err
	}
	res := map[string]any{}
	if b, err := os.ReadFile(*out); err == nil {
		if err := json.Unmarshal(b, &res); err != nil {
			return err
		}
	}
	cpu, _ := exec.Command("sysctl", "-n", "machdep.cpu.brand_string").Output()
	host := map[string]any{"cpu": strings.TrimSpace(string(cpu)), "cores": runtime.NumCPU(), "go": runtime.Version(), "os": runtime.GOOS + "/" + runtime.GOARCH,
		"note": "measured beside the running recorder, live predictor and website"}
	for _, a := range strings.Split(*only, ",") {
		fn, ok := map[string]func(*world, string) (map[string]any, error){
			"routing": benchRouting, "ingestion": benchIngest, "predictions": benchPredict, "simulation": benchSim, "load": benchLoad}[a]
		if !ok {
			return fmt.Errorf("unknown area %q", a)
		}
		log.Printf("== %s", a)
		r, err := fn(w, *date)
		if err != nil {
			return fmt.Errorf("%s: %w", a, err)
		}
		r["measured_at"], r["machine"], r["service_date"] = time.Now().UTC().Format(time.RFC3339), host, *date
		res[a] = r
		b, _ := json.Marshal(r)
		log.Printf("%s", b)
	}
	return save(*out, res)
}

func benchRouting(w *world, date string) (map[string]any, error) {
	var n *netw.Network
	var err error
	load := timed(func() { n, err = w.net(date) })
	if err != nil {
		return nil, err
	}
	before := heapMB()
	tt := route.New(n)
	csa, exp := route.NewCSA(tt), route.NewExpanded(tt)
	t := &truth{net: n}
	qs := ods(t, 3000, 1, 6*3600, 20*3600)
	var a, b, c, d []time.Duration
	differ, found := 0, 0
	for _, q := range qs {
		rq := route.Query{Depart: q.depart, Access: q.access, Egress: q.egress, MaxTrips: 12}
		var js []route.Journey
		var x, y int32
		a = append(a, timed(func() { js = tt.Raptor(rq) }))
		b = append(b, timed(func() { x = csa.Arrival(rq) }))
		c = append(c, timed(func() { y = exp.Arrival(rq) }))
		got := int32(route.Inf)
		if len(js) > 0 {
			got = js[len(js)-1].Arrive
			found++
		}
		if got != x || x != y {
			differ++
		}
	}
	for _, q := range qs {
		rq := route.Query{Depart: q.depart, Access: q.access}
		d = append(d, timed(func() { tt.Reach(rq) }))
	}
	total := timed(func() {
		parallel(30000, func(i int) {
			q := qs[i%len(qs)]
			tt.Raptor(route.Query{Depart: q.depart, Access: q.access, Egress: q.egress, MaxTrips: 12})
		})
	})
	r := rand.New(rand.NewSource(4))
	var inc, full []time.Duration
	for i := 0; i < 2000; i++ {
		id := int32(r.Intn(len(n.Trips)))
		x := tt.Times(id)
		y := route.Times{Arr: append([]int32(nil), x.Arr...), Dep: append([]int32(nil), x.Dep...)}
		s := int32(r.Intn(1200))
		for k := range y.Arr {
			y.Arr[k], y.Dep[k] = y.Arr[k]+s, y.Dep[k]+s
		}
		inc = append(inc, timed(func() { tt.With(map[int32]route.Times{id: y}) }))
		if i < 50 {
			full = append(full, timed(func() { route.New(n) }))
		}
	}
	ra, rb, rc, ri, rf := lats(a), lats(b), lats(c), lats(inc), lats(full)
	return map[string]any{
		"graph": map[string]any{"stops": len(n.Stops), "routes": len(n.Routes), "trips": len(n.Trips), "patterns": len(n.Patterns),
			"time_expanded_nodes": exp.Nodes(), "ride_and_wait_edges": exp.Edges, "walk_edges": walkEdges(n)},
		"queries": len(qs), "answered": found, "disagreements": differ,
		"raptor": ra, "connection_scan": rb, "dijkstra_time_expanded": rc, "one_to_all": lats(d),
		"speedup_vs_dijkstra_median": r2(rc.Median / ra.Median), "speedup_vs_dijkstra": r2(rc.Mean / ra.Mean), "speedup_vs_connection_scan": r2(rb.Mean / ra.Mean),
		"parallel_queries_per_s": math.Round(30000 / total.Seconds()),
		"update_one_trip":        ri, "rebuild_timetable": rf, "update_speedup": r2(rf.Mean / ri.Mean),
		"load_feed_s": r2(load.Seconds()), "heap_mb": before,
		"note": "RAPTOR also returns the full Pareto set by number of transfers; the two baselines return arrival time only",
	}, nil
}

func r2(x float64) float64 { return math.Round(x*100) / 100 }

func walkEdges(n *netw.Network) (c int) {
	for _, e := range n.Walk {
		c += len(e)
	}
	return
}

func benchIngest(w *world, _ string) (map[string]any, error) {
	dir, err := os.MkdirTemp("", "ripple")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(dir)
	path := filepath.Join(dir, "events.log")
	l, err := events.OpenLog(path)
	if err != nil {
		return nil, err
	}
	var files int
	var fresh []events.Ping
	d := timed(func() { files, fresh, err = l.Ingest(w.raw) })
	if err != nil {
		return nil, err
	}
	veh, trips := map[string]bool{}, map[string]bool{}
	var lag []float64
	for _, p := range fresh {
		veh[p.Vehicle], trips[p.StartDate+p.Trip] = true, true
		lag = append(lag, float64(p.Fetched-p.TS))
	}
	sort.Float64s(lag)
	n, dup := l.Len(), l.Dup
	var spans [][2]int64 // recorded stretches: a random moment in a gap would rebuild nothing
	last := int64(0)
	if err := l.Range(0, math.MaxInt64, func(p events.Ping) {
		if p.Fetched-last > 600 {
			spans = append(spans, [2]int64{p.Fetched, p.Fetched})
		}
		last = p.Fetched
		spans[len(spans)-1][1] = last
	}); err != nil {
		return nil, err
	}
	lo, hi := l.Bounds()
	l.Close()
	// decoding alone, from memory, to separate the CPU cost from the disk's
	paths, err := events.Snapshots(w.raw, 0)
	if err != nil {
		return nil, err
	}
	// crash: cut the last record in half, reopen, and check nothing else is lost
	st, err := os.Stat(path)
	if err != nil {
		return nil, err
	}
	if err := os.Truncate(path, st.Size()-20); err != nil {
		return nil, err
	}
	var back *events.Log
	rec := timed(func() { back, err = events.OpenLog(path) })
	if err != nil {
		return nil, err
	}
	kept := back.Len()
	var rep []time.Duration
	r := rand.New(rand.NewSource(1))
	for range 300 {
		at := int64(-1)
		for at < 0 {
			x := lo + r.Int63n(hi-lo)
			for _, z := range spans {
				if x >= z[0] && x <= z[1] {
					at = x
				}
			}
		}
		rep = append(rep, timed(func() { back.Replay(at) }))
	}
	seenAll := 0
	scan := timed(func() { back.Range(0, math.MaxInt64, func(events.Ping) { seenAll++ }) })
	back.Close()
	return map[string]any{"snapshots": len(paths), "files_ingested": files, "events": n, "repeats_dropped": dup, "vehicles": len(veh), "trip_days": len(trips),
		"seconds": r2(d.Seconds()), "events_per_s": math.Round(float64(n) / d.Seconds()), "log_mb": r2(float64(st.Size()) / 1e6),
		"feed_delay_s":      map[string]float64{"median": quant(lag, .5), "p95": quant(lag, .95)},
		"crash_recovery_ms": r2(float64(rec) / 1e6), "events_lost_in_crash": n - kept, "rebuild_past_moment": lats(rep),
		"full_scan_events_per_s": math.Round(float64(seenAll) / scan.Seconds()),
		"note":                   "real recorded CapMetro snapshots read from disk; one writer thread"}, nil
}

func benchPredict(w *world, date string) (map[string]any, error) {
	n, err := w.net(date)
	if err != nil {
		return nil, err
	}
	m, err := w.model("delay_model.json")
	if err != nil {
		return nil, err
	}
	l, err := events.ReadLog(w.path("events.log"))
	if err != nil {
		return nil, err
	}
	defer l.Close()
	t := &truth{net: n, log: l}
	base := route.New(n)
	now := int32(16 * 3600)
	v := t.view(m, now, 1)
	var up, pl, ab []time.Duration
	for range 50 {
		up = append(up, timed(func() { rely.NewPlanner(t.view(m, now, 1), base) }))
	}
	p := rely.NewPlanner(v, base)
	qs := ods(t, 1000, 2, now, now+3600)
	for i, q := range qs {
		rq := route.Query{Depart: q.depart, Access: q.access, Egress: q.egress}
		pl = append(pl, timed(func() { p.Plans(rq, q.depart+3600) }))
		if i < 150 {
			ab = append(ab, timed(func() { p.ArriveBy(rq, now+7200, 0.9, now) }))
		}
	}
	draws := 0
	ids := make([]int32, 0, len(v.Obs))
	for id := range v.Obs {
		ids = append(ids, id)
	}
	d := timed(func() {
		for draws < 3_000_000 {
			id := ids[draws/400%len(ids)]
			v.Time(id, n.Trips[id].End(), draws%400)
			draws++
		}
	})
	st, _ := os.Stat(w.path("delay_model.json"))
	return map[string]any{"buses_live": len(v.Obs), "refresh_all_forecasts": lats(up), "plan_with_400_futures_per_option": lats(pl),
		"arrive_by": lats(ab), "delay_draws_per_s": math.Round(float64(draws) / d.Seconds()), "model_kb": r2(float64(st.Size()) / 1e3)}, nil
}

// scenarios builds a reproducible mix of disruptions across the day and the city.
func scenarios(n *netw.Network, count int, seed int64) [][]sim.Event {
	r := rand.New(rand.NewSource(seed))
	kinds := []string{sim.Late, sim.Breakdown, sim.CloseStop, sim.CloseRoad, sim.CancelLine, sim.LessOften, sim.MoreBuses, sim.Traffic, sim.Demand}
	var out [][]sim.Event
	for len(out) < count {
		k := kinds[len(out)%len(kinds)]
		trip := int32(r.Intn(len(n.Trips)))
		t := &n.Trips[trip]
		if t.Start() < 6*3600 || t.Start() > 19*3600 {
			continue
		}
		s := n.Stops[n.Patterns[t.Pattern].Stops[len(t.Arr)/2]]
		e := sim.Event{Kind: k, Trip: trip, Route: t.Route, Lat: s.Lat, Lon: s.Lon, Radius: 500 + float64(r.Intn(1000)),
			From: t.Start() + 300, To: t.Start() + 7500}
		e.Value = map[string]float64{sim.Late: 300 + float64(r.Intn(1500)), sim.CloseRoad: 300, sim.LessOften: 2, sim.MoreBuses: 4,
			sim.Traffic: 1.2 + r.Float64(), sim.Demand: 1.5 + 2*r.Float64()}[k]
		out = append(out, []sim.Event{e})
	}
	return out
}

func benchSim(w *world, date string) (map[string]any, error) {
	n, err := w.net(date)
	if err != nil {
		return nil, err
	}
	m, err := w.model("delay_model.json")
	if err != nil {
		return nil, err
	}
	tw := sim.New(n, m, 42)
	tw.Base(0)
	mix := scenarios(n, 180, 6)
	var full, spread []time.Duration
	byKind := map[string][]float64{}
	differ, touched := 0, 0.0
	for _, es := range mix {
		var a, b *sim.Run
		full = append(full, timed(func() { a = tw.Full(es, 0) }))
		spread = append(spread, timed(func() { b = tw.Spread(es, 0) }))
		if !reflect.DeepEqual(a.Arr, b.Arr) || !reflect.DeepEqual(a.Dep, b.Dep) || !reflect.DeepEqual(a.End, b.End) {
			differ++
		}
		byKind[es[0].Kind] = append(byKind[es[0].Kind], float64(full[len(full)-1])/float64(spread[len(spread)-1]))
		touched += float64(len(b.Touched())) / float64(len(mix))
	}
	per := map[string]float64{}
	for k, x := range byKind {
		sort.Float64s(x)
		per[k] = r2(quant(x, .5))
	}
	var study []time.Duration
	for k := range 32 {
		tw.Base(k)
	}
	for _, es := range mix {
		study = append(study, timed(func() { tw.Study(es, 32) }))
	}
	lf, ls := lats(full), lats(spread)
	return map[string]any{"scenarios": len(mix), "stop_events_per_day": n.Events, "disagreements": differ,
		"full_day": lf, "affected_only": ls, "speedup_mean": r2(lf.Mean / ls.Mean), "speedup_median": r2(lf.Median / ls.Median), "median_speedup_by_kind": per,
		"mean_trips_recomputed": r2(touched), "trips": len(n.Trips), "simulated_stop_events_per_s": math.Round(float64(n.Events) / (lf.Mean / 1e3)),
		"report_with_32_futures": lats(study), "interventions": interventions(tw), "planned_connections": len(tw.Conns)}, nil
}

// interventions: 120 breakdowns of busy buses, answered three ways, in the same futures.
func interventions(tw *sim.Twin) any {
	n := tw.Net
	r := rand.New(rand.NewSource(8))
	type row struct{ missed, wait, lost, recovery [4]float64 }
	rows := make([]row, 120)
	var es [][]sim.Event
	for len(es) < len(rows) {
		id := int32(r.Intn(len(n.Trips)))
		t := &n.Trips[id]
		if t.Start() < 6*3600 || t.Start() > 18*3600 || len(n.Patterns[t.Pattern].Trips) < 20 {
			continue
		}
		es = append(es, []sim.Event{{Kind: sim.Breakdown, Trip: id, Route: t.Route, From: t.Start() + (t.End()-t.Start())/2, To: 30 * 3600}})
	}
	for i, e := range es {
		spare := sim.Event{Kind: sim.Standby, Route: -1, From: e[0].From, To: 30 * 3600, Value: 1200}
		hold := sim.Event{Kind: sim.Hold, Route: e[0].Route, From: e[0].From, To: e[0].From + 7200, Value: 0.6}
		for k, x := range [][]sim.Event{e, append(e[:1:1], spare), append(e[:1:1], hold), append(e[:1:1], spare, hold)} {
			rep, err := tw.Study(x, 16)
			if err != nil {
				panic(err)
			}
			rows[i].missed[k], rows[i].lost[k] = rep.BrokenAfter-rep.BrokenBefore, rep.Lost
			rows[i].wait[k], rows[i].recovery[k] = rep.WaitAfter-rep.WaitBefore, rep.RecoveryMin
		}
	}
	names := []string{"nothing", "spare_bus_20_min", "hold_to_60pct_gap", "spare_bus_and_hold"}
	out := map[string]any{"breakdowns": len(rows), "futures_each": 16, "note": "simulated"}
	sum := func(f func(row) float64) (s float64) {
		for _, x := range rows {
			s += f(x) / float64(len(rows))
		}
		return
	}
	for k, name := range names {
		missed, base := sum(func(x row) float64 { return x.missed[k] }), sum(func(x row) float64 { return x.missed[0] })
		boot := make([]float64, 1000)
		for i := range boot {
			var a, b float64
			for range rows {
				x := rows[r.Intn(len(rows))]
				a, b = a+x.missed[k], b+x.missed[0]
			}
			boot[i] = 1 - a/b
		}
		sort.Float64s(boot)
		out[name] = map[string]any{"extra_missed_connections": r2(missed), "reduction": r2(1 - missed/base), "reduction_ci95": [2]float64{r2(boot[25]), r2(boot[975])},
			"lost_trips": r2(sum(func(x row) float64 { return x.lost[k] })), "extra_wait_s": r2(sum(func(x row) float64 { return x.wait[k] })),
			"recovery_min": r2(sum(func(x row) float64 { return x.recovery[k] }))}
	}
	return out
}

// benchLoad drives the real HTTP server over TCP with users who pause between requests.
func benchLoad(w *world, date string) (map[string]any, error) {
	m, err := w.model("delay_model.json")
	if err != nil {
		return nil, err
	}
	n, err := w.net(date)
	if err != nil {
		return nil, err
	}
	dir, err := os.MkdirTemp("", "ripple")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(dir)
	// the recorded afternoon plays again in real time: snapshots appear in the folder when their
	// moment comes, so the server stores and publishes new positions throughout the test
	began, first := time.Now(), n.Midnight+16*3600
	clock := func() int64 { return first + int64(time.Since(began).Seconds()) }
	paths, err := events.Snapshots(w.raw, (first-3*3600-600)*1000) // replays reach three hours back
	if err != nil {
		return nil, err
	}
	reveal := func(until int64) error {
		for len(paths) > 0 {
			ms, _ := strconv.ParseInt(strings.TrimSuffix(filepath.Base(paths[0]), ".pb.gz"), 10, 64)
			if ms/1000 > until {
				return nil
			}
			full, err := filepath.Abs(paths[0])
			if err != nil {
				return err
			}
			rel, err := filepath.Rel(w.raw, paths[0])
			if err != nil {
				return err
			}
			to := filepath.Join(dir, rel)
			if err := os.MkdirAll(filepath.Dir(to), 0o755); err != nil {
				return err
			}
			if err := os.Symlink(full, to); err != nil {
				return err
			}
			paths = paths[1:]
		}
		return nil
	}
	if err := reveal(first); err != nil {
		return nil, err
	}
	l, err := events.OpenLog(filepath.Join(dir, "events.log"))
	if err != nil {
		return nil, err
	}
	defer l.Close()
	now := first
	s := &server.Server{GTFS: w.gtfs, Raw: dir, Data: w.data, Results: "docs/results", Loc: w.loc, Model: m, Log: l, Clock: clock}
	if err := s.Start(); err != nil {
		return nil, err
	}
	stop := make(chan struct{})
	ran := make(chan struct{})
	go func() { defer close(ran); s.Run(2*time.Second, stop) }()
	defer func() { close(stop); <-ran }()
	go func() {
		for {
			select {
			case <-stop:
				return
			case <-time.After(time.Second):
				if err := reveal(clock()); err != nil {
					log.Printf("replaying snapshots: %v", err)
				}
			}
		}
	}()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return nil, err
	}
	h := &http.Server{Handler: s.Handler()}
	go h.Serve(ln)
	defer h.Close()
	url := "http://" + ln.Addr().String() + "/v1"
	const users, streams, secs = 1500, 1000, 20
	c := &http.Client{Timeout: 15 * time.Second, Transport: &http.Transport{MaxIdleConnsPerHost: users, MaxConnsPerHost: users}}
	qs := ods(&truth{net: n}, 4000, 12, 16*3600, 18*3600)
	mix := scenarios(n, 20000, 14) // enough that few requests repeat and the cache cannot carry the test
	var next atomic.Int64
	post := func(path string, v any) (*http.Response, error) {
		b, _ := json.Marshal(v)
		return c.Post(url+path, "application/json", bytes.NewReader(b))
	}
	pt := func(e []netw.Edge) map[string]float64 {
		x := n.Stops[e[0].Stop]
		return map[string]float64{"lat": x.Lat, "lon": x.Lon}
	}
	// live stream fan-out: 1,000 maps stay open during the whole test
	var open sync.WaitGroup
	var recv atomic.Int64
	sc := &http.Client{Transport: &http.Transport{MaxConnsPerHost: streams}}
	for range streams {
		open.Add(1)
		go func() {
			res, err := sc.Get(url + "/stream")
			if err != nil {
				open.Done()
				return
			}
			defer res.Body.Close()
			b := make([]byte, 64<<10)
			first := true
			var tail []byte
			for {
				k, err := res.Body.Read(b)
				tail = append(tail, b[:k]...)
				for {
					i := bytes.Index(tail, []byte("\n\n"))
					if i < 0 {
						break
					}
					data := bytes.Contains(tail[:i], []byte("data:")) // not a heartbeat
					tail = tail[i+2:]
					if !data {
						continue
					}
					if first {
						first = false
						open.Done()
					} else {
						recv.Add(1)
					}
				}
				if err != nil {
					return
				}
			}
		}()
	}
	open.Wait()
	var mu sync.Mutex
	got := map[string][]time.Duration{}
	why := map[string]int{} // failures by request, status and message
	var fails, busy atomic.Int64
	end := time.Now().Add(secs * time.Second)
	var wg sync.WaitGroup
	for u := range users {
		wg.Add(1)
		go func() {
			defer wg.Done()
			r := rand.New(rand.NewSource(int64(u)))
			time.Sleep(time.Duration(r.Intn(3000)) * time.Millisecond)
			for time.Now().Before(end) {
				q := qs[r.Intn(len(qs))]
				kind := []string{"vehicles", "vehicles", "vehicles", "vehicles", "plan", "plan", "plan", "plan", "arrive-by", "reach", "reach-confident", "scenario", "scenario", "cascade", "replay", "network"}[r.Intn(16)]
				t := time.Now()
				var res *http.Response
				var err error
				switch kind {
				case "vehicles":
					res, err = c.Get(url + "/vehicles")
				case "plan":
					res, err = post("/plan", map[string]any{"from": pt(q.access), "to": pt(q.egress), "depart": n.Midnight + int64(q.depart), "deadline": n.Midnight + int64(q.depart) + 3600})
				case "arrive-by":
					res, err = post("/arrive-by", map[string]any{"from": pt(q.access), "to": pt(q.egress), "deadline": n.Midnight + int64(q.depart) + 5400, "confidence": 0.9})
				case "reach-confident":
					res, err = post("/reach", map[string]any{"from": pt(q.access), "depart": n.Midnight + int64(q.depart), "mode": "confident", "confidence": 0.9, "minutes": 45})
				case "cascade":
					v := s.LateTrips(120)
					res, err = c.Get(url + "/cascade?trip=" + v[r.Intn(len(v))])
				case "replay":
					res, err = c.Get(fmt.Sprintf("%s/replay?at=%d", url, now-int64(r.Intn(3*3600))))
				case "network":
					res, err = c.Get(url + "/network")
				case "reach":
					res, err = post("/reach", map[string]any{"from": pt(q.access), "depart": n.Midnight + int64(q.depart), "mode": "expected", "minutes": 45})
				case "scenario":
					e := mix[int(next.Add(1))%len(mix)][0]
					ev := map[string]any{"kind": e.Kind, "lat": e.Lat, "lon": e.Lon, "radius_m": e.Radius, "from": n.Midnight + int64(e.From), "to": n.Midnight + int64(e.To), "value": e.Value, "route": n.Routes[e.Route].Short}
					if e.Kind == sim.Late || e.Kind == sim.Breakdown {
						ev["trip"] = n.Trips[e.Trip].ID
					}
					res, err = post("/scenario", map[string]any{"at": now, "events": []any{ev}})
				}
				note := ""
				if err != nil {
					note = kind + ": " + err.Error()
				} else {
					body, err := io.ReadAll(res.Body)
					res.Body.Close()
					if err != nil {
						note = kind + ": " + err.Error()
					} else if res.StatusCode != http.StatusOK {
						note = fmt.Sprintf("%s: %d %s", kind, res.StatusCode, bytes.TrimSpace(body[:min(len(body), 160)]))
					}
				}
				d := time.Since(t)
				mu.Lock()
				if note == "" {
					got[kind] = append(got[kind], d) // only answers count towards the timings
				} else {
					why[note]++
					if res != nil && res.StatusCode == http.StatusServiceUnavailable {
						busy.Add(1)
					} else {
						fails.Add(1)
					}
				}
				mu.Unlock()
				time.Sleep(time.Duration(1000+r.Intn(3000)) * time.Millisecond)
			}
		}()
	}
	wg.Wait()
	total := 0
	by := map[string]any{}
	var every []time.Duration
	for k, v := range got {
		total += len(v)
		every = append(every, v...)
		by[k] = lats(v)
	}
	during := recv.Load()
	const frames = 100
	var fan []time.Duration
	for range frames {
		want := recv.Load() + streams
		fan = append(fan, timed(func() {
			s.Broadcast()
			for t := time.Now(); recv.Load() < want && time.Since(t) < 3*time.Second; {
				time.Sleep(200 * time.Microsecond)
			}
		}))
	}
	hit, miss := s.CacheCounts()
	return map[string]any{"users": users, "seconds": secs, "requests": total, "requests_per_s": math.Round(float64(total) / secs), "failed": fails.Load(), "failures": why, "turned_away_busy": busy.Load(),
		"all": lats(every), "by_request": by, "scenario_cache_hit_rate": r2(float64(hit) / max(1, float64(hit+miss))),
		"streams": map[string]any{"open": streams, "frames": frames, "open_during_load": true, "delivered_during_load": during, "time_to_reach_every_client": lats(fan)}, "heap_mb": heapMB(),
		"note": "synthetic users pausing 1-4 s between requests, on the same machine as the server, over loopback TCP; a recorded afternoon plays in real time, so new positions are stored and streamed during the test"}, nil
}
