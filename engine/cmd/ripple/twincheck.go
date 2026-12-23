package main

import (
	"fmt"
	"log"
	"math"
	"math/rand"
	"sort"

	"ripple/engine/delay"
	"ripple/engine/sim"
)

func quant(x []float64, q float64) float64 { return x[int(q*float64(len(x)-1))] }

var levels = []float64{0.1, 0.25, 0.5, 0.75, 0.9, 0.95}

// traits describe a day: how late buses are, and what becomes of a delay half an hour later.
// Absorbing a delay is what a cascade is about, so the twin must get both right.
type traits struct {
	Delay  []float64    // at levels
	Growth [3][]float64 // change 30 minutes on, at quartiles, for buses 0-2, 5-10 and 10-20 min late
	N      int
}

func (t *truth) traits(at func(trip, stop int) int32) traits {
	var d []float64
	var g [3][]float64
	for id := range t.actual {
		x := &t.net.Trips[id]
		for i, a := range t.actual[id] {
			if a == unseen {
				continue
			}
			v := float64(at(id, i) - x.Arr[i])
			d = append(d, v)
			b := -1
			switch {
			case v >= 0 && v < 120:
				b = 0
			case v >= 300 && v < 600:
				b = 1
			case v >= 600 && v < 1200:
				b = 2
			}
			if b < 0 {
				continue
			}
			for k := i + 1; k < len(x.Arr); k++ {
				if h := x.Arr[k] - x.Arr[i]; h >= 1600 && h <= 2000 && t.actual[id][k] != unseen {
					g[b] = append(g[b], float64(at(id, k)-x.Arr[k])-v)
					break
				}
			}
		}
	}
	sort.Float64s(d)
	r := traits{N: len(d)}
	for _, q := range levels {
		r.Delay = append(r.Delay, quant(d, q))
	}
	for b := range g {
		sort.Float64s(g[b])
		for _, q := range []float64{0.25, 0.5, 0.75} {
			v := 0.0
			if len(g[b]) > 20 {
				v = quant(g[b], q)
			}
			r.Growth[b] = append(r.Growth[b], v)
		}
	}
	return r
}

func (t *truth) real() traits {
	return t.traits(func(id, i int) int32 { return t.actual[id][i] })
}

// twinCheck compares simulated days with the real one, at the stops that were observed.
func twinCheck(t *truth, m *delay.Model) any {
	r := sim.New(t.net, m, 42).Base(0)
	real, fake := t.real(), t.traits(func(id, i int) int32 { return r.Arr[id][i] })
	out := map[string]any{"stops_compared": real.N}
	for i, q := range levels {
		out[fmt.Sprintf("p%02.0f", q*100)] = map[string]float64{"real_s": real.Delay[i], "simulated_s": fake.Delay[i]}
	}
	names := []string{"0-2 min late", "5-10 min late", "10-20 min late"}
	grow := map[string]any{}
	for b, n := range names {
		grow[n] = map[string]any{"real_quartiles_s": real.Growth[b], "simulated_quartiles_s": fake.Growth[b]}
	}
	out["change_30_min_later"] = grow
	log.Printf("   delay real %.0f\n            simulated %.0f\n   30 min later real %.0f\n            simulated %.0f", real.Delay, fake.Delay, real.Growth, fake.Growth)
	return out
}

// tune picks the twin's five settings by matching a training day's traits.
func tune(t *truth, m *delay.Model) delay.Tuning {
	real := t.real()
	var grid []delay.Tuning
	for _, h := range []float64{0.5, 0.75, 1, 1.3, 1.6} {
		for _, d := range []float64{-0.24, -0.2, -0.16, -0.12, -0.08, -0.04, 0} {
			for _, r := range []float64{0.01, 0.005, 0, -0.005, -0.01, -0.015} {
				for _, p := range []float64{0.4, 0.7, 1, 1.4, 1.8} {
					for _, s := range []float64{0.6, 1, 1.4, 1.8, 2.2} {
						grid = append(grid, delay.Tuning{HopScale: h, Drift: d, Recover: r, RateScale: p, StartScale: s})
					}
				}
			}
		}
	}
	cost := make([]float64, len(grid))
	parallel(len(grid), func(g int) {
		x := *m
		x.Dyn.Tune = grid[g]
		r := (&sim.Twin{Net: t.net, Model: &x, Seed: 1}).Full(nil, 0)
		f := t.traits(func(id, i int) int32 { return r.Arr[id][i] })
		for i := range levels {
			cost[g] += math.Abs(f.Delay[i] - real.Delay[i])
		}
		for b := range f.Growth {
			for i := range f.Growth[b] {
				cost[g] += math.Abs(f.Growth[b][i] - real.Growth[b][i])
			}
		}
	})
	best := 0
	for g := range cost {
		if cost[g] < cost[best] {
			best = g
		}
	}
	x := *m
	x.Dyn.Tune = grid[best]
	r := (&sim.Twin{Net: t.net, Model: &x, Seed: 1}).Full(nil, 0)
	f := t.traits(func(id, i int) int32 { return r.Arr[id][i] })
	log.Printf("tuning day, delay real %.0f\n                  simulated %.0f\n   30 min later real %.0f\n               simulated %.0f", real.Delay, f.Delay, real.Growth, f.Growth)
	return grid[best]
}

