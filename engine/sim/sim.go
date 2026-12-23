// Package sim is Ripple's digital twin: a repeatable simulation of one service day in which a
// late bus delays the trips that depend on it.
//
// A trip depends on the previous trip of the same bus (it cannot leave before the bus is there)
// and, when gap effects or holding are on, on the bus ahead of it. Both always start earlier, so
// trips form a DAG in start order and need no event queue. After a disruption only the trips it
// reaches are recomputed; the answer is identical to simulating the whole day again.
package sim

import (
	"fmt"
	"math"
	"runtime"
	"sort"
	"sync"

	"ripple/engine/delay"
	"ripple/engine/netw"
	"ripple/engine/route"
)

const (
	Never   = route.Inf
	MinTurn = 120 // seconds a driver needs between two trips
	// Rider demand is not in any public Austin feed. When a scenario raises it, each boarding stop
	// takes this much longer per 100% extra riders. An assumption, not a measurement.
	DwellPerDemand = 8.0
)

// Kinds of event a scenario can contain.
const (
	Late       = "late_bus"        // Trip runs Value seconds late from time From
	Breakdown  = "breakdown"       // Trip stops at From; the bus is gone for the day
	CloseStop  = "stop_closure"    // stops in the circle are not served
	CloseRoad  = "road_closure"    // same, and passing buses lose Value seconds on the detour
	CancelLine = "route_cancelled" // no trip of Route starts
	LessOften  = "reduced_service" // one in Value trips of Route is dropped
	MoreBuses  = "extra_buses"     // Value extra trips of Route, each in the middle of a gap
	Traffic    = "traffic"         // running times x Value, in the circle or everywhere
	Demand     = "demand"          // riders x Value, in the circle or everywhere
	Hold       = "hold"            // buses wait at timepoints until Value x the planned gap has passed
	Standby    = "standby_bus"     // a spare bus takes over cancelled work after Value seconds
)

type Event struct {
	Kind     string  `json:"kind"`
	Trip     int32   `json:"-"`
	Route    int32   `json:"-"` // -1 for all
	Lat, Lon float64 `json:"-"`
	Radius   float64 `json:"radius_m,omitempty"` // 0 for everywhere
	From     int32   `json:"from_s"`
	To       int32   `json:"to_s"`
	Value    float64 `json:"value"`
}

const maxHoldS = 180

// Run is one simulated day. Rows shared with the undisturbed day are the same slices.
type Run struct {
	Free     []int32   // when each trip's bus can start another; differs from End for a trip its bus sat out
	Arr, Dep [][]int32 // Never where the bus did not serve the stop
	End      []int32   // when the bus finished the trip, or Never if it was cancelled or cut short
	touched  []int32   // trips recomputed
	via      map[int32]Cause
}

// Cause says why a trip changed.
type Cause struct {
	From  int32  // the trip that passed the delay on, or -1 when the scenario hit it directly
	Kind  string // direct, same_bus or bus_ahead
	Depth int
}

// Twin simulates one day. It is safe for concurrent use.
type Twin struct {
	Net       *netw.Network
	Model     *delay.Model
	Seed      uint64
	Obs       map[int32]delay.Obs // where buses are now, for a twin that starts from live state
	Cancelled map[int32]bool      // trips that are not running today
	Conns     []Connection
	mu        sync.Mutex
	base      map[int]*Run
}

func New(n *netw.Network, m *delay.Model, seed uint64) *Twin {
	return &Twin{Net: n, Model: m, Seed: seed, base: map[int]*Run{}, Conns: Connections(n)}
}

// Live returns a twin that starts from observed delays instead of the timetable.
func (t *Twin) Live(obs map[int32]delay.Obs, cancelled map[int32]bool) *Twin {
	return &Twin{Cancelled: cancelled, Net: t.Net, Model: t.Model, Seed: t.Seed, Obs: obs, base: map[int]*Run{}, Conns: t.Conns}
}

