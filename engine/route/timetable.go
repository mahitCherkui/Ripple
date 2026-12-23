// Package route answers earliest-arrival and Pareto (arrival, transfers) queries on a timetable
// whose times can change while queries run.
package route

import (
	"math"
	"sort"

	"ripple/engine/netw"
)

const Inf = math.MaxInt32 / 2

// lane holds trips of one pattern in which nobody overtakes: a trip is never earlier than the
// one before it at any stop. Late buses do overtake, so a pattern is split into several lanes.
type lane struct {
	trips    []int32
	arr, dep []int32 // trips x stops
}

type pattern struct {
	stops []int32
	lanes []lane
}

// Times are one trip's current arrival and departure at each stop. Inf means it never gets there.
type Times struct{ Arr, Dep []int32 }

// Timetable is immutable: With returns a new one that shares every pattern that did not change,
// so readers keep a consistent snapshot without locks.
type Timetable struct {
	Net    *netw.Network
	times  []Times
	pats   []*pattern
	closed []bool // stops that cannot be used
}

func New(n *netw.Network) *Timetable {
	tt := &Timetable{Net: n, times: make([]Times, len(n.Trips)), pats: make([]*pattern, len(n.Patterns))}
	for i := range n.Trips {
		tt.times[i] = Times{n.Trips[i].Arr, n.Trips[i].Dep}
	}
	for p := range tt.pats {
		tt.pats[p] = tt.build(int32(p))
	}
	return tt
}

func (tt *Timetable) Times(trip int32) Times { return tt.times[trip] }

// With applies new times for some trips. An empty Times removes the trip.
func (tt *Timetable) With(changes map[int32]Times) *Timetable {
	out := &Timetable{Net: tt.Net, times: append([]Times(nil), tt.times...),
		pats: append([]*pattern(nil), tt.pats...), closed: tt.closed}
	dirty := map[int32]bool{}
	for t, x := range changes {
		out.times[t] = x
		dirty[tt.Net.Trips[t].Pattern] = true
	}
	for p := range dirty {
		out.pats[p] = out.build(p)
	}
	return out
}

func (tt *Timetable) Closing(stops []int32) *Timetable {
	out := *tt
	out.closed = make([]bool, len(tt.Net.Stops))
	copy(out.closed, tt.closed)
	for _, s := range stops {
		out.closed[s] = true
	}
	return &out
}

func (tt *Timetable) open(s int32) bool { return tt.closed == nil || !tt.closed[s] }

func (tt *Timetable) build(p int32) *pattern {
	src := &tt.Net.Patterns[p]
	n := len(src.Stops)
	var ids []int32
	for _, t := range src.Trips {
		if len(tt.times[t].Dep) == n {
			ids = append(ids, t)
		}
	}
	sort.SliceStable(ids, func(a, b int) bool { return tt.times[ids[a]].Dep[0] < tt.times[ids[b]].Dep[0] })
	out := &pattern{stops: src.Stops}
	for _, t := range ids {
		x := tt.times[t]
		at := -1
		for l := range out.lanes {
			ln := &out.lanes[l]
			k := (len(ln.trips) - 1) * n
			ok := true
			for i := 0; i < n && ok; i++ {
				ok = ln.arr[k+i] <= x.Arr[i] && ln.dep[k+i] <= x.Dep[i]
			}
			if ok {
				at = l
				break
			}
		}
		if at < 0 {
			at = len(out.lanes)
			out.lanes = append(out.lanes, lane{})
		}
		ln := &out.lanes[at]
		ln.trips = append(ln.trips, t)
		ln.arr, ln.dep = append(ln.arr, x.Arr...), append(ln.dep, x.Dep...)
	}
	return out
}

// Query starts at Depart and may walk to any Access stop; Egress stops lead to the destination.
// No Egress means one-to-all. Slack is added to every change between buses.
type Query struct {
	Depart         int32
	Access, Egress []netw.Edge
	MaxTrips       int
	Slack          int32
	AvoidRoute     map[int32]bool
}

type Leg struct {
	Trip          int32
	Board, Alight int32 // positions in the trip's stop list
}

type Journey struct {
	Legs   []Leg
	Access int32 // walk to the first stop, seconds
	Egress int32
	Depart int32
	Arrive int32
	Walks  []int32 // before leg i+1, including the change time
}
