// Package server is the engine's HTTP API. Places and plans arrive in POST bodies, never in URLs,
// and requests are not logged, so nobody's trips end up in a log file.
package server

import (
	"compress/gzip"
	"context"
	"encoding/csv"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"ripple/engine/delay"
	"ripple/engine/events"
	"ripple/engine/netw"
	"ripple/engine/rely"
	"ripple/engine/route"
	"ripple/engine/sim"
)

// Observe turns placed buses into what the planner knows. The backtests use it too.
func Observe(n *netw.Network, m *delay.Model, buses []events.Bus, cancelled map[int32]bool, now int32, seed uint64) *delay.View {
	v := &delay.View{Net: n, Model: m, Now: now, Obs: map[int32]delay.Obs{}, Waiting: map[int32]bool{}, Seed: seed}
	at := map[int32]int64{}
	for _, b := range buses {
		if b.Index < 0 || b.TS <= at[b.Index] || b.Delay < -1800 || b.Delay > 7200 {
			continue // unknown trip, older duplicate, or not believable
		}
		at[b.Index] = b.TS
		if b.Sched <= n.Trips[b.Index].Dep[0] {
			v.Waiting[b.Index] = true
			continue
		}
		v.Obs[b.Index] = delay.Obs{Sched: b.Sched, Delay: b.Delay, Age: max(0, now-int32(b.TS-n.Midnight))}
	}
	v.Cancelled = map[int32]bool{}
	for id := range cancelled {
		if _, running := v.Obs[id]; !running { // a bus seen on the road beats the announcement
			v.Cancelled[id] = true
		}
	}
	return v.Ready()
}

// Cancelled finds the day's announced cancellations in the network, last night's trips included.
func Cancelled(n *netw.Network, all map[events.Cancel]bool) map[int32]bool {
	out := map[int32]bool{}
	for c := range all {
		if id, ok := n.FindTrip(c.Trip, false); ok && c.Date == n.Date {
			out[id] = true
		} else if id, ok := n.FindTrip(c.Trip, true); ok && c.Date < n.Date {
			out[id] = true
		}
	}
	return out
}

// day is everything derived from one service day's timetable.
type day struct {
	gen    int64 // tells answers from before a reload apart from later ones
	gtfs   string
	model  *delay.Model
	net    *netw.Network
	tt     *route.Timetable
	twin   *sim.Twin
	hubs   []int32 // the stops with most service, for accessibility
	routes map[string]int32
	// drawing is the reply for /network: built by the first request, then shared
	drawing func() (json.RawMessage, error)
}

// moment is one consistent picture of the network. Requests read it without locks.
type moment struct {
	day      *day
	now      int64
	buses    []events.Bus
	view     *delay.View
	planner  *rely.Planner
	version  int64
	feedAge  int64
	cascades *sync.Map // trip -> finished knock-on report
	// noService: the timetable has nothing for today, so an older day stands in
	noService bool
}

type Server struct {
	GTFS, Raw, Data, Results string
	Loc                      *time.Location
	Model                    *delay.Model
	Log                      *events.Log
	Clock                    func() int64
	Origins                  map[string]bool
	// Newest returns the newest timetable and delay model, or the given ones when nothing changed.
	Newest func(gtfs string, m *delay.Model) (string, *delay.Model, error)

	mu          sync.Mutex
	days        map[string]*slot
	used        []string
	live        atomic.Pointer[moment]
	state       events.State
	subs        map[chan []byte]bool
	subMu       sync.Mutex
	heavy       chan struct{} // plans, reach and replays running at once
	loads       chan struct{} // service days being read from the timetable
	sims        chan struct{} // simulations: each already uses every core, and must not hold up plans
	cache       *lru
	history     atomic.Pointer[map[string]*record]
	started     time.Time
	stat        stats
	historyAt   time.Time    // when the loaded arrivals file was written
	stale       atomic.Value // why a newer timetable or model is not in use, for /v1/health
	made        atomic.Int64 // days loaded so far
	cancels     atomic.Pointer[map[events.Cancel]bool]
	cancelsFrom string // the snapshot they were read from
	checked     int64  // last look for a newer timetable or model
	sent        int64  // last frame on the live stream
	spanMu      sync.Mutex
	spans       [][2]int64 // stretches of time with recordings
}