// knockOn tests the cascade's central claim on real buses: once a trip runs late, how late will
// the same bus start its next one? Forecast made when the late trip has ten minutes or more to go.
func knockOn(t *truth, m *delay.Model) any {
	type row struct{ us, zero, carry, hist, rule float64 }
	var rows []row
	from, to := t.span()
	seen := map[int32]bool{}
	for now := from + 900; now < to-1800; now += 300 {
		v := t.view(m, now, 13)
		for id := int32(0); id < int32(len(t.net.Trips)); id++ {
			o, ok := v.Obs[id]
			x := &t.net.Trips[id]
			if !ok || seen[id] || o.Delay < 600 || x.Next < 0 || x.End()-o.Sched < 600 {
				continue
			}
			nx := &t.net.Trips[x.Next]
			k := 1
			for k < 4 && k < len(nx.Arr) && t.actual[x.Next][k] == unseen {
				k++
			}
			if k == 4 || k == len(nx.Arr) || t.actual[x.Next][k] == unseen {
				continue
			}
			seen[id] = true
			real := float64(t.actual[x.Next][k] - nx.Arr[k])
			d := make([]float64, 200)
			for i := range d {
				d[i] = float64(v.Time(x.Next, nx.Arr[k], i) - nx.Arr[k])
			}
			sort.Float64s(d)
			rows = append(rows, row{math.Abs(d[100] - real), math.Abs(real), math.Abs(float64(o.Delay) - real),
				math.Abs(m.At(m.StartUnknown, .5) - real),
				math.Abs(math.Max(0, float64(o.Delay-(nx.Start()-x.End()))) - real)})
		}
	}
	n := float64(len(rows))
	mean := func(f func(row) float64) (s float64) {
		for _, r := range rows {
			s += f(r) / n
		}
		return
	}
	us, zero, carry, hist := mean(func(r row) float64 { return r.us }), mean(func(r row) float64 { return r.zero }),
		mean(func(r row) float64 { return r.carry }), mean(func(r row) float64 { return r.hist })
	r := rand.New(rand.NewSource(2))
	rule := mean(func(r row) float64 { return r.rule })
	boot, edge := make([]float64, 1000), make([]float64, 1000)
	for i := range boot {
		var a, b float64
		for range rows {
			x := rows[r.Intn(len(rows))]
			a, b = a+x.us, b+x.zero
			edge[i] += (x.rule - x.us) / n
		}
		boot[i] = 1 - a/b
	}
	sort.Float64s(boot)
	sort.Float64s(edge)
	log.Printf("knock-on: delay minus layover alone misses by %.0f s; Ripple better by %.0f to %.0f s", rule, edge[25], edge[975])
	log.Printf("knock-on: %d late buses; next trip's delay missed by %.0f s (assume on time %.0f, usual start %.0f, same delay %.0f); %.0f%% [%.0f, %.0f] better than on time",
		len(rows), us, zero, hist, carry, 100*(1-us/zero), 100*boot[25], 100*boot[975])
	return map[string]any{"late_buses": len(rows), "ripple_mae_s": us, "assume_on_time_mae_s": zero, "usual_start_mae_s": hist,
		"carry_delay_mae_s": carry, "minus_layover_mae_s": rule, "gain_over_minus_layover_s_ci95": [2]float64{edge[25], edge[975]}, "reduction_vs_on_time": 1 - us/zero, "ci95": [2]float64{boot[25], boot[975]}}
}
