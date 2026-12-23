// Package delay draws possible futures for every bus from the tables models/delay_growth.py fits.
package delay

import (
	"encoding/json"
	"fmt"
	"os"
	"sort"

	"ripple/engine/netw"
	"ripple/engine/route"
)

type Dynamics struct {
	Drift    float64   `json:"drift_per_s"`
	Recover  float64   `json:"recover_per_min"`
	Gap      float64   `json:"gap_s"`
	TripRate []float64 `json:"trip_rate"`
	HopNoise []float64 `json:"hop_noise"`
	CI       struct {
		Gap [2]float64 `json:"gap_s"`
	} `json:"ci95"`
	Tune Tuning `json:"-"`
}

// Tuning adjusts the twin's hop-by-hop dynamics so whole days come out as late as real ones.
type Tuning struct {
	HopScale   float64 `json:"hop_scale"`   // share of hop noise that is real, not GPS timing error
	Drift      float64 `json:"drift"`       // seconds gained per scheduled second
	Recover    float64 `json:"recover"`     // share of lateness made up per minute (negative)
	RateScale  float64 `json:"rate_scale"`  // how much of a trip's slowness lasts the whole trip
	StartScale float64 `json:"start_scale"` // share of start delay
}

type Model struct {
	Levels       []float64     `json:"levels"`
	Horizons     []float64     `json:"horizons"`
	Delays       []float64     `json:"delays"`
	Growth       [][][]float64 `json:"growth"`
	Knock        []float64     `json:"knock"`
	Start        [][]float64   `json:"start"`
	StartUnknown []float64     `json:"start_unknown"`
	Dyn          Dynamics      `json:"dynamics"`
	TrainedOn    []string      `json:"trained_on"`
}

func Load(path string) (*Model, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	m := &Model{}
	if err := json.Unmarshal(b, m); err != nil {
		return nil, err
	}
	q := len(m.Levels)
	ok := q > 1 && len(m.Growth) == len(m.Horizons) && len(m.Growth) > 0 && len(m.Start) == len(m.Knock)+1 &&
		len(m.StartUnknown) == q && len(m.Dyn.TripRate) == q && len(m.Dyn.HopNoise) == q
	for _, g := range m.Growth {
		ok = ok && len(g) == len(m.Delays)+1
	}
	if !ok {
		return nil, fmt.Errorf("%s: tables have the wrong shape", path)
	}
	if c := m.Dyn.CI.Gap; c[0] <= 0 && c[1] >= 0 {
		m.Dyn.Gap = 0 // no measurable effect of the gap ahead: do not simulate one
	}
	m.Dyn.Tune = Tuning{1, m.Dyn.Drift, m.Dyn.Recover, 1, 1}
	return m, nil
}

// At reads a quantile table at probability u, linear between levels.
func (m *Model) At(q []float64, u float64) float64 {
	k := sort.SearchFloat64s(m.Levels, u)
	if k == 0 {
		return q[0]
	}
	if k == len(q) {
		return q[k-1]
	}
	f := (u - m.Levels[k-1]) / (m.Levels[k] - m.Levels[k-1])
	return q[k-1] + f*(q[k]-q[k-1])
}

// Grow is the change in delay h scheduled seconds ahead for a bus now d0 late.
func (m *Model) Grow(h, d0, u float64) float64 {
	if h <= 0 {
		return 0
	}
	d := sort.SearchFloat64s(m.Delays, d0)
	k := sort.SearchFloat64s(m.Horizons, h)
	if k == 0 {
		return m.At(m.Growth[0][d], u) * h / m.Horizons[0]
	}
	if k == len(m.Horizons) {
		return m.At(m.Growth[k-1][d], u)
	}
	f := (h - m.Horizons[k-1]) / (m.Horizons[k] - m.Horizons[k-1])
	return (1-f)*m.At(m.Growth[k-1][d], u) + f*m.At(m.Growth[k][d], u)
}

// U is a uniform number fixed by its keys, so a bus has the same luck in every plan compared
// within one draw, and any result can be reproduced from its seed.
func U(seed uint64, draw int, trip int32, kind uint64) float64 {
	x := seed ^ uint64(draw+1)*0x9E3779B97F4A7C15 ^ uint64(trip+1)*0xC2B2AE3D27D4EB4F ^ (kind+1)*0x165667B19E3779F9
	x ^= x >> 30
	x *= 0xBF58476D1CE4E5B9
	x ^= x >> 27
	x *= 0x94D049BB133111EB
	x ^= x >> 31
	return (float64(x>>11) + 0.5) / (1 << 53)
}

// Obs is the last thing known about a bus: how late it was at a point of its schedule, and Age,
// how many seconds ago that was. An old report says nothing about the time since.
type Obs struct{ Sched, Delay, Age int32 }

// View is what is known at one moment. Everything predicted from it uses nothing later. Call Ready
// once Obs is filled.
type View struct {
	Net   *netw.Network
	Model *Model
	Now   int32
	Obs   map[int32]Obs
	Seed  uint64
	// Waiting are trips whose bus already stands at the first stop: its previous trip is over.
	Waiting map[int32]bool
	// Cancelled are trips the agency says will not run.
	Cancelled map[int32]bool
	floor     map[int32]float64
}

const maxChain = 3 // trips back along the block that can still make this one late