type stats struct {
	requests, errors, busy, events, refreshes atomic.Int64
	refreshNs                                 atomic.Int64
}

func (s *Server) Start() error {
	s.days, s.subs, s.state = map[string]*slot{}, map[chan []byte]bool{}, events.State{}
	s.heavy = make(chan struct{}, max(2, runtime.GOMAXPROCS(0)-3))
	s.sims, s.loads = make(chan struct{}, 3), make(chan struct{}, 2)
	s.cache, s.started = newLRU(128), time.Now()
	if s.Clock == nil {
		s.Clock = func() int64 { return time.Now().Unix() }
	}
	if err := s.loadHistory(); err != nil {
		log.Printf("no arrival history: %v", err)
	}
	if a, b := s.Log.Bounds(); b > 0 {
		if err := s.Log.Range(a, b, s.span); err != nil {
			return err
		}
	}
	return s.Refresh()
}

// span extends the list of recorded stretches. A silence over ten minutes starts a new one.
func (s *Server) span(p events.Ping) {
	s.spanMu.Lock()
	defer s.spanMu.Unlock()
	if k := len(s.spans) - 1; k < 0 || p.Fetched-s.spans[k][1] > 600 {
		s.spans = append(s.spans, [2]int64{p.Fetched, p.Fetched})
	} else {
		s.spans[k][1] = max(s.spans[k][1], p.Fetched)
	}
}

func (s *Server) date(unix int64) string { return time.Unix(unix, 0).In(s.Loc).Format("20060102") }

// slot is one service day, loaded by the first request that needs it.
type slot struct {
	once sync.Once
	done atomic.Bool
	d    *day
	err  error
}

const keepDays = 5

// Day returns a service day, loading it at most once at a time and without holding up other days.
// The least recently used one makes room; the live day always stays.
func (s *Server) Day(date string) (*day, error) {
	live := ""
	if m := s.live.Load(); m != nil {
		live = m.day.net.Date
	}
	s.mu.Lock()
	x := s.days[date]
	if x == nil {
		x = &slot{}
		s.days[date] = x
	}
	s.used = append(slices.DeleteFunc(s.used, func(u string) bool { return u == date }), date)
	if len(s.used) > keepDays {
		if i := slices.IndexFunc(s.used, func(u string) bool { return u != live && s.days[u].done.Load() }); i >= 0 {
			delete(s.days, s.used[i])
			s.used = slices.Delete(s.used, i, i+1)
		}
	}
	gtfs, model := s.GTFS, s.Model
	s.mu.Unlock()
	x.once.Do(func() {
		s.loads <- struct{}{} // asking for many days at once must not read the timetable many times over
		defer func() { <-s.loads; x.done.Store(true) }()
		x.d, x.err = s.load(gtfs, model, date)
	})
	if x.err != nil {
		s.mu.Lock()
		if s.days[date] == x {
			delete(s.days, date) // a newer feed may have it
			s.used = slices.DeleteFunc(s.used, func(u string) bool { return u == date })
		}
		s.mu.Unlock()
	}
	return x.d, x.err
}

// reload swaps in a newer timetable or delay model once today's service loads from it.
func (s *Server) reload(now int64) {
	if s.Newest == nil || now-s.checked < 60 {
		return
	}
	s.checked = now
	if st, err := os.Stat(filepath.Join(s.Data, "arrivals.csv")); err == nil && st.ModTime().After(s.historyAt) {
		if err := s.loadHistory(); err != nil {
			log.Printf("keeping the current reliability history: %v", err)
		}
	}
	gtfs, model, err := s.Newest(s.GTFS, s.Model)
	if err == nil && gtfs != s.GTFS {
		if _, err = netw.Load(gtfs, s.date(now), s.Loc); err != nil {
			gtfs = s.GTFS // a bad timetable must not hold back a good model
		}
	}
	if err != nil {
		s.stale.Store("keeping the current timetable or model: a newer one does not load")
		log.Printf("a newer timetable or model does not load: %v", err)
		if model == nil {
			return
		}
	} else {
		s.stale.Store("")
	}
	if gtfs == s.GTFS && model == s.Model {
		return
	}
	s.mu.Lock()
	s.GTFS, s.Model, s.days, s.used = gtfs, model, map[string]*slot{}, nil
	s.mu.Unlock()
	s.cache.clear()
	log.Printf("now using %s, model trained on %v", filepath.Base(gtfs), model.TrainedOn)
}