// world is the day as one scenario sees it: possibly more trips, some cancelled.
type world struct {
	t                            *Twin
	trips                        []*netw.Trip
	order                        []int32
	prev, next, leader, follower []int32
	events                       []Event
	hit                          map[int32]bool // trips an event touches directly
	cancelled                    map[int32]bool
	inside                       []map[int32]bool // per event: stops in its circle
	standby                      float64
	standbyFrom                  int32
	gaps                         bool // does the bus ahead matter?
}

func (t *Twin) world(events []Event) *world {
	n := t.Net
	w := &world{t: t, events: events, hit: map[int32]bool{}, cancelled: map[int32]bool{}, standby: -1,
		gaps: t.Model.Dyn.Gap != 0}
	w.trips = make([]*netw.Trip, len(n.Trips))
	w.order = make([]int32, len(n.Trips))
	for _, p := range []*[]int32{&w.prev, &w.next, &w.leader, &w.follower} {
		*p = make([]int32, len(n.Trips))
	}
	for i := range n.Trips {
		x := &n.Trips[i]
		w.trips[i], w.order[i] = x, int32(i)
		w.prev[i], w.next[i], w.leader[i], w.follower[i] = x.Prev, x.Next, x.Leader, x.Follower
	}
	for id := range t.Cancelled {
		w.cancelled[id] = true
	}
	for _, e := range events {
		in := map[int32]bool{}
		if e.Radius > 0 {
			for s, x := range n.Stops {
				if netw.Dist(e.Lat, e.Lon, x.Lat, x.Lon) <= e.Radius {
					in[int32(s)] = true
				}
			}
		}
		w.inside = append(w.inside, in)
		switch e.Kind {
		case Late, Breakdown:
			w.hit[e.Trip] = true
		case CancelLine, LessOften:
			k := 0
			for i := range n.Trips {
				x := &n.Trips[i]
				if x.Route != e.Route || x.Start() < e.From || x.Start() > e.To {
					continue
				}
				if k++; e.Kind == CancelLine || k%max(2, int(e.Value)) == 0 {
					w.cancelled[int32(i)], w.hit[int32(i)] = true, true
				}
			}
		case MoreBuses:
			w.insert(e)
		case Standby:
			w.standby, w.standbyFrom = e.Value, e.From
		case Hold:
			w.gaps = true
			for i := range n.Trips {
				if e.Route < 0 || n.Trips[i].Route == e.Route {
					w.hit[int32(i)] = true
				}
			}
		default:
			for i := range n.Trips {
				x := &n.Trips[i]
				if x.End()+3600 < e.From || x.Start() > e.To {
					continue
				}
				if e.Radius == 0 {
					w.hit[int32(i)] = true
					continue
				}
				for _, s := range n.Patterns[x.Pattern].Stops {
					if in[s] {
						w.hit[int32(i)] = true
						break
					}
				}
			}
		}
	}
	return w
}

// insert adds trips halfway through the widest planned gaps of a route.
func (w *world) insert(e Event) {
	n := w.t.Net
	type gap struct{ a, b, size int32 }
	var gs []gap
	for i := range n.Trips {
		x := &n.Trips[i]
		if x.Route == e.Route && x.Leader >= 0 && x.Start() >= e.From && x.Start() <= e.To {
			gs = append(gs, gap{x.Leader, int32(i), x.Start() - n.Trips[x.Leader].Start()})
		}
	}
	sort.Slice(gs, func(a, b int) bool {
		return gs[a].size > gs[b].size || (gs[a].size == gs[b].size && gs[a].a < gs[b].a)
	})
	for _, g := range gs[:min(len(gs), int(e.Value))] {
		x := n.Trips[g.a]
		x.ID += "+extra"
		x.Arr, x.Dep = append([]int32(nil), x.Arr...), append([]int32(nil), x.Dep...)
		for k := range x.Arr {
			x.Arr[k], x.Dep[k] = x.Arr[k]+g.size/2, x.Dep[k]+g.size/2
		}
		id := int32(len(w.trips))
		w.trips = append(w.trips, &x)
		w.prev, w.next = append(w.prev, -1), append(w.next, -1)
		w.leader, w.follower = append(w.leader, g.a), append(w.follower, g.b)
		w.follower[g.a], w.leader[g.b] = id, id
		w.hit[id] = true
		at := sort.Search(len(w.order), func(i int) bool { return w.trips[w.order[i]].Start() > x.Start() })
		w.order = append(w.order, 0)
		copy(w.order[at+1:], w.order[at:])
		w.order[at] = id
	}
}

