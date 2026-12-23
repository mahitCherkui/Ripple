package route

import (
	"fmt"
	"math/rand"
	"reflect"
	"sort"
	"testing"

	"ripple/engine/netw"
)

func city(seed int64) *netw.Network {
	r := rand.New(rand.NewSource(seed))
	n := &netw.Network{Routes: []netw.Route{{ID: "r"}}}
	for i := 0; i < 60; i++ {
		n.Stops = append(n.Stops, netw.Stop{ID: fmt.Sprint(i), Lat: 30.2 + r.Float64()*0.03, Lon: -97.7 + r.Float64()*0.03})
	}
	type tr struct {
		t netw.Trip
		s []int32
	}
	var all []tr
	for p := 0; p < 12; p++ {
		stops := make([]int32, 4+r.Intn(8))
		for i, x := range r.Perm(60)[:len(stops)] {
			stops[i] = int32(x)
		}
		for k := 0; k < 15; k++ {
			t := netw.Trip{ID: fmt.Sprintf("%d-%d", p, k)}
			at := int32(k*600 + r.Intn(500))
			for range stops {
				t.Arr, t.Dep = append(t.Arr, at), append(t.Dep, at+int32(r.Intn(3)*20))
				at = t.Dep[len(t.Dep)-1] + int32(r.Intn(300))
				t.Timepoint, t.Seq = append(t.Timepoint, false), append(t.Seq, 0)
			}
			all = append(all, tr{t, stops})
		}
	}
	sort.SliceStable(all, func(a, b int) bool { return all[a].t.Start() < all[b].t.Start() })
	var ts []netw.Trip
	var ss [][]int32
	for _, x := range all {
		ts, ss = append(ts, x.t), append(ss, x.s)
	}
	n.Finish(ts, ss, make([]string, len(ts)))
	return n
}

func shifted(tt *Timetable, r *rand.Rand, trips int) map[int32]Times {
	ch := map[int32]Times{}
	for i := 0; i < trips; i++ {
		t := int32(r.Intn(len(tt.Net.Trips)))
		x := tt.Net.Trips[t]
		if r.Intn(8) == 0 {
			ch[t] = Times{} // cancelled
			continue
		}
		d, k := int32(r.Intn(1500)), r.Intn(len(x.Arr))
		y := Times{append([]int32(nil), x.Arr...), append([]int32(nil), x.Dep...)}
		for j := k; j < len(y.Arr); j++ {
			y.Arr[j], y.Dep[j] = y.Arr[j]+d, y.Dep[j]+d
			if r.Intn(8) == 0 && d > 1000 {
				for ; j < len(y.Arr); j++ { // broke down here
					y.Arr[j], y.Dep[j] = Inf, Inf
				}
			}
		}
		if k := 1 + r.Intn(len(y.Arr)); r.Intn(4) == 0 && k < len(y.Arr)-1 {
			y.Arr[k], y.Dep[k] = Inf, Inf // drives past one closed stop
		}
		ch[t] = y
	}
	return ch
}

// Three algorithms, one answer: on time, with late and overtaking buses, breakdowns and closures.
func TestAlgorithmsAgree(t *testing.T) {
	reached := 0
	for seed := int64(0); seed < 40; seed++ {
		r := rand.New(rand.NewSource(seed))
		tt := New(city(seed))
		if seed%2 == 1 {
			tt = tt.With(shifted(tt, r, 60)).Closing([]int32{3, 7})
		}
		csa, exp := NewCSA(tt), NewExpanded(tt)
		for i := 0; i < 60; i++ {
			q := Query{Depart: int32(r.Intn(6000)), MaxTrips: 12, Slack: int32(r.Intn(2) * 120),
				Access: []netw.Edge{{Stop: int32(r.Intn(60)), Secs: 30}},
				Egress: []netw.Edge{{Stop: int32(r.Intn(60)), Secs: 45}, {Stop: int32(r.Intn(60)), Secs: 5}}}
			js := tt.Raptor(q)
			got := int32(Inf)
			if len(js) > 0 {
				got = js[len(js)-1].Arrive
				reached++
			}
			if a, b := csa.Arrival(q), exp.Arrival(q); a != got || b != got {
				t.Fatalf("seed %d query %d: raptor %d csa %d dijkstra %d", seed, i, got, a, b)
			}
			for k, j := range js {
				check(t, tt, q, j)
				if k > 0 && (len(j.Legs) <= len(js[k-1].Legs) || j.Arrive >= js[k-1].Arrive) {
					t.Fatalf("dominated journey kept: %+v", js)
				}
			}
		}
	}
	if reached < 500 {
		t.Fatalf("only %d reachable queries; the test proves little", reached)
	}
}

// Walk through a journey by hand: every boarding is after the rider is ready.
func check(t *testing.T, tt *Timetable, q Query, j Journey) {
	t.Helper()
	at := q.Depart + j.Access
	for i, l := range j.Legs {
		x := tt.Times(l.Trip)
		if i > 0 {
			at += j.Walks[i-1] + q.Slack
		}
		if x.Dep[l.Board] < at || l.Alight <= l.Board {
			t.Fatalf("impossible leg %d in %+v", i, j)
		}
		at = x.Arr[l.Alight]
	}
	if at+j.Egress != j.Arrive {
		t.Fatalf("journey arrives %d, says %d", at+j.Egress, j.Arrive)
	}
}

func TestIncrementalEqualsRebuild(t *testing.T) {
	for seed := int64(0); seed < 20; seed++ {
		r := rand.New(rand.NewSource(seed))
		base := New(city(seed))
		inc := base
		for i := 0; i < 5; i++ {
			inc = inc.With(shifted(base, r, 10))
		}
		full := New(base.Net)
		full.times = inc.times
		for p := range full.pats {
			full.pats[p] = full.build(int32(p))
		}
		if !reflect.DeepEqual(full.pats, inc.pats) {
			t.Fatal("incremental timetable differs from a rebuild")
		}
	}
}