func (s *Server) load(gtfs string, model *delay.Model, date string) (*day, error) {
	n, err := netw.Load(gtfs, date, s.Loc)
	if err != nil {
		return nil, err
	}
	d := &day{gen: s.made.Add(1), gtfs: gtfs, model: model, net: n, tt: route.New(n), twin: sim.New(n, model, 42), routes: map[string]int32{}}
	d.drawing = sync.OnceValues(func() (json.RawMessage, error) { return draw(d) })
	for i, r := range n.Routes {
		d.routes[r.Short], d.routes[r.ID] = int32(i), int32(i)
	}
	count := make([]int, len(n.Stops))
	for _, p := range n.Patterns {
		for _, st := range p.Stops {
			count[st] += len(p.Trips)
		}
	}
	ids := make([]int32, len(n.Stops))
	for i := range ids {
		ids[i] = int32(i)
	}
	sort.Slice(ids, func(a, b int) bool { return count[ids[a]] > count[ids[b]] })
	for _, id := range ids { // spread out: not eight stops on one corner
		far := true
		for _, h := range d.hubs {
			far = far && netw.Dist(n.Stops[id].Lat, n.Stops[id].Lon, n.Stops[h].Lat, n.Stops[h].Lon) > 1500
		}
		if far {
			if d.hubs = append(d.hubs, id); len(d.hubs) == 8 {
				break
			}
		}
	}
	return d, nil
}

// Refresh ingests new snapshots and publishes the next moment.
func (s *Server) Refresh() error {
	t := time.Now()
	now := s.Clock()
	prev := s.live.Load()
	// store first: a missing timetable must not stop the record
	_, fresh, err := s.Log.Ingest(s.Raw)
	if err != nil {
		return err
	}
	s.stat.events.Add(int64(len(fresh)))
	s.readCancels()
	s.reload(now)
	d, err := s.Day(s.date(now))
	noService := err != nil
	if noService {
		if prev == nil {
			return err
		}
		d = prev.day
	}
	if prev == nil {
		if s.state, err = s.Log.Replay(now); err != nil {
			return err
		}
	}
	for _, p := range fresh {
		s.state.Apply(p)
		s.span(p)
	}
	for k, p := range s.state {
		if now-p.TS > events.StaleS {
			delete(s.state, k)
		}
	}
	_, newest := s.Log.Bounds()
	m := s.moment(d, s.state.Buses(d.net, now), now)
	m.feedAge, m.noService = now-newest, noService
	if m.cascades = new(sync.Map); prev != nil && len(fresh) == 0 && prev.day == d {
		m.cascades = prev.cascades // nothing moved, so finished reports still hold
	}
	if prev != nil {
		m.version = prev.version + 1
	}
	s.live.Store(m)
	s.stat.refreshes.Add(1)
	s.stat.refreshNs.Store(int64(time.Since(t)))
	// also when nothing arrives, so open maps see the data grow old
	if len(fresh) > 0 || prev == nil || now-s.sent >= 15 {
		s.sent = now
		s.publish(m)
	}
	return nil
}

// readCancels takes the newest list of cancelled trips. If it cannot be read the last one stands.
func (s *Server) readCancels() {
	if s.cancels.Load() == nil {
		s.cancels.Store(&map[events.Cancel]bool{})
	}
	path := events.LatestTripUpdates(s.Raw)
	if path == "" || path == s.cancelsFrom {
		return
	}
	c, err := events.ReadCancelled(path)
	if err != nil {
		log.Printf("cancellations: %v", err)
		return
	}
	s.cancelsFrom = path
	s.cancels.Store(&c)
}

func (s *Server) moment(d *day, buses []events.Bus, now int64) *moment {
	sort.Slice(buses, func(a, b int) bool { return buses[a].Vehicle < buses[b].Vehicle })
	v := Observe(d.net, d.model, buses, Cancelled(d.net, *s.cancels.Load()), int32(now-d.net.Midnight), 42)
	return &moment{day: d, now: now, buses: buses, view: v, planner: rely.NewPlanner(v, d.tt)}
}

