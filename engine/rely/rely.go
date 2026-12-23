// Package rely plans by probability: it proposes several journeys, plays each through hundreds of
// possible futures of the network, and picks by the rider's objective.
package rely

import (
	"fmt"
	"math"
	"slices"
	"sort"

	"ripple/engine/delay"
	"ripple/engine/netw"
	"ripple/engine/route"
)

const (
	Draws    = 400
	MaxWaitS = 5400  // a rider gives up on a leg after this
	FailS    = 10800 // and is counted as this late, so stranding is never free
)

// option is one bus for one leg: positions and scheduled times at the two stops, and when it is
// expected to get there.
type option struct{ trip, ia, ib, dep, arr, exp int32 }

// Plan is a journey with everything the simulation says about it.
type Plan struct {
	Journey   route.Journey
	WalkS     int32
	OnTime    float64 // P(arrive by the deadline)
	Mean      float64 // seconds of the service day
	P10       int32
	P50       int32
	P90       int32
	CVaR90    float64   // mean arrival in the worst tenth of futures
	Miss      []float64 // P(the planned bus leaves before you get there), per leg
	Stranded  float64   // P(no later bus on that leg within 90 minutes)
	BackupS   float64   // extra seconds when any change is missed
	arrivals  []int32
	optionSet [][]option
}

// TransferRisk is the chance that at least one change (not the first boarding) fails.
func (p *Plan) TransferRisk() float64 {
	ok := 1.0
	for _, m := range p.Miss[min(1, len(p.Miss)):] {
		ok *= 1 - m
	}
	return 1 - ok
}

type Planner struct {
	View *delay.View
	TT   *route.Timetable // with expected delays applied
}

func NewPlanner(v *delay.View, base *route.Timetable) *Planner {
	return &Planner{View: v, TT: base.With(v.Expected())}
}

// options are all buses that would do for one leg: any trip serving both stops in order.
func (pl *Planner) options(l route.Leg) []option {
	n := pl.View.Net
	t := &n.Trips[l.Trip]
	stops := n.Patterns[t.Pattern].Stops
	a, b := stops[l.Board], stops[l.Alight]
	var out []option
	for _, at := range n.AtStop[a] {
		p := &n.Patterns[at.Pattern]
		ib := -1
		for i := int(at.Idx) + 1; i < len(p.Stops); i++ {
			if p.Stops[i] == b {
				ib = i
				break
			}
		}
		if ib < 0 {
			continue
		}
		lo := sort.Search(len(p.Trips), func(i int) bool { return n.Trips[p.Trips[i]].Dep[at.Idx] >= t.Dep[l.Board]-2700 })
		for _, id := range p.Trips[lo:] {
			x := &n.Trips[id]
			if x.Dep[at.Idx] > t.Dep[l.Board]+MaxWaitS {
				break
			}
			if e := pl.TT.Times(id); len(e.Dep) > 0 && e.Arr[ib] < route.Inf {
				out = append(out, option{id, at.Idx, int32(ib), x.Dep[at.Idx], x.Arr[ib], e.Arr[ib]})
			}
		}
	}
	sort.Slice(out, func(a, b int) bool {
		if out[a].dep != out[b].dep {
			return out[a].dep < out[b].dep
		}
		return out[a].trip < out[b].trip
	})
	return out
}

// Alternatives are every bus that would do for one leg, the planned one included.
func (pl *Planner) Alternatives(l route.Leg) []route.Leg {
	var out []route.Leg
	for _, o := range pl.options(l) {
		out = append(out, route.Leg{Trip: o.trip, Board: o.ia, Alight: o.ib})
	}
	return out
}

