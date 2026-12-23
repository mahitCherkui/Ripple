package delay

import (
	"testing"

	"ripple/engine/netw"
)

func line() (*netw.Network, *Model) {
	n := &netw.Network{Routes: []netw.Route{{ID: "A"}}}
	t := netw.Trip{ID: "x", Headsign: "x"}
	var stops []int32
	for i := range int32(10) {
		n.Stops = append(n.Stops, netw.Stop{ID: string(rune('0' + i)), Lat: 30 + float64(i)*0.01, Lon: -97})
		stops, t.Arr, t.Seq = append(stops, i), append(t.Arr, i*300), append(t.Seq, i+1)
		t.Timepoint = append(t.Timepoint, true)
	}
	t.Dep = append([]int32(nil), t.Arr...)
	n.Finish([]netw.Trip{t}, [][]int32{stops}, []string{""})
	spread := []float64{-60, 0, 900}
	return n, &Model{Levels: []float64{0.1, 0.5, 0.9}, Horizons: []float64{300, 3000}, Growth: [][][]float64{{spread}, {spread}},
		Start: [][]float64{spread}, StartUnknown: spread}
}

func median(v *View, sched int32) int32 {
	n := 0
	lo, hi := int32(0), int32(20000)
	for hi-lo > 1 {
		m := (lo + hi) / 2
		n = 0
		for d := range 400 {
			if v.Time(0, sched, d) <= m {
				n++
			}
		}
		if n >= 200 {
			hi = m
		} else {
			lo = m
		}
	}
	return hi
}

// Silence is not a delay: an old report from an on-time bus must not read as a stuck bus, while a
// fresh report that it has still not reached an overdue stop must.
func TestOldReportIsNotAStuckBus(t *testing.T) {
	n, m := line()
	at := func(age int32) int32 {
		v := &View{Net: n, Model: m, Now: 900, Obs: map[int32]Obs{0: {Sched: 500, Delay: 0, Age: age}}, Waiting: map[int32]bool{}, Seed: 3}
		return median(v.Ready(), 2400)
	}
	if fresh, old := at(5), at(400); fresh < old+120 {
		t.Fatalf("fresh report %d, old report %d", fresh, old)
	} else if old > 2460 {
		t.Fatalf("an on-time bus with a lost signal is put %d s late", old-2400)
	}
}

func TestCancelledTripIsNotOffered(t *testing.T) {
	n, m := line()
	v := (&View{Net: n, Model: m, Obs: map[int32]Obs{}, Waiting: map[int32]bool{}, Cancelled: map[int32]bool{0: true}}).Ready()
	if x, ok := v.Expected()[0]; !ok || len(x.Dep) != 0 {
		t.Fatal("a cancelled trip still has times, so a rider could be sent to it")
	}
}
