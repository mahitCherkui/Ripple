package sim

import (
	"sort"
	"sync"

	"ripple/engine/netw"
)

// Connection is a planned change between two routes: the first bus to leave B after a rider from
// A gets there. It counts chances to change, not people: ridership is not public.
type Connection struct {
	A, IA, B, IB, Walk int32
}

const (
	connWalkM = 250.0
	connWaitS = 1200
)

// Connections lists every planned change with a short walk and a wait under 20 minutes, one per
// arriving trip and connecting pattern, at the place with the shortest walk.
func Connections(n *netw.Network) []Connection {
	type spot struct{ ia, ib, walk int32 }
	var out []Connection
	for a := range n.Patterns {
		pa := &n.Patterns[a]
		best := map[int32]spot{}
		for ia, s := range pa.Stops {
			if ia == 0 {
				continue
			}
			es := append([]netw.Edge{{Stop: s, Secs: netw.ChangeS}}, n.Walk[s]...)
			for _, e := range es {
				if e.Secs-netw.ChangeS > netw.WalkSecs(connWalkM) {
					continue
				}
				for _, at := range n.AtStop[e.Stop] {
					pb := &n.Patterns[at.Pattern]
					if pb.Route == pa.Route || int(at.Idx) >= len(pb.Stops)-1 {
						continue
					}
					if b, ok := best[at.Pattern]; !ok || e.Secs < b.walk {
						best[at.Pattern] = spot{int32(ia), at.Idx, e.Secs}
					}
				}
			}
		}
		ids := make([]int32, 0, len(best))
		for b := range best {
			ids = append(ids, b)
		}
		sort.Slice(ids, func(i, j int) bool { return ids[i] < ids[j] })
		for _, b := range ids {
			sp, pb := best[b], &n.Patterns[b]
			for _, ta := range pa.Trips {
				ready := n.Trips[ta].Arr[sp.ia] + sp.walk
				j := sort.Search(len(pb.Trips), func(i int) bool { return n.Trips[pb.Trips[i]].Dep[sp.ib] >= ready })
				if j < len(pb.Trips) && n.Trips[pb.Trips[j]].Dep[sp.ib]-ready <= connWaitS {
					out = append(out, Connection{ta, sp.ia, pb.Trips[j], sp.ib, sp.walk})
				}
			}
		}
	}
	return out
}

func (c *Connection) broken(r *Run) bool {
	a := r.Arr[c.A][c.IA]
	if a >= Never {
		return true
	}
	d := r.Dep[c.B][c.IB]
	return d >= Never || d < a+c.Walk
}

// Hit is one trip the disruption reached.
type Hit struct {
	Trip      int32
	Prob      float64 // share of simulated futures in which it changed by over a minute, skipped a stop or was lost
	AddedS    float64 // mean added delay at the end of the trip
	Cancelled float64
	Cause     Cause
	First     int32 // when it first ran late, in the typical future
}

type Pair struct {
	A, B  int32 // routes
	Extra float64
}

type RouteChange struct {
	Route          int32
	Before, After  float64 // share of stops served within 5 minutes of plan
	WaitBefore     float64
	WaitAfter      float64 // mean wait of a rider who turns up at random, seconds
	cancelled, all float64
}

type Report struct {
	Runs             int
	Hits             []Hit
	BrokenBefore     float64
	BrokenAfter      float64
	BrokenLow        float64
	BrokenHigh       float64
	AddedMin         float64 // bus-minutes of extra delay, end of trip
	Lost             float64 // trips cancelled or cut short
	RecoveryMin      float64 // from the first event until added delay stays under 10% of its peak
	RecoveryHigh     float64
	Curve            []Point
	Pairs            []Pair
	Routes           []RouteChange
	WaitBefore       float64
	WaitAfter        float64
	TripsRecomputed  float64
	TripsTotal       int
	Example          *Run // the run shown on the map
	ExampleBase      *Run
	ConnectionsTotal int
}

type Point struct {
	T        int32   `json:"t"`
	AddedMin float64 `json:"added_min"` // network-wide extra delay of buses then on the road
	Buses    float64 `json:"buses"`
}

const (
	curveStep = 300
	curveFrom = -4 * 3600
	curveLen  = 34 * 12
)

type partial struct {
	broken0, broken1 float64
	added, lost      float64
	curve, buses     []float64
	hits             map[int32]*Hit
	pairs            map[[2]int32]float64
	recovery         float64
	touched          float64
	wait             map[int32][4]float64 // per route: sum h², sum h before and after
	ontime           map[int32][4]float64 // per route: ok, n before and after
}

