package sim

import (
	"fmt"
	"math/rand"
	"reflect"
	"testing"

	"ripple/engine/delay"
	"ripple/engine/netw"
)

func model(noise float64) *delay.Model {
	flat := func(v float64) []float64 { return []float64{-v, 0, v} }
	return &delay.Model{Levels: []float64{0.1, 0.5, 0.9}, Horizons: []float64{600}, Growth: [][][]float64{{flat(noise)}},
		Start: [][]float64{flat(noise)}, StartUnknown: flat(noise),
		Dyn: delay.Dynamics{TripRate: flat(noise / 1000), HopNoise: flat(noise), Tune: delay.Tuning{HopScale: 1, RateScale: 1, StartScale: 1}}}
}

// Two routes crossing at stop 3. Buses of route A do three trips each with a 5-minute layover.
func town(gap int32) *netw.Network {
	n := &netw.Network{Routes: []netw.Route{{ID: "A"}, {ID: "B"}}}
	for i := 0; i < 12; i++ {
		n.Stops = append(n.Stops, netw.Stop{ID: fmt.Sprint(i), Lat: 30 + float64(i%6)*0.01, Lon: -97 - float64(i/6)*0.02})
	}
	a, b := []int32{0, 1, 2, 3, 4, 5}, []int32{6, 7, 3, 9, 10, 11}
	type x struct {
		t netw.Trip
		s []int32
		b string
	}
	var all []x
	for s := int32(0); s < 20000; s += gap {
		for r, st := range [][]int32{a, b} {
			t := netw.Trip{ID: fmt.Sprintf("%d-%d", r, s), Route: int32(r)}
			for k := range st {
				t.Arr = append(t.Arr, s+int32(k)*300)
				t.Timepoint = append(t.Timepoint, k%2 == 0)
			}
			t.Dep, t.Seq = append([]int32(nil), t.Arr...), make([]int32, len(st))
			all = append(all, x{t, st, fmt.Sprintf("%d-%d", r, s%1800)}) // 1500 s trip + 300 s layover
		}
	}
	var ts []netw.Trip
	var ss [][]int32
	var bs []string
	for _, y := range all {
		ts, ss, bs = append(ts, y.t), append(ss, y.s), append(bs, y.b)
	}
	n.Finish(ts, ss, bs)
	return n
}

func TestDelayPassesThroughLayovers(t *testing.T) {
	n := town(600)
	tw := New(n, model(0), 1)
	id, _ := n.FindTrip("0-600", false)
	r := tw.Spread([]Event{{Kind: Late, Trip: id, From: 0, To: 1e6, Value: 900}}, 0)
	// 900 late, layover 300 less a 120 s turnaround: each next trip starts 180 s less late
	want := []int32{900, 720, 540, 360, 180}
	for i, w := range want {
		if got := r.Arr[id][5] - n.Trips[id].Arr[5]; got != w {
			t.Fatalf("trip %d along the block is %d late, want %d", i, got, w)
		}
		if i > 0 && (r.via[id].Kind != "same_bus" || r.via[id].Depth != i) {
			t.Fatalf("cause %+v", r.via[id])
		}
		id = n.Trips[id].Next
	}
	if len(r.touched) != 5 {
		t.Fatalf("%d trips changed, want 5", len(r.touched))
	}
}

func randomEvents(r *rand.Rand, n *netw.Network) []Event {
	kinds := []string{Late, Breakdown, CloseStop, CloseRoad, CancelLine, LessOften, MoreBuses, Traffic, Demand, Hold, Standby}
	var es []Event
	for range 1 + r.Intn(4) {
		k := kinds[r.Intn(len(kinds))]
		s := n.Stops[r.Intn(len(n.Stops))]
		e := Event{Kind: k, Trip: int32(r.Intn(len(n.Trips))), Route: int32(r.Intn(2)), Lat: s.Lat, Lon: s.Lon,
			Radius: 800, From: int32(r.Intn(15000)), Value: map[string]float64{Late: 900, CloseRoad: 300, LessOften: 3, MoreBuses: 3,
				Traffic: 1.5, Demand: 3, Hold: 0.7, Standby: 900}[k]}
		if (k == Traffic || k == Demand) && r.Intn(2) == 0 {
			e.Radius = 0
		}
		e.To = e.From + int32(r.Intn(9000))
		es = append(es, e)
	}
	return es
}

