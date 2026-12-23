package events

import "ripple/engine/netw"

// Bus is where one vehicle is and how late it runs.
type Bus struct {
	Ping
	Index int32 // trip in the network, or -1 when the trip is not in the schedule
	Delay int32 // seconds behind schedule
	Sched int32 // scheduled time at the bus's position
}

const StaleS = 600 // a bus silent this long is no longer shown

// Locate finds a ping's place in the schedule. Between two stops the scheduled time is
// interpolated by straight-line distance, which needs no map matching.
func Locate(n *netw.Network, p Ping) Bus {
	b := Bus{Ping: p, Index: -1}
	i, ok := n.FindTrip(p.Trip, p.StartDate != "" && p.StartDate < n.Date)
	if !ok || p.StartDate > n.Date {
		return b
	}
	t := &n.Trips[i]
	stops := n.Patterns[t.Pattern].Stops
	k := 0
	for k < len(t.Seq)-1 && t.Seq[k] < p.Seq {
		k++
	}
	b.Index = i
	now := int32(p.TS - n.Midnight)
	switch {
	case k == 0:
		// waiting to start: early is not a delay
		b.Sched = t.Dep[0]
		b.Delay = max(0, now-t.Dep[0])
		return b
	case p.Status == 1:
		b.Sched = min(max(now, t.Arr[k]), t.Dep[k]) // standing at the stop until departure is on time
	default:
		a, c := n.Stops[stops[k-1]], n.Stops[stops[k]]
		d0 := netw.Dist(float64(p.Lat), float64(p.Lon), a.Lat, a.Lon)
		d1 := netw.Dist(float64(p.Lat), float64(p.Lon), c.Lat, c.Lon)
		f := 0.0
		if d0+d1 > 0 {
			f = d0 / (d0 + d1)
		}
		b.Sched = t.Dep[k-1] + int32(f*float64(t.Arr[k]-t.Dep[k-1]))
	}
	b.Delay = now - b.Sched
	return b
}

// State is the newest report of every vehicle.
type State map[string]Ping

func (s State) Apply(p Ping) {
	if p.TS > s[p.Vehicle].TS {
		s[p.Vehicle] = p
	}
}

// Buses places every vehicle heard within StaleS of now.
func (s State) Buses(n *netw.Network, now int64) []Bus {
	out := make([]Bus, 0, len(s))
	for _, p := range s {
		if now-p.TS <= StaleS {
			out = append(out, Locate(n, p))
		}
	}
	return out
}

// Replay rebuilds the state as it was known at a past moment: nothing fetched later is used.
func (l *Log) Replay(at int64) (State, error) {
	s := State{}
	err := l.Range(at-StaleS, at, s.Apply)
	return s, err
}