// drive simulates one trip given the trips it depends on.
func (w *world) drive(r *Run, id int32, run int) (arr, dep []int32, end, free int32) {
	t, x := w.t, w.trips[id]
	n := len(x.Arr)
	buf := make([]int32, 2*n)
	arr, dep = buf[:n:n], buf[n:]
	stops := t.Net.Patterns[x.Pattern].Stops
	stop := func(from int) {
		for k := from; k < n; k++ {
			arr[k], dep[k] = Never, Never
		}
	}
	end, free = Never, Never
	if w.cancelled[id] {
		stop(0)
		// the bus sits this trip out, but a late bus is still late and a broken one still broken
		if p := w.prev[id]; p < 0 {
			free = x.End()
		} else if r.Free[p] < Never {
			free = max(x.End(), r.Free[p])
		}
		return
	}
	m := t.Model
	start := x.Start()
	if p := w.prev[id]; p >= 0 {
		ready := r.Free[p]
		if ready >= Never && w.standby >= 0 {
			ready = w.lost(r, p) + int32(w.standby) - MinTurn
		}
		if ready >= Never {
			stop(0) // its bus broke down
			return
		}
		start = max(start, ready+MinTurn)
	}
	rate := m.At(m.Dyn.TripRate, delay.U(t.Seed, run, id, 2))
	tune := m.Dyn.Tune
	late := max(0, tune.StartScale*m.At(m.Start[0], delay.U(t.Seed, run, id, 3)))
	at := max(start, x.Start()+int32(late))
	k0 := 0
	if o, ok := t.Obs[id]; ok {
		for k0 < n && x.Dep[k0] <= o.Sched {
			arr[k0], dep[k0] = x.Arr[k0]+o.Delay, x.Dep[k0]+o.Delay
			k0++
		}
		if k0 == n {
			return arr, dep, arr[n-1], arr[n-1]
		}
		k0 = max(0, k0-1)
		at = x.Dep[k0] + o.Delay
	}
	arr[k0], dep[k0] = at, at
	added := false
	for k := k0; ; k++ {
		s := stops[k]
		served := true
		for i, e := range w.events {
			switch e.Kind {
			case Late:
				if e.Trip == id && !added && dep[k] >= e.From {
					dep[k] += int32(e.Value)
					added = true
				}
			case Breakdown:
				if e.Trip == id && dep[k] >= e.From {
					stop(k)
					return
				}
			case CloseStop, CloseRoad:
				if w.inside[i][s] && dep[k] >= e.From && dep[k] <= e.To {
					served = false
				}
			case Demand:
				if dep[k] >= e.From && dep[k] <= e.To && (e.Radius == 0 || w.inside[i][s]) {
					dep[k] += int32((e.Value - 1) * DwellPerDemand)
				}
			case Hold:
				if x.Timepoint[k] && k < n-1 && (e.Route < 0 || e.Route == x.Route) && dep[k] >= e.From && dep[k] <= e.To {
					if l, plan := w.ahead(r, id, k); l < Never {
						if want := l + int32(e.Value*float64(plan)); want > dep[k] {
							dep[k] = min(want, dep[k]+maxHoldS)
						}
					}
				}
			}
		}
		next := dep[k]
		if k == n-1 {
			end, free = arr[k], arr[k]
		}
		if !served {
			arr[k], dep[k] = Never, Never
		}
		if k == n-1 {
			return
		}
		sec := float64(x.Arr[k+1] - x.Dep[k])
		behind := math.Min(1200, math.Max(0, float64(next-x.Dep[k])))
		grow := sec*(tune.Drift+tune.RateScale*rate) + tune.Recover*behind*sec/60 + tune.HopScale*m.At(m.Dyn.HopNoise, delay.U(t.Seed, run, id, uint64(16+k)))
		if m.Dyn.Gap != 0 {
			if l, plan := w.ahead(r, id, k); l < Never && plan > 0 {
				grow += m.Dyn.Gap * math.Max(-1, math.Min(1.5, float64(next-l)/float64(plan)-1))
			}
		}
		for i, e := range w.events {
			if next < e.From || next > e.To {
				continue
			}
			here := e.Radius == 0 || w.inside[i][s] || w.inside[i][stops[k+1]]
			if e.Kind == Traffic && here {
				grow += sec * (e.Value - 1)
			}
			if e.Kind == CloseRoad && w.inside[i][stops[k+1]] && !w.inside[i][s] {
				grow += e.Value
			}
		}
		arr[k+1] = next + int32(math.Max(0.4*sec, sec+grow))
		dep[k+1] = arr[k+1]
		if x.Timepoint[k+1] {
			dep[k+1] = max(dep[k+1], x.Dep[k+1])
		}
	}
}

