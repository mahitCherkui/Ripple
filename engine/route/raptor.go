package route

import (
	"sync"

	"ripple/engine/netw"
)

type ride struct {
	trip, board, alight int32
	from                int8 // round whose ready label let us board
}

type hop struct {
	from int32 // stop the walk started from; same stop when no walk
	secs int32
}

type scratch struct {
	best, ready      []int32 // best transit arrival and best time ready to board, any round
	readyRound       []int8
	rides            [][]ride
	hops             [][]hop
	marked, improved []bool
	markList, impr   []int32
	first            []int32 // earliest marked position per pattern
	queue            []int32
}

var pool = sync.Pool{New: func() any { return &scratch{} }}

func fill(xs []int32, v int32) {
	for i := range xs {
		xs[i] = v
	}
}

func (s *scratch) reset(stops, pats, rounds int) {
	if len(s.best) != stops || len(s.first) != pats {
		*s = scratch{best: make([]int32, stops), ready: make([]int32, stops), readyRound: make([]int8, stops),
			marked: make([]bool, stops), improved: make([]bool, stops), first: make([]int32, pats)}
	}
	for len(s.rides) <= rounds {
		s.rides, s.hops = append(s.rides, make([]ride, stops)), append(s.hops, make([]hop, stops))
	}
	fill(s.best, Inf)
	fill(s.ready, Inf)
	fill(s.first, -1)
	clear(s.marked)
	clear(s.improved)
	s.markList, s.impr, s.queue = s.markList[:0], s.impr[:0], s.queue[:0]
}

// Raptor returns the Pareto-optimal journeys by (arrival, number of buses), fewest buses first.
func (tt *Timetable) Raptor(q Query) []Journey {
	s := pool.Get().(*scratch)
	defer pool.Put(s)
	return tt.raptor(q, s)
}

// Reach returns the earliest transit arrival at every stop (Inf when unreachable).
func (tt *Timetable) Reach(q Query) []int32 {
	s := pool.Get().(*scratch)
	defer pool.Put(s)
	q.Egress = nil
	tt.raptor(q, s)
	return append([]int32(nil), s.best...)
}

func (tt *Timetable) raptor(q Query, s *scratch) []Journey {
	n := tt.Net
	if q.MaxTrips == 0 {
		q.MaxTrips = 5
	}
	s.reset(len(n.Stops), len(n.Patterns), q.MaxTrips)
	for _, a := range q.Access {
		if t := q.Depart + a.Secs; tt.open(a.Stop) && t < s.ready[a.Stop] {
			s.ready[a.Stop], s.readyRound[a.Stop] = t, 0
			s.hops[0][a.Stop] = hop{-1, a.Secs}
			if !s.marked[a.Stop] {
				s.marked[a.Stop] = true
				s.markList = append(s.markList, a.Stop)
			}
		}
	}
	dest := int32(Inf)
	var out []Journey
	for k := 1; k <= q.MaxTrips && len(s.markList) > 0; k++ {
		for _, st := range s.markList {
			s.marked[st] = false
			for _, at := range n.AtStop[st] {
				if f := s.first[at.Pattern]; f < 0 {
					s.first[at.Pattern] = at.Idx
					s.queue = append(s.queue, at.Pattern)
				} else if at.Idx < f {
					s.first[at.Pattern] = at.Idx
				}
			}
		}
		s.markList = s.markList[:0]
		for _, p := range s.queue {
			from := s.first[p]
			s.first[p] = -1
			if q.AvoidRoute != nil && q.AvoidRoute[n.Patterns[p].Route] {
				continue
			}
			pt := tt.pats[p]
			w := len(pt.stops)
			for l := range pt.lanes {
				ln := &pt.lanes[l]
				cur, board, br := -1, int32(0), int8(0)
				for i := int(from); i < w; i++ {
					st := pt.stops[i]
					if !tt.open(st) {
						continue
					}
					if cur >= 0 {
						if a := ln.arr[cur*w+i]; a < s.best[st] && a < dest {
							s.best[st] = a
							s.rides[k][st] = ride{ln.trips[cur], board, int32(i), br}
							if !s.improved[st] {
								s.improved[st] = true
								s.impr = append(s.impr, st)
							}
						}
					}
					r := s.ready[st]
					if r >= dest || i == w-1 || (cur >= 0 && r > ln.dep[cur*w+i]) {
						continue
					}
					hi := len(ln.trips)
					if cur >= 0 {
						hi = cur
					}
					lo, end := 0, hi
					for lo < hi {
						m := (lo + hi) / 2
						if ln.dep[m*w+i] < r {
							lo = m + 1
						} else {
							hi = m
						}
					}
					if lo < end && ln.dep[lo*w+i] < Inf {
						cur, board, br = lo, int32(i), s.readyRound[st]
					}
				}
			}
		}
		s.queue = s.queue[:0]

		var goal netw.Edge
		found := false
		for _, e := range q.Egress {
			if s.improved[e.Stop] && s.best[e.Stop]+e.Secs < dest {
				dest, goal, found = s.best[e.Stop]+e.Secs, e, true
			}
		}
		for _, st := range s.impr {
			s.improved[st] = false
			tt.settle(s, k, st, st, s.best[st]+netw.ChangeS+q.Slack)
			for _, e := range n.Walk[st] {
				tt.settle(s, k, st, e.Stop, s.best[st]+e.Secs+q.Slack)
			}
		}
		s.impr = s.impr[:0]
		if found {
			out = append(out, tt.trace(q, s, k, goal, dest))
		}
	}
	return out
}

func (tt *Timetable) settle(s *scratch, k int, from, to, t int32) {
	if t >= s.ready[to] || !tt.open(to) {
		return
	}
	s.ready[to], s.readyRound[to] = t, int8(k)
	s.hops[k][to] = hop{from, t - s.best[from]}
	if !s.marked[to] {
		s.marked[to] = true
		s.markList = append(s.markList, to)
	}
}

func (tt *Timetable) trace(q Query, s *scratch, k int, goal netw.Edge, arrive int32) Journey {
	j := Journey{Egress: goal.Secs, Depart: q.Depart, Arrive: arrive}
	st := goal.Stop
	for r := int8(k); ; {
		x := s.rides[r][st]
		j.Legs = append(j.Legs, Leg{x.trip, x.board, x.alight})
		h := s.hops[x.from][tt.Net.Patterns[tt.Net.Trips[x.trip].Pattern].Stops[x.board]]
		if x.from == 0 {
			j.Access = h.secs
			break
		}
		j.Walks = append(j.Walks, h.secs-q.Slack)
		st, r = h.from, x.from
	}
	for a, b := 0, len(j.Legs)-1; a < b; a, b = a+1, b-1 {
		j.Legs[a], j.Legs[b] = j.Legs[b], j.Legs[a]
	}
	for a, b := 0, len(j.Walks)-1; a < b; a, b = a+1, b-1 {
		j.Walks[a], j.Walks[b] = j.Walks[b], j.Walks[a]
	}
	return j
}