func (s *Server) publish(m *moment) {
	b, err := json.Marshal(s.vehicles(m))
	if err != nil {
		return
	}
	msg := []byte(fmt.Sprintf("id: %d\ndata: %s\n\n", m.version, b))
	s.subMu.Lock()
	defer s.subMu.Unlock()
	for c := range s.subs {
		select {
		case c <- msg:
		default: // a slow reader misses a frame; the next one is complete anyway
		}
	}
}

// Run refreshes every interval until stop closes. A failed refresh keeps the last good picture.
func (s *Server) Run(every time.Duration, stop <-chan struct{}) {
	t := time.NewTicker(every)
	defer t.Stop()
	for {
		select {
		case <-stop:
			return
		case <-t.C:
			if err := s.Refresh(); err != nil {
				s.stat.errors.Add(1)
				log.Printf("refresh: %v", err)
			}
		}
	}
}

// record is one route's observed punctuality.
type record struct {
	n, ok  int
	delays []float64
	byDay  map[string][2]int
}

func (s *Server) loadHistory() error {
	f, err := os.Open(filepath.Join(s.Data, "arrivals.csv"))
	if err != nil {
		return err
	}
	defer f.Close()
	if st, err := f.Stat(); err == nil {
		s.historyAt = st.ModTime()
	}
	history := map[string]*record{}
	rows, err := csv.NewReader(f).ReadAll()
	if err != nil {
		return err
	}
	routes := map[string]string{}
	for _, r := range rows[1:] {
		d, err := s.Day(r[0])
		if err != nil {
			continue
		}
		key := r[0] + r[1]
		id, ok := routes[key]
		if !ok {
			if t, found := d.net.FindTrip(r[1], false); found {
				id = d.net.Routes[d.net.Trips[t].Route].Short
			}
			routes[key] = id
		}
		if id == "" {
			continue
		}
		x, err := strconv.ParseFloat(r[4], 64)
		if err != nil {
			continue
		}
		h := history[id]
		if h == nil {
			h = &record{byDay: map[string][2]int{}}
			history[id] = h
		}
		c := h.byDay[r[0]]
		h.n++
		c[1]++
		if x >= -60 && x <= 300 {
			h.ok++
			c[0]++
		}
		h.byDay[r[0]] = c
		h.delays = append(h.delays, x)
	}
	for _, h := range history {
		sort.Float64s(h.delays)
	}
	s.history.Store(&history)
	return nil
}

type apiError struct {
	code int
	msg  string
}

func (e apiError) Error() string { return e.msg }
func bad(format string, a ...any) error {
	return apiError{http.StatusBadRequest, fmt.Sprintf(format, a...)}
}

// enter waits up to five seconds for a turn.
func (s *Server) enter(ctx context.Context, slots chan struct{}) (leave func(), err error) {
	t := time.NewTimer(5 * time.Second)
	defer t.Stop()
	select {
	case slots <- struct{}{}:
		return func() { <-slots }, nil
	case <-ctx.Done():
	case <-t.C:
		s.stat.busy.Add(1)
	}
	return nil, apiError{http.StatusServiceUnavailable, "The engine is busy. Try again in a few seconds."}
}

func (s *Server) handle(slots chan struct{}, fn func(r *http.Request) (any, error)) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		s.stat.requests.Add(1)
		v, err := func() (any, error) {
			if slots != nil {
				leave, err := s.enter(r.Context(), slots)
				if err != nil {
					return nil, err
				}
				defer leave() // before writing: a slow reader must not hold the slot
			}
			return fn(r)
		}()
		if err != nil {
			s.stat.errors.Add(1)
			var a apiError
			if errors.As(err, &a) {
				if a.code == http.StatusServiceUnavailable {
					w.Header().Set("Retry-After", "2")
				}
				reply(w, a.code, map[string]string{"error": a.msg})
				return
			}
			log.Printf("%s: %v", r.URL.Path, err)
			reply(w, http.StatusInternalServerError, map[string]string{"error": "Something went wrong in the engine."})
			return
		}
		if raw, ok := v.(json.RawMessage); ok {
			send(w, r, http.StatusOK, raw)
			return
		}
		b, err := json.Marshal(v)
		if err != nil {
			reply(w, http.StatusInternalServerError, map[string]string{"error": "encoding failed"})
			return
		}
		send(w, r, http.StatusOK, b)
	}
}