// board is what a rider at the stop from time at does. They take the planned bus unless one that
// is expected to arrive sooner leaves first; if the planned bus is gone, they take the bus
// expected to arrive soonest. Judged by what is expected, never by how things turn out. dep says
// when a bus leaves, or Gone.
func board(set []option, planned, at int32, dep func(o *option) int32) (best *option, leaves int32, missed bool) {
	leaves, missed = Gone, true
	for i := range set {
		if o := &set[i]; o.trip == planned {
			if d := dep(o); d >= at && d < Gone {
				best, leaves, missed = o, d, false
			}
		}
	}
	limit := leaves
	for i := range set {
		o := &set[i]
		if o.trip == planned || (best != nil && o.exp >= best.exp) {
			continue
		}
		if d := dep(o); d >= at && d < limit && d-at <= MaxWaitS {
			best, leaves = o, d
		}
	}
	return
}

// Gone marks a bus that cannot be boarded.
const Gone = math.MaxInt32

// Board applies the same rule to real departures, for scoring a plan against what happened.
func (pl *Planner) Board(l route.Leg, at int32, dep func(trip, stop int32) int32) (took route.Leg, leaves int32, missed bool) {
	o, leaves, missed := board(pl.options(l), l.Trip, at, func(o *option) int32 { return dep(o.trip, o.ia) })
	if o == nil {
		return route.Leg{Trip: -1}, Gone, missed
	}
	return route.Leg{Trip: o.trip, Board: o.ia, Alight: o.ib}, leaves, missed
}

// Evaluate plays the journey through the given number of futures.
func (pl *Planner) Evaluate(j route.Journey, deadline int32, draws int) Plan {
	v := pl.View
	p := Plan{Journey: j, WalkS: j.Access + j.Egress, Miss: make([]float64, len(j.Legs)), arrivals: make([]int32, draws)}
	for _, w := range j.Walks {
		p.WalkS += max(0, w-netw.ChangeS)
	}
	for _, l := range j.Legs {
		p.optionSet = append(p.optionSet, pl.options(l))
	}
	var sum, okSum, missSum float64
	missed, made := 0, 0
	for d := 0; d < draws; d++ {
		at := j.Depart + j.Access
		anyMiss, stranded := false, false
		for i, l := range j.Legs {
			if i > 0 {
				at += j.Walks[i-1]
			}
			best, leaves, gone := board(p.optionSet[i], l.Trip, at, func(o *option) int32 { return v.Time(o.trip, o.dep, d) })
			if gone {
				p.Miss[i]++
				anyMiss = anyMiss || i > 0
			}
			if best == nil || leaves-at > MaxWaitS {
				stranded = true
				break
			}
			at = max(v.Time(best.trip, best.arr, d), leaves+(best.arr-best.dep)/2)
		}
		if stranded {
			p.Stranded++
			at = j.Arrive + FailS
		} else {
			at += j.Egress
		}
		p.arrivals[d] = at
		sum += float64(at)
		if at <= deadline {
			p.OnTime++
		}
		if anyMiss {
			missSum += float64(at)
			missed++
		} else if !stranded {
			okSum += float64(at)
			made++
		}
	}
	f := float64(draws)
	p.Mean, p.OnTime, p.Stranded = sum/f, p.OnTime/f, p.Stranded/f
	for i := range p.Miss {
		p.Miss[i] /= f
	}
	switch {
	case missed > 0 && made > 0:
		p.BackupS = max(0, missSum/float64(missed)-okSum/float64(made))
	case missed > 0:
		p.BackupS = FailS // never works as planned
	}
	s := append([]int32(nil), p.arrivals...)
	sort.Slice(s, func(a, b int) bool { return s[a] < s[b] })
	p.P10, p.P50, p.P90 = s[draws/10], s[draws/2], s[draws*9/10]
	tail := s[draws*9/10:]
	for _, x := range tail {
		p.CVaR90 += float64(x) / float64(len(tail))
	}
	return p
}

func key(j route.Journey) string {
	k := ""
	for _, l := range j.Legs {
		k += fmt.Sprintf("%d:%d:%d|", l.Trip, l.Board, l.Alight)
	}
	return k
}