// ahead is when the nearest bus ahead that served stop k left it, and the planned gap to it.
func (w *world) ahead(r *Run, id int32, k int) (left, plan int32) {
	for l := w.leader[id]; l >= 0; l = w.leader[l] {
		if d := r.Dep[l]; d != nil && d[k] < Never {
			return d[k], w.trips[id].Dep[k] - w.trips[l].Dep[k]
		}
	}
	return Never, 0
}

// lost is when the bus that should have driven trip p was lost.
func (w *world) lost(r *Run, p int32) int32 {
	for ; p >= 0; p = w.prev[p] {
		for k := len(r.Arr[p]) - 1; k >= 0; k-- {
			if r.Dep[p][k] < Never {
				return max(r.Dep[p][k], w.standbyFrom)
			}
		}
	}
	return w.standbyFrom
}

func (w *world) full(run int) *Run {
	r := &Run{Arr: make([][]int32, len(w.trips)), Dep: make([][]int32, len(w.trips)), End: make([]int32, len(w.trips)), Free: make([]int32, len(w.trips))}
	for _, id := range w.order {
		r.Arr[id], r.Dep[id], r.End[id], r.Free[id] = w.drive(r, id, run)
	}
	return r
}

// spread recomputes only what the scenario reaches.
func (w *world) spread(base *Run, run int) *Run {
	r := &Run{Arr: make([][]int32, len(w.trips)), Dep: make([][]int32, len(w.trips)), End: make([]int32, len(w.trips)), Free: make([]int32, len(w.trips)), via: map[int32]Cause{}}
	copy(r.Arr, base.Arr)
	copy(r.Dep, base.Dep)
	copy(r.End, base.End)
	copy(r.Free, base.Free)
	dirty := make([]bool, len(w.trips))
	for t := range w.hit {
		dirty[t] = true
		r.via[t] = Cause{-1, "direct", 0}
	}
	mark := func(to, from int32, kind string) {
		if to >= 0 && !dirty[to] {
			dirty[to] = true
			r.via[to] = Cause{from, kind, r.via[from].Depth + 1}
		}
	}
	for _, id := range w.order {
		if !dirty[id] {
			continue
		}
		var a, d []int32
		end, free := int32(-1), int32(-1)
		if int(id) < len(base.Arr) {
			a, d, end, free = base.Arr[id], base.Dep[id], base.End[id], base.Free[id]
		}
		r.Arr[id], r.Dep[id], r.End[id], r.Free[id] = w.drive(r, id, run)
		if end == r.End[id] && free == r.Free[id] && same(a, r.Arr[id]) && same(d, r.Dep[id]) {
			delete(r.via, id)
			continue
		}
		r.touched = append(r.touched, id)
		mark(w.next[id], id, "same_bus")
		if w.gaps {
			for f := w.follower[id]; f >= 0; f = w.follower[f] {
				mark(f, id, "bus_ahead")
				if !w.cancelled[f] && r.Dep[f] != nil && r.Dep[f][len(r.Dep[f])-1] < Never {
					break
				}
			}
		}
	}
	return r
}