// above returns the smallest probability at which f reaches min. f must not decrease.
func above(f func(u float64) float64, min float64) float64 {
	if f(0) >= min {
		return 0
	}
	lo, hi := 0.0, 1.0
	if f(1) < min {
		return 1
	}
	for range 14 {
		m := (lo + hi) / 2
		if f(m) < min {
			lo = m
		} else {
			hi = m
		}
	}
	return hi
}

const (
	minAhead = 60  // a stop seconds away says nothing about luck, only about position error
	maxFloor = 0.9 // a silent bus is more often a lost signal than a stuck bus
)

// Ready prepares a view for drawing. For a bus on the road it finds how unlucky it must at least
// be, given that it has not reached its next stop yet: futures that would already have happened
// are ruled out, and the remaining ones keep their relative odds.
func (v *View) Ready() *View {
	v.floor = make(map[int32]float64, len(v.Obs))
	for trip, o := range v.Obs {
		for _, s := range v.Net.Trips[trip].Arr {
			if s < o.Sched+minAhead {
				continue
			}
			f := func(u float64) float64 {
				return float64(s+o.Delay) + v.Model.Grow(float64(s-o.Sched), float64(o.Delay), u)
			}
			if a := above(f, float64(v.Now-o.Age)); a > 0 {
				v.floor[trip] = min(a, maxFloor)
			}
			break
		}
	}
	return v
}

func (v *View) luck(trip int32, draw int) float64 {
	u := U(v.Seed, draw, trip, 1)
	if a := v.floor[trip]; a > 0 {
		return a + (1-a)*u
	}
	return u
}

// base is the delay a trip carries and the scheduled time from which it grows.
func (v *View) base(trip int32, draw int, depth int) (sched int32, delay float64) {
	if o, ok := v.Obs[trip]; ok {
		return o.Sched, float64(o.Delay)
	}
	t := &v.Net.Trips[trip]
	table, carried := v.Model.StartUnknown, 0.0
	if v.Waiting[trip] {
		table = v.Model.Start[0]
	} else if t.Prev >= 0 && depth < maxChain && !v.Cancelled[t.Prev] {
		p := &v.Net.Trips[t.Prev]
		// a previous trip that should be running but is not seen tells us nothing
		if _, seen := v.Obs[t.Prev]; seen || p.Start() >= v.Now {
			s, d := v.base(t.Prev, draw, depth+1)
			d += v.Model.Grow(float64(p.End()-s), d, v.luck(t.Prev, draw))
			knock := d - float64(t.Start()-p.End())
			carried = max(0, knock)
			table = v.Model.Start[sort.SearchFloat64s(v.Model.Knock, knock)]
		}
	}
	u := U(v.Seed, draw, trip, 0)
	if late := float64(v.Now-t.Start()) - carried; late > table[0] {
		// due already and not seen: it can only start from now on
		a := above(func(u float64) float64 { return v.Model.At(table, u) }, late)
		u = a + (1-a)*u
	}
	return t.Start(), carried + v.Model.At(table, u)
}

// Delay is one draw of the trip's delay at a scheduled time.
func (v *View) Delay(trip int32, sched int32, draw int) float64 {
	s, d := v.base(trip, draw, 0)
	return d + v.Model.Grow(float64(sched-s), d, v.luck(trip, draw))
}

// Time is one draw of when the trip leaves (or reaches) a stop.
func (v *View) Time(trip int32, sched int32, draw int) int32 {
	x := sched + int32(v.Delay(trip, sched, draw))
	if o, ok := v.Obs[trip]; ok && sched <= o.Sched {
		return x
	}
	return max(x, v.Now)
}

// Expected are median times for every trip whose known delay, or whose bus's delay, moves it.
func (v *View) Expected() map[int32]route.Times {
	out := map[int32]route.Times{}
	set := func(trip, from int32, d0 float64) float64 {
		t := &v.Net.Trips[trip]
		x := route.Times{Arr: make([]int32, len(t.Arr)), Dep: make([]int32, len(t.Dep))}
		last := int32(-1 << 30)
		var d float64
		for i := range t.Arr {
			d = d0 + v.Model.Grow(float64(t.Arr[i]-from), d0, 0.5)
			x.Arr[i] = max(last, t.Arr[i]+int32(d))
			x.Dep[i] = max(x.Arr[i], t.Dep[i]+int32(d))
			last = x.Dep[i]
		}
		out[trip] = x
		return d
	}
	for trip := range v.Cancelled {
		out[trip] = route.Times{}
	}
	for trip, o := range v.Obs {
		end := set(trip, o.Sched, float64(o.Delay))
		for k, t := 0, v.Net.Trips[trip].Next; t >= 0 && k < maxChain; k++ {
			if _, seen := v.Obs[t]; seen || v.Waiting[t] || v.Cancelled[t] {
				break
			}
			p := &v.Net.Trips[v.Net.Trips[t].Prev]
			knock := end - float64(v.Net.Trips[t].Start()-p.End())
			if knock <= 0 {
				break
			}
			end = set(t, v.Net.Trips[t].Start(), knock+v.Model.At(v.Model.Start[sort.SearchFloat64s(v.Model.Knock, knock)], 0.5))
			t = v.Net.Trips[t].Next
		}
	}
	return out
}