// Candidates are journeys worth simulating: the fastest ones, ones with more time to change,
// and ones that avoid the main route of the fastest.
func (pl *Planner) Candidates(q route.Query) []route.Journey {
	seen := map[string]bool{}
	var out []route.Journey
	add := func(js []route.Journey) {
		for _, j := range js {
			j.Depart = q.Depart
			if k := key(j); !seen[k] {
				seen[k] = true
				out = append(out, j)
			}
		}
	}
	first := pl.TT.Raptor(q)
	add(first)
	for _, s := range []int32{180, 420, 720} {
		r := q
		r.Slack = s
		add(pl.TT.Raptor(r))
	}
	if len(first) > 0 {
		n := pl.View.Net
		for _, l := range first[len(first)-1].Legs {
			r := q
			r.AvoidRoute = map[int32]bool{n.Trips[l.Trip].Route: true}
			add(pl.TT.Raptor(r))
		}
	}
	return out
}

// Objectives a rider can choose.
const (
	Fastest     = "fastest"
	OnTime      = "on_time"
	SafeChange  = "transfer_risk"
	FewChanges  = "fewest_transfers"
	LeastWalk   = "least_walking"
	Predictable = "predictable"
	WorstCase   = "worst_case"
	BestBackup  = "best_backup"
)

var Objectives = []string{Fastest, OnTime, SafeChange, FewChanges, LeastWalk, Predictable, WorstCase, BestBackup}

func score(p *Plan, objective string) float64 {
	switch objective {
	case OnTime:
		return -p.OnTime
	case SafeChange:
		return p.TransferRisk()
	case FewChanges:
		return float64(len(p.Journey.Legs))
	case LeastWalk:
		return float64(p.WalkS)
	case Predictable:
		return float64(p.P90 - p.P10)
	case WorstCase:
		return p.CVaR90
	case BestBackup:
		return p.TransferRisk() * p.BackupS
	}
	return p.Mean
}

// Pick returns the best plan for an objective. Near-ties go to the earlier expected arrival, so
// one lucky draw in 400 cannot buy a much slower trip.
func Pick(ps []Plan, objective string) int {
	if len(ps) == 0 {
		return -1
	}
	tol := map[string]float64{OnTime: 0.01, SafeChange: 0.01, LeastWalk: 60, Predictable: 60, WorstCase: 30, BestBackup: 15}[objective]
	best := math.Inf(1)
	for i := range ps {
		best = min(best, score(&ps[i], objective))
	}
	at := -1
	for i := range ps {
		if score(&ps[i], objective) <= best+tol && (at < 0 || ps[i].Mean < ps[at].Mean) {
			at = i
		}
	}
	return at
}

// Plans simulates every candidate and drops those another plan beats on everything.
func (pl *Planner) Plans(q route.Query, deadline int32) []Plan {
	var all []Plan
	for _, j := range pl.Candidates(q) {
		all = append(all, pl.Evaluate(j, deadline, Draws))
	}
	// waiting hours for a line with no transfer is a trade-off nobody wants
	best := math.Inf(1)
	for i := range all {
		best = min(best, all[i].Mean)
	}
	all = slices.DeleteFunc(all, func(p Plan) bool { return p.Mean-float64(q.Depart) > 2*(best-float64(q.Depart))+1800 })
	return Pareto(all)
}

func Pareto(all []Plan) []Plan {
	var out []Plan
	for i := range all {
		a, beaten := &all[i], false
		for k := range all {
			b := &all[k]
			if i == k {
				continue
			}
			le, lt := true, false
			for _, o := range Objectives {
				x, y := score(b, o), score(a, o)
				le, lt = le && x <= y, lt || x < y
			}
			if le && (lt || k < i) {
				beaten = true
				break
			}
		}
		if !beaten {
			out = append(out, *a)
		}
	}
	sort.SliceStable(out, func(a, b int) bool { return out[a].Mean < out[b].Mean })
	return out
}

func pct(x float64) string {
	return fmt.Sprintf("%.0f%%", 100*x)
}