func same(a, b []int32) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

// Base is the undisturbed day with the same luck as run number run.
func (t *Twin) Base(run int) *Run {
	t.mu.Lock()
	r := t.base[run]
	t.mu.Unlock()
	if r == nil {
		r = t.world(nil).full(run)
		t.mu.Lock()
		t.base[run] = r
		t.mu.Unlock()
	}
	return r
}

// Full and Spread run one scenario once: from scratch, and by recomputing only what changed.
func (t *Twin) Full(events []Event, run int) *Run   { return t.world(events).full(run) }
func (t *Twin) Spread(events []Event, run int) *Run { return t.world(events).spread(t.Base(run), run) }

func (r *Run) Touched() []int32 { return r.touched }

// Times are a run's times in the router's form, for trips that changed.
func (r *Run) Times(trips int) map[int32]route.Times {
	out := map[int32]route.Times{}
	for _, id := range r.touched {
		if int(id) < trips {
			out[id] = Passable(r.Arr[id], r.Dep[id])
		}
	}
	return out
}

// Passable makes a run usable by the router, which needs times that never go down along a trip:
// a skipped stop keeps Never, and once a bus is gone it stays gone.
func Passable(arr, dep []int32) route.Times {
	served := false
	for _, d := range dep {
		served = served || d < Never
	}
	if !served {
		return route.Times{}
	}
	return route.Times{Arr: arr, Dep: dep}
}

func check(n *netw.Network, es []Event) error {
	if len(es) == 0 || len(es) > 8 {
		return fmt.Errorf("a scenario needs 1 to 8 events, got %d", len(es))
	}
	for _, e := range es {
		lim := map[string][2]float64{Late: {60, 7200}, Breakdown: {0, 0}, CloseStop: {0, 0}, CloseRoad: {0, 3600}, CancelLine: {0, 0},
			LessOften: {2, 10}, MoreBuses: {1, 20}, Traffic: {0.5, 4}, Demand: {0.2, 5}, Hold: {0.2, 1}, Standby: {0, 7200}}
		b, ok := lim[e.Kind]
		if !ok {
			return fmt.Errorf("unknown event %q", e.Kind)
		}
		if b[1] > 0 && !(e.Value >= b[0] && e.Value <= b[1]) {
			return fmt.Errorf("%s: value %.2f is outside %.1f to %.1f", e.Kind, e.Value, b[0], b[1])
		}
		if (e.Kind == Late || e.Kind == Breakdown) && (e.Trip < 0 || int(e.Trip) >= len(n.Trips)) {
			return fmt.Errorf("%s needs a trip", e.Kind)
		}
		if (e.Kind == CancelLine || e.Kind == LessOften || e.Kind == MoreBuses) && (e.Route < 0 || int(e.Route) >= len(n.Routes)) {
			return fmt.Errorf("%s needs a route", e.Kind)
		}
		if (e.Kind == CloseStop || e.Kind == CloseRoad) && !(e.Radius > 0 && e.Radius <= 5000) {
			return fmt.Errorf("%s needs a place and a radius up to 5 km", e.Kind)
		}
		if e.To < e.From {
			return fmt.Errorf("%s ends before it starts", e.Kind)
		}
	}
	return nil
}

func workers() int { return max(1, runtime.GOMAXPROCS(0)-3) }