// send writes JSON, compressed when that helps, and gives up on a client that does not read.
func send(w http.ResponseWriter, r *http.Request, code int, b []byte) {
	http.NewResponseController(w).SetWriteDeadline(time.Now().Add(20 * time.Second))
	w.Header().Set("Content-Type", "application/json")
	w.Header().Add("Vary", "Accept-Encoding")
	if len(b) < 4096 || !strings.Contains(r.Header.Get("Accept-Encoding"), "gzip") {
		w.WriteHeader(code)
		w.Write(b)
		return
	}
	w.Header().Set("Content-Encoding", "gzip")
	w.WriteHeader(code)
	z, _ := gzip.NewWriterLevel(w, gzip.BestSpeed)
	z.Write(b)
	z.Close()
}

func reply(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	b, err := json.Marshal(v)
	if err != nil {
		http.Error(w, `{"error":"encoding failed"}`, http.StatusInternalServerError)
		return
	}
	w.WriteHeader(code)
	w.Write(b)
}

func body(r *http.Request, v any) error {
	d := json.NewDecoder(http.MaxBytesReader(nil, r.Body, 16<<10))
	d.DisallowUnknownFields()
	if err := d.Decode(v); err != nil {
		return bad("The request could not be read: %v", err)
	}
	return nil
}

func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /v1/health", s.handle(nil, s.health))
	mux.HandleFunc("GET /v1/network", s.handle(nil, s.network))
	mux.HandleFunc("GET /v1/vehicles", s.handle(nil, func(*http.Request) (any, error) { return s.vehicles(s.live.Load()), nil }))
	mux.HandleFunc("GET /v1/stream", s.stream)
	mux.HandleFunc("GET /v1/reliability", s.handle(nil, s.reliability))
	mux.HandleFunc("GET /v1/validation", s.handle(nil, s.file("engine_backtest.json")))
	mux.HandleFunc("GET /v1/benchmarks", s.handle(nil, s.file("engine_bench.json")))
	mux.HandleFunc("GET /v1/bunching", s.handle(s.heavy, s.bunching))
	mux.HandleFunc("GET /v1/replay", s.handle(s.heavy, s.replay))
	mux.HandleFunc("GET /v1/replay/range", s.handle(s.heavy, s.replayRange))
	mux.HandleFunc("POST /v1/plan", s.handle(s.heavy, s.plan))
	mux.HandleFunc("POST /v1/arrive-by", s.handle(s.heavy, s.arriveBy))
	mux.HandleFunc("POST /v1/reach", s.handle(s.heavy, s.reach))
	mux.HandleFunc("POST /v1/scenario", s.handle(nil, s.scenario))
	mux.HandleFunc("GET /v1/cascade", s.handle(nil, s.cascade))
	mux.HandleFunc("GET /metrics", s.metrics)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if o := r.Header.Get("Origin"); s.Origins[o] {
			w.Header().Set("Access-Control-Allow-Origin", o)
			w.Header().Add("Vary", "Origin")
			w.Header().Set("Access-Control-Allow-Headers", "Content-Type")
		}
		if r.Method == http.MethodOptions {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		mux.ServeHTTP(w, r)
	})
}

func (s *Server) stream(w http.ResponseWriter, r *http.Request) {
	f, ok := w.(http.Flusher)
	if !ok {
		http.Error(w, "streaming not supported", http.StatusInternalServerError)
		return
	}
	c := make(chan []byte, 2)
	s.subMu.Lock()
	if len(s.subs) >= 5000 {
		s.subMu.Unlock()
		http.Error(w, "too many streams", http.StatusServiceUnavailable)
		return
	}
	s.subs[c] = true
	s.subMu.Unlock()
	defer func() {
		s.subMu.Lock()
		delete(s.subs, c)
		s.subMu.Unlock()
	}()
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-cache")
	m := s.live.Load()
	b, _ := json.Marshal(s.vehicles(m))
	limit := http.NewResponseController(w)
	limit.SetWriteDeadline(time.Now().Add(20 * time.Second))
	fmt.Fprintf(w, "retry: 3000\nid: %d\ndata: %s\n\n", m.version, b)
	f.Flush()
	beat := time.NewTicker(20 * time.Second)
	defer beat.Stop()
	for {
		select {
		case <-r.Context().Done():
			return
		case b := <-c:
			limit.SetWriteDeadline(time.Now().Add(20 * time.Second))
			if _, err := w.Write(b); err != nil {
				return
			}
		case <-beat.C:
			limit.SetWriteDeadline(time.Now().Add(20 * time.Second))
			fmt.Fprint(w, ": still here\n\n")
		}
		f.Flush()
	}
}