// Study runs a scenario many times against the same days without it.
func (t *Twin) Study(events []Event, runs int) (*Report, error) {
	if err := check(t.Net, events); err != nil {
		return nil, err
	}
	runs = max(1, min(runs, 64))
	w := t.world(events)
	from := events[0].From
	for _, e := range events {
		if e.Kind != Hold && e.Kind != Standby {
			from = min(from, e.From)
		}
	}
	ps := make([]*partial, runs)
	ex := make([]*Run, runs)
	var wg sync.WaitGroup
	sem := make(chan struct{}, workers())
	for k := range runs {
		wg.Add(1)
		go func() {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()
			b := t.Base(k)
			ex[k] = w.spread(b, k)
			ps[k] = t.compare(b, ex[k], w, from)
		}()
	}
	wg.Wait()

	r := &Report{Runs: runs, TripsTotal: len(t.Net.Trips), ConnectionsTotal: len(t.Conns)}
	f := float64(runs)
	hits, pairs := map[int32]*Hit{}, map[[2]int32]float64{}
	wait, ontime := map[int32][4]float64{}, map[int32][4]float64{}
	curve, buses := make([]float64, curveLen), make([]float64, curveLen)
	var broken, rec, extra []float64
	for _, p := range ps {
		r.BrokenBefore += p.broken0 / f
		r.BrokenAfter += p.broken1 / f
		broken = append(broken, p.broken1-p.broken0)
		extra = append(extra, p.added)
		r.AddedMin += p.added / f
		r.Lost += p.lost / f
		r.TripsRecomputed += p.touched / f
		rec = append(rec, p.recovery)
		for i := range curve {
			curve[i] += p.curve[i] / f
			buses[i] += p.buses[i] / f
		}
		for id, h := range p.hits {
			x := hits[id]
			if x == nil {
				x = &Hit{Trip: id, Cause: h.Cause, First: h.First}
				hits[id] = x
			}
			x.Prob += h.Prob / f
			x.AddedS += h.AddedS / f
			x.Cancelled += h.Cancelled / f
			x.First = min(x.First, h.First)
			if h.Cause.Depth < x.Cause.Depth {
				x.Cause = h.Cause
			}
		}
		for k, v := range p.pairs {
			pairs[k] += v / f
		}
		for k, v := range p.wait {
			x := wait[k]
			for i := range x {
				x[i] += v[i]
			}
			wait[k] = x
		}
		for k, v := range p.ontime {
			x := ontime[k]
			for i := range x {
				x[i] += v[i]
			}
			ontime[k] = x
		}
	}
	mid := order(extra)[runs/2] // show the run with typical damage, not the worst one
	r.Example, r.ExampleBase = ex[mid], t.Base(mid)
	sort.Float64s(broken)
	sort.Float64s(rec)
	r.BrokenLow, r.BrokenHigh = broken[runs/10], broken[runs*9/10]
	r.RecoveryMin, r.RecoveryHigh = rec[runs/2], rec[runs*9/10]
	for i := range curve {
		if curve[i] > 0.05 || buses[i] > 0.05 {
			r.Curve = append(r.Curve, Point{curveFrom + int32(i)*curveStep, curve[i], buses[i]})
		}
	}
	for _, h := range hits {
		r.Hits = append(r.Hits, *h)
	}
	sort.Slice(r.Hits, func(a, b int) bool {
		x, y := &r.Hits[a], &r.Hits[b]
		if x.Prob != y.Prob {
			return x.Prob > y.Prob
		}
		return x.Trip < y.Trip
	})
	for k, v := range pairs {
		if v > 0.05 {
			r.Pairs = append(r.Pairs, Pair{k[0], k[1], v})
		}
	}
	sort.Slice(r.Pairs, func(a, b int) bool {
		x, y := r.Pairs[a], r.Pairs[b]
		return x.Extra > y.Extra || (x.Extra == y.Extra && (x.A < y.A || (x.A == y.A && x.B < y.B)))
	})
	var w0, w1, w2, w3 float64
	for id, x := range ontime {
		c := RouteChange{Route: id, Before: x[0] / max(1, x[1]), After: x[2] / max(1, x[3])}
		if h := wait[id]; h[1] > 0 && h[3] > 0 {
			c.WaitBefore, c.WaitAfter = h[0]/(2*h[1]), h[2]/(2*h[3])
			w0, w1, w2, w3 = w0+h[0], w1+h[1], w2+h[2], w3+h[3]
		}
		r.Routes = append(r.Routes, c)
	}
	if w1 > 0 && w3 > 0 {
		r.WaitBefore, r.WaitAfter = w0/(2*w1), w2/(2*w3)
	}
	sort.Slice(r.Routes, func(a, b int) bool {
		x, y := r.Routes[a], r.Routes[b]
		if d, e := x.Before-x.After, y.Before-y.After; d != e {
			return d > e
		}
		return x.Route < y.Route
	})
	return r, nil
}

func order(xs []float64) []int {
	o := make([]int, len(xs))
	for i := range o {
		o[i] = i
	}
	sort.SliceStable(o, func(a, b int) bool { return xs[o[a]] < xs[o[b]] })
	return o
}