// The claim that makes the twin fast: recomputing only what changed gives the full answer.
func TestSpreadEqualsFull(t *testing.T) {
	n := town(400)
	for _, gap := range []float64{0, 12} {
		m := model(40)
		m.Dyn.Gap = gap
		tw := New(n, m, 9)
		for i := 0; i < 400; i++ {
			es := randomEvents(rand.New(rand.NewSource(int64(i))), n)
			f, s := tw.Full(es, i%5), tw.Spread(es, i%5)
			if !reflect.DeepEqual(f.Arr, s.Arr) || !reflect.DeepEqual(f.Dep, s.Dep) || !reflect.DeepEqual(f.End, s.End) {
				t.Fatalf("gap %v scenario %d %+v: spread differs from full", gap, i, es)
			}
		}
	}
}

func TestSameSeedSameReport(t *testing.T) {
	n := town(400)
	es := []Event{{Kind: Breakdown, Trip: 9, From: 2000, To: 1e6}, {Kind: Traffic, From: 3000, To: 9000, Value: 1.4}}
	a, err := New(n, model(40), 3).Study(es, 16)
	b, _ := New(n, model(40), 3).Study(es, 16)
	if err != nil || !reflect.DeepEqual(a, b) {
		t.Fatal("not reproducible", err)
	}
	c, _ := New(n, model(40), 4).Study(es, 16)
	if reflect.DeepEqual(a.Curve, c.Curve) {
		t.Fatal("seed has no effect")
	}
	if a.Lost < 1 || a.BrokenAfter <= a.BrokenBefore {
		t.Fatalf("a breakdown must cost trips and connections: %+v", a)
	}
}

func TestStandbyRestoresService(t *testing.T) {
	n := town(400)
	tw := New(n, model(0), 1)
	e := Event{Kind: Breakdown, Trip: 4, From: 0, To: 1e6}
	lost, _ := tw.Study([]Event{e}, 1)
	kept, _ := tw.Study([]Event{e, {Kind: Standby, From: 0, To: 1e6, Value: 600}}, 1)
	if kept.Lost >= lost.Lost || lost.Lost < 2 {
		t.Fatalf("lost %v without a spare bus, %v with one", lost.Lost, kept.Lost)
	}
}

func TestBadScenarios(t *testing.T) {
	tw := New(town(600), model(0), 1)
	for _, e := range []Event{{Kind: "x"}, {Kind: Late, Trip: 9999, Value: 100}, {Kind: Traffic, Value: 99}, {Kind: CloseStop}, {Kind: Traffic, Value: 2, From: 5, To: 1}} {
		if _, err := tw.Study([]Event{e}, 1); err == nil {
			t.Fatalf("accepted %+v", e)
		}
	}
}

// Closing a terminal must not look like losing the bus.
func TestClosedTerminalKeepsTheBus(t *testing.T) {
	n := town(600)
	s := n.Stops[5]
	r, err := New(n, model(0), 1).Study([]Event{{Kind: CloseStop, Lat: s.Lat, Lon: s.Lon, Radius: 100, From: 0, To: 1e6}}, 1)
	if err != nil || r.Lost != 0 || len(r.Hits) == 0 {
		t.Fatalf("lost %v trips, %d touched, %v", r.Lost, len(r.Hits), err)
	}
}

// A bus that broke down cannot come back just because its next trip was cancelled.
func TestCancelledTripDoesNotRepairTheBus(t *testing.T) {
	n := town(600)
	tw := New(n, model(0), 1)
	a, _ := n.FindTrip("0-0", false)
	c, _ := n.FindTrip("0-3600", false)
	cut := Event{Kind: CancelLine, Route: 0, From: 1700, To: 1900} // only the trip between them
	r := tw.Spread([]Event{{Kind: Breakdown, Trip: a, From: 0, To: 1e6}, cut}, 0)
	if r.End[c] != Never {
		t.Fatalf("a broken bus ran again and finished at %d", r.End[c])
	}
	r = tw.Spread([]Event{{Kind: Late, Trip: a, From: 0, To: 1e6, Value: 3600}, cut}, 0)
	if late := r.Arr[c][0] - 3600; late < 1500 { // free at 5100, plus the turnaround
		t.Fatalf("an hour's delay shrank to %d s across a cancelled trip", late)
	}
}