func (s *Server) metrics(w http.ResponseWriter, _ *http.Request) {
	m := s.live.Load()
	hit, miss := s.cache.counts()
	s.subMu.Lock()
	subs := len(s.subs)
	s.subMu.Unlock()
	var ms runtime.MemStats
	runtime.ReadMemStats(&ms)
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	for _, x := range []struct {
		name, kind string
		v          float64
	}{
		{"ripple_requests_total", "counter", float64(s.stat.requests.Load())},
		{"ripple_errors_total", "counter", float64(s.stat.errors.Load())},
		{"ripple_busy_total", "counter", float64(s.stat.busy.Load())},
		{"ripple_events_ingested_total", "counter", float64(s.stat.events.Load())},
		{"ripple_refreshes_total", "counter", float64(s.stat.refreshes.Load())},
		{"ripple_refresh_seconds", "gauge", float64(s.stat.refreshNs.Load()) / 1e9},
		{"ripple_feed_age_seconds", "gauge", float64(m.feedAge)},
		{"ripple_buses", "gauge", float64(len(m.buses))},
		{"ripple_streams", "gauge", float64(subs)},
		{"ripple_cache_hits_total", "counter", float64(hit)},
		{"ripple_cache_misses_total", "counter", float64(miss)},
		{"ripple_heap_bytes", "gauge", float64(ms.HeapAlloc)},
	} {
		fmt.Fprintf(w, "# TYPE %s %s\n%s %g\n", x.name, x.kind, x.name, x.v)
	}
}

func (s *Server) file(name string) func(*http.Request) (any, error) {
	return func(*http.Request) (any, error) {
		b, err := os.ReadFile(filepath.Join(s.Results, name))
		if err != nil {
			return nil, apiError{http.StatusNotFound, "Not measured yet."}
		}
		return json.RawMessage(b), nil
	}
}

// lru keeps finished scenario reports: the simulation is deterministic, so they never expire.
type lru struct {
	mu        sync.Mutex
	size      int
	m         map[string]any
	order     []string
	hit, miss int64
}

func newLRU(n int) *lru { return &lru{size: n, m: map[string]any{}} }

func (l *lru) get(k string) (any, bool) {
	l.mu.Lock()
	defer l.mu.Unlock()
	v, ok := l.m[k]
	if !ok {
		l.miss++
		return nil, false
	}
	l.hit++
	for i, x := range l.order {
		if x == k {
			l.order = append(append(l.order[:i:i], l.order[i+1:]...), k)
			break
		}
	}
	return v, true
}

func (l *lru) put(k string, v any) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if _, ok := l.m[k]; !ok {
		l.order = append(l.order, k)
	}
	l.m[k] = v
	if len(l.order) > l.size {
		delete(l.m, l.order[0])
		l.order = l.order[1:]
	}
}

func (l *lru) clear() {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.m, l.order = map[string]any{}, nil
}

func (l *lru) counts() (int64, int64) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.hit, l.miss
}

// Broadcast sends the current picture to every open stream.
func (s *Server) Broadcast() { s.publish(s.live.Load()) }

// CacheCounts are hits and misses of the report cache.
func (s *Server) CacheCounts() (int64, int64) { return s.cache.counts() }

// LateTrips are ids of buses at least that late now.
func (s *Server) LateTrips(secs int32) (out []string) {
	m := s.live.Load()
	for id, o := range m.view.Obs {
		if o.Delay >= secs {
			out = append(out, m.day.net.Trips[id].ID)
		}
	}
	slices.Sort(out)
	return
}