// Explain says why the chosen plan beats the fastest one, in the numbers that differ.
func Explain(p, fastest *Plan, hasDeadline bool) string {
	if key(p.Journey) == key(fastest.Journey) {
		if len(p.Journey.Legs) > 1 {
			return fmt.Sprintf("Fastest option, with a %s chance of missing a transfer.", pct(p.TransferRisk()))
		}
		return "Fastest option, with no transfer to miss."
	}
	d := int(math.Round((p.Mean - fastest.Mean) / 60))
	head := "Takes about the same time"
	if d > 0 {
		head = fmt.Sprintf("Takes about %d more minute%s on average", d, map[bool]string{false: "s"}[d == 1])
	} else if d < 0 {
		head = fmt.Sprintf("Arrives about %d minutes sooner on average", -d)
	}
	switch {
	case hasDeadline && p.OnTime-fastest.OnTime >= 0.02:
		return fmt.Sprintf("%s, but raises your chance of arriving on time from %s to %s.", head, pct(fastest.OnTime), pct(p.OnTime))
	case fastest.TransferRisk()-p.TransferRisk() >= 0.02:
		return fmt.Sprintf("%s, but cuts the chance of missing a transfer from %s to %s.", head, pct(fastest.TransferRisk()), pct(p.TransferRisk()))
	case len(p.Journey.Legs) < len(fastest.Journey.Legs):
		return fmt.Sprintf("%s, with fewer transfers.", head)
	case fastest.WalkS-p.WalkS >= 60:
		return fmt.Sprintf("%s, with %d minutes less walking.", head, (fastest.WalkS-p.WalkS)/60)
	case (fastest.P90-fastest.P10)-(p.P90-p.P10) >= 60:
		return fmt.Sprintf("%s, with an arrival range %d minutes narrower.", head, ((fastest.P90-fastest.P10)-(p.P90-p.P10))/60)
	}
	return head + "."
}

// Leave is one departure the reverse planner considered.
type Leave struct {
	Depart int32
	Plan   Plan
}

// ArriveBy finds the latest departure whose best plan reaches the deadline with the wanted
// probability. It returns every departure tried, latest first; ok says whether the last one works.
func (pl *Planner) ArriveBy(q route.Query, deadline int32, want float64, earliest int32) (tried []Leave, ok bool) {
	const step = 300
	for t := deadline - step; t >= earliest; t -= step {
		q.Depart = t
		best := Plan{OnTime: -1}
		for _, j := range pl.Candidates(q) {
			if j.Arrive > deadline {
				continue
			}
			if p := pl.Evaluate(j, deadline, Draws); p.OnTime > best.OnTime || (p.OnTime == best.OnTime && p.Mean < best.Mean) {
				best = p
			}
		}
		if best.OnTime < 0 {
			continue
		}
		tried = append(tried, Leave{t, best})
		if best.OnTime >= want {
			// leave as late as the same journey still allows, to the half minute
			for lo, hi := int32(0), int32(step/30); hi-lo > 1; {
				mid, j := (lo+hi)/2, best.Journey
				j.Depart = t + 30*mid
				if p := pl.Evaluate(j, deadline, Draws); p.OnTime >= want {
					lo = mid
					tried[len(tried)-1] = Leave{j.Depart, p}
				} else {
					hi = mid
				}
			}
			return tried, true
		}
	}
	return tried, false
}

// LeaveBy is the latest a rider can set off and still find the first bus of the plan 19 times in 20.
func (pl *Planner) LeaveBy(p *Plan) int32 {
	l := p.Journey.Legs[0]
	sched := pl.View.Net.Trips[l.Trip].Dep[l.Board]
	x := make([]int32, Draws)
	for d := range x {
		x[d] = pl.View.Time(l.Trip, sched, d)
	}
	slices.Sort(x)
	return max(p.Journey.Depart, x[Draws/20]-p.Journey.Access)
}

// Connection is the probability that a rider on trip a, leaving it at position ia, catches trip b
// at position ib after walking.
func Connection(v *delay.View, a, ia, b, ib, walk int32, draws int) float64 {
	ta, tb := &v.Net.Trips[a], &v.Net.Trips[b]
	ok := 0
	for d := 0; d < draws; d++ {
		if v.Time(b, tb.Dep[ib], d) >= v.Time(a, ta.Arr[ia], d)+walk {
			ok++
		}
	}
	return float64(ok) / float64(draws)
}