func (t *Twin) compare(b, r *Run, w *world, from int32) *partial {
	p := &partial{curve: make([]float64, curveLen), buses: make([]float64, curveLen), hits: map[int32]*Hit{},
		pairs: map[[2]int32]float64{}, wait: map[int32][4]float64{}, ontime: map[int32][4]float64{}, touched: float64(len(r.touched))}
	n := t.Net
	changed := make([]bool, len(n.Trips))
	pats := map[int32]bool{}
	lostUntil := from // service is not back while trips are still missing
	for _, id := range r.touched {
		x := w.trips[id]
		pats[x.Pattern] = true
		if int(id) >= len(n.Trips) {
			continue
		}
		changed[id] = true
		h := &Hit{Trip: id, Cause: r.via[id], First: Never}
		last := len(x.Arr) - 1
		worst, skipped := int32(0), false
		for k := range x.Arr {
			was, is := b.Arr[id][k], r.Arr[id][k]
			if was >= Never {
				continue
			}
			ot := p.ontime[x.Route]
			ot[1]++
			ot[3]++
			if d := was - x.Arr[k]; d <= 300 && d >= -60 {
				ot[0]++
			}
			if is < Never {
				if d := is - x.Arr[k]; d <= 300 && d >= -60 {
					ot[2]++
				}
				d := is - was
				worst = max(worst, d)
				if d > 60 && h.First == Never {
					h.First = is
				}
			} else {
				skipped = true
				h.First = min(h.First, was)
			}
			p.ontime[x.Route] = ot
		}
		if r.End[id] >= Never && b.End[id] < Never {
			lostUntil = max(lostUntil, x.End())
			h.Cancelled, h.Prob = 1, 1
			p.lost++
		} else if b.End[id] < Never {
			d := r.End[id] - b.End[id]
			h.AddedS = float64(d)
			p.added += float64(d) / 60
			if worst > 60 || skipped {
				h.Prob = 1
			}
		}
		if h.Prob > 0 {
			p.hits[id] = h
		}
		// extra delay on the road in each five minutes
		for k := 0; k <= last; k++ {
			is, was := r.Arr[id][k], b.Arr[id][k]
			if is >= Never || was >= Never {
				continue
			}
			end := is + curveStep
			if k < last && r.Arr[id][k+1] < Never {
				end = r.Arr[id][k+1]
			}
			i, j := int(is-curveFrom)/curveStep, int(end-curveFrom)/curveStep
			for ; i < j && i < curveLen; i++ {
				if i >= 0 && is > was {
					p.curve[i] += float64(is-was) / 60
					p.buses[i]++
				}
			}
		}
	}
	peak, end := 0.0, 0
	for _, v := range p.curve {
		peak = max(peak, v)
	}
	for i, v := range p.curve {
		if v > 0.1*peak {
			end = i + 1
		}
	}
	if peak > 0 {
		p.recovery = max(0, float64(curveFrom+int32(end)*curveStep-from)/60)
	}
	p.recovery = max(p.recovery, float64(lostUntil-from)/60)
	for i := range t.Conns {
		c := &t.Conns[i]
		was := c.broken(b)
		is := was
		if changed[c.A] || changed[c.B] {
			is = c.broken(r)
		}
		if was {
			p.broken0++
		}
		if is {
			p.broken1++
		}
		if was != is {
			d := 1.0
			if was {
				d = -1
			}
			p.pairs[[2]int32{n.Trips[c.A].Route, n.Trips[c.B].Route}] += d
		}
	}
	extra := map[int32][]int32{}
	for id := len(n.Trips); id < len(w.trips); id++ {
		extra[w.trips[id].Pattern] = append(extra[w.trips[id].Pattern], int32(id))
	}
	for pt := range pats {
		q := &n.Patterns[pt]
		if len(q.Trips) < 6 {
			continue // waiting at random only makes sense for frequent service
		}
		x := p.wait[q.Route]
		for k := 0; k < len(q.Stops)-1; k += 4 {
			h2, h := waits(b, q.Trips, nil, k, from)
			x[0], x[1] = x[0]+h2, x[1]+h
			h2, h = waits(r, q.Trips, extra[pt], k, from)
			x[2], x[3] = x[2]+h2, x[3]+h
		}
		p.wait[q.Route] = x
	}
	return p
}

// waits returns the sums of squared gaps and gaps between departures from the event onward.
// Mean wait at random is their ratio halved.
func waits(r *Run, trips, more []int32, k int, from int32) (h2, h float64) {
	var ts []int32
	for _, l := range [][]int32{trips, more} {
		for _, id := range l {
			if d := r.Dep[id][k]; d < Never && d >= from-3600 {
				ts = append(ts, d)
			}
		}
	}
	sort.Slice(ts, func(a, b int) bool { return ts[a] < ts[b] })
	for i := 1; i < len(ts); i++ {
		g := float64(ts[i] - ts[i-1])
		if g <= 3600 { // overnight breaks are not waits
			h2, h = h2+g*g, h+g
		}
	}
	return
}
