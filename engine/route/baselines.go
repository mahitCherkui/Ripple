package route

import (
	"sort"
	"sync"

	"ripple/engine/netw"
)

// The two baselines answer earliest arrival only. They share no code with Raptor beyond the
// timetable, so agreement between the three is evidence each is right.

type conn struct {
	dep, arr, from, to, trip, idx int32
}

// CSA is the Connection Scan Algorithm: every hop between two stops, sorted by departure.
type CSA struct {
	tt    *Timetable
	conns []conn
}

func NewCSA(tt *Timetable) *CSA {
	c := &CSA{tt: tt}
	for t := range tt.times {
		x := tt.times[t]
		stops := tt.Net.Patterns[tt.Net.Trips[t].Pattern].Stops
		last := -1
		for i := range x.Dep {
			if x.Arr[i] >= Inf {
				continue // skipped: the bus drives past
			}
			if last >= 0 {
				c.conns = append(c.conns, conn{x.Dep[last], x.Arr[i], stops[last], stops[i], int32(t), int32(last)})
			}
			last = i
		}
	}
	sort.Slice(c.conns, func(a, b int) bool {
		x, y := &c.conns[a], &c.conns[b]
		if x.dep != y.dep {
			return x.dep < y.dep
		}
		if x.trip != y.trip {
			return x.trip < y.trip
		}
		return x.idx < y.idx
	})
	return c
}

func (c *CSA) Arrival(q Query) int32 {
	n := c.tt.Net
	ready, best := make([]int32, len(n.Stops)), make([]int32, len(n.Stops))
	fill(ready, Inf)
	fill(best, Inf)
	on := make([]bool, len(n.Trips))
	egress := make(map[int32]int32, len(q.Egress))
	for _, e := range q.Egress {
		egress[e.Stop] = e.Secs
	}
	for _, a := range q.Access {
		if c.tt.open(a.Stop) {
			ready[a.Stop] = min(ready[a.Stop], q.Depart+a.Secs)
		}
	}
	dest := int32(Inf)
	i := sort.Search(len(c.conns), func(i int) bool { return c.conns[i].dep >= q.Depart })
	for ; i < len(c.conns); i++ {
		x := &c.conns[i]
		if x.dep >= dest {
			break
		}
		if !on[x.trip] {
			if ready[x.from] > x.dep || !c.tt.open(x.from) {
				continue
			}
			on[x.trip] = true
		}
		if x.arr >= best[x.to] || !c.tt.open(x.to) {
			continue
		}
		best[x.to] = x.arr
		if e, ok := egress[x.to]; ok {
			dest = min(dest, x.arr+e)
		}
		ready[x.to] = min(ready[x.to], x.arr+netw.ChangeS+q.Slack)
		for _, e := range n.Walk[x.to] {
			ready[e.Stop] = min(ready[e.Stop], x.arr+e.Secs+q.Slack)
		}
	}
	return dest
}

// Expanded is textbook Dijkstra on the time-expanded graph: one node per departure event.
type Expanded struct {
	tt     *Timetable
	node   []conn    // node = departure of trip at stop
	atStop [][]int32 // nodes at each stop by time
	next   []int32   // departure of the same trip at its next stop, or -1
	pool   sync.Pool
	Edges  int // ride and wait edges stored; walking edges are looked up
}

func NewExpanded(tt *Timetable) *Expanded {
	e := &Expanded{tt: tt, atStop: make([][]int32, len(tt.Net.Stops))}
	for t := range tt.times {
		x := tt.times[t]
		stops := tt.Net.Patterns[tt.Net.Trips[t].Pattern].Stops
		last, first := -1, true
		for i := range x.Dep {
			if x.Arr[i] >= Inf {
				continue
			}
			if last >= 0 {
				id := int32(len(e.node))
				if !first {
					e.next[id-1] = id
				}
				first = false
				e.node = append(e.node, conn{x.Dep[last], x.Arr[i], stops[last], stops[i], int32(t), int32(last)})
				e.next = append(e.next, -1)
				e.atStop[stops[last]] = append(e.atStop[stops[last]], id)
			}
			last = i
		}
	}
	for s := range e.atStop {
		sort.Slice(e.atStop[s], func(a, b int) bool { return e.node[e.atStop[s][a]].dep < e.node[e.atStop[s][b]].dep })
		e.Edges += max(0, len(e.atStop[s])-1)
	}
	e.Edges += len(e.node)
	return e
}

func (e *Expanded) Nodes() int { return len(e.node) }

type item struct{ t, node, pos int32 } // pos: index at the stop, or -1 when riding through
type pq []item

// a typed binary heap: container/heap boxes every item, which would flatter Raptor
func (p *pq) push(x item) {
	h := append(*p, x)
	i := len(h) - 1
	for i > 0 {
		up := (i - 1) / 2
		if h[up].t <= x.t {
			break
		}
		h[i] = h[up]
		i = up
	}
	h[i] = x
	*p = h
}

func (p *pq) pop() item {
	h := *p
	top, x := h[0], h[len(h)-1]
	h = h[:len(h)-1]
	for i := 0; len(h) > 0; {
		c := 2*i + 1
		if c >= len(h) {
			h[i] = x
			break
		}
		if c+1 < len(h) && h[c+1].t < h[c].t {
			c++
		}
		if x.t <= h[c].t {
			h[i] = x
			break
		}
		h[i] = h[c]
		i = c
	}
	*p = h
	return top
}

type expScratch struct {
	done, waited []uint32 // the query that last touched each node
	h            pq
	round        uint32
}

func (e *Expanded) Arrival(q Query) int32 {
	sc, _ := e.pool.Get().(*expScratch)
	if sc == nil {
		sc = &expScratch{done: make([]uint32, len(e.node)), waited: make([]uint32, len(e.node))}
	}
	defer e.pool.Put(sc)
	sc.round++
	done, waited, now := sc.done, sc.waited, sc.round
	h := sc.h[:0]
	defer func() { sc.h = h }()
	egress := make(map[int32]int32, len(q.Egress))
	for _, x := range q.Egress {
		egress[x.Stop] = x.Secs
	}
	reach := func(stop, t int32) {
		if !e.tt.open(stop) {
			return
		}
		at := e.atStop[stop]
		i := sort.Search(len(at), func(i int) bool { return e.node[at[i]].dep >= t })
		if i < len(at) && waited[at[i]] != now {
			h.push(item{e.node[at[i]].dep, at[i], int32(i)})
		}
	}
	for _, a := range q.Access {
		reach(a.Stop, q.Depart+a.Secs)
	}
	dest := int32(Inf)
	for len(h) > 0 {
		x := h.pop()
		if x.t >= dest {
			break
		}
		c := &e.node[x.node]
		if x.pos >= 0 {
			if waited[x.node] == now {
				continue
			}
			waited[x.node] = now
			if at := e.atStop[c.from]; int(x.pos)+1 < len(at) {
				nx := at[x.pos+1]
				h.push(item{e.node[nx].dep, nx, x.pos + 1})
			}
		}
		if done[x.node] == now {
			continue
		}
		done[x.node] = now
		if nx := e.next[x.node]; nx >= 0 {
			h.push(item{e.node[nx].dep, nx, -1})
		}
		if !e.tt.open(c.to) {
			continue
		}
		if g, ok := egress[c.to]; ok {
			dest = min(dest, c.arr+g)
		}
		reach(c.to, c.arr+netw.ChangeS+q.Slack)
		for _, w := range e.tt.Net.Walk[c.to] {
			reach(w.Stop, c.arr+w.Secs+q.Slack)
		}
	}
	return dest
}
