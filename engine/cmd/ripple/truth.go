package main

import (
	"encoding/csv"
	"math"
	"math/rand"
	"os"
	"path/filepath"
	"sort"
	"strconv"

	"ripple/engine/delay"
	"ripple/engine/events"
	"ripple/engine/netw"
	"ripple/engine/server"
)

const unseen = math.MinInt32

type seen struct {
	at    int64 // unix
	trip  int32
	idx   int32
	delay int32
}

// truth is what buses really did on one service day.
type truth struct {
	net    *netw.Network
	log    *events.Log
	order  []seen    // by time
	actual [][]int32 // per trip and stop, service-day seconds, or unseen
	// cancellations as announced: the list in force from each moment on
	told []notice
	gone []bool // trips that were cancelled and never seen running
}

type notice struct {
	at  int64
	all map[int32]bool
}

// announcements reads every trip-updates snapshot recorded during the service day.
func (t *truth) announcements(raw string) error {
	files, err := filepath.Glob(filepath.Join(raw, "trip_updates", "*", "*", "*.pb.gz"))
	if err != nil {
		return err
	}
	var use []string
	for _, f := range files {
		if at := events.SnapshotMs(f) / 1000; at >= t.net.Midnight && at < t.net.Midnight+30*3600 {
			use = append(use, f)
		}
	}
	sort.Strings(use)
	got := make([]notice, len(use))
	bad := make([]error, len(use))
	parallel(len(use), func(i int) {
		c, err := events.ReadCancelled(use[i])
		got[i], bad[i] = notice{events.SnapshotMs(use[i]) / 1000, server.Cancelled(t.net, c)}, err
	})
	t.gone = make([]bool, len(t.net.Trips))
	for i, n := range got {
		if bad[i] != nil {
			continue // a damaged snapshot: the list before it stands
		}
		t.told = append(t.told, n)
		for id := range n.all {
			t.gone[id] = true
		}
	}
	sort.Slice(t.told, func(a, b int) bool { return t.told[a].at < t.told[b].at })
	for id := range t.gone {
		for _, a := range t.actual[id] {
			t.gone[id] = t.gone[id] && a == unseen
		}
	}
	return nil
}

func (t *truth) cancelled(at int64) map[int32]bool {
	if k := sort.Search(len(t.told), func(i int) bool { return t.told[i].at > at }); k > 0 {
		return t.told[k-1].all
	}
	return nil
}

func loadTruth(path string, n *netw.Network, l *events.Log) (*truth, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	rows, err := csv.NewReader(f).ReadAll()
	if err != nil {
		return nil, err
	}
	t := &truth{net: n, log: l, actual: make([][]int32, len(n.Trips))}
	for i := range n.Trips {
		t.actual[i] = make([]int32, len(n.Trips[i].Arr))
		for k := range t.actual[i] {
			t.actual[i][k] = unseen
		}
	}
	for _, r := range rows[1:] {
		if r[0] != n.Date {
			continue
		}
		id, ok := n.FindTrip(r[1], false)
		if !ok {
			continue
		}
		q, _ := strconv.Atoi(r[2])
		at, _ := strconv.ParseInt(r[3], 10, 64)
		tr := &n.Trips[id]
		k := sort.Search(len(tr.Seq), func(i int) bool { return tr.Seq[i] >= int32(q) })
		if k == len(tr.Seq) || tr.Seq[k] != int32(q) {
			continue
		}
		s := int32(at - n.Midnight)
		t.actual[id][k] = s
		t.order = append(t.order, seen{at, id, int32(k), s - tr.Arr[k]})
	}
	sort.Slice(t.order, func(a, b int) bool { return t.order[a].at < t.order[b].at })
	return t, nil
}

// view is what the live engine would have known at now, rebuilt from the event log by the same
// code that serves live requests.
func (t *truth) view(m *delay.Model, now int32, seed uint64) *delay.View {
	at := t.net.Midnight + int64(now)
	st, err := t.log.Replay(at)
	if err != nil {
		panic(err) // a corrupt log invalidates the whole test
	}
	return server.Observe(t.net, m, st.Buses(t.net, at), t.cancelled(at), now, seed)
}

func (t *truth) span() (int32, int32) {
	return int32(t.order[0].at - t.net.Midnight), int32(t.order[len(t.order)-1].at - t.net.Midnight)
}

// guess is one probability with its outcome. cluster groups guesses that share luck.
type guess struct {
	p       float64
	hit     bool
	cluster int32
}

type bin struct {
	Predicted float64 `json:"predicted"`
	Observed  float64 `json:"observed"`
	N         int     `json:"n"`
}

type calibration struct {
	Brier float64 `json:"brier"`
	ECE   float64 `json:"calibration_error"`
	Bins  []bin   `json:"bins,omitempty"`
}

func calibrate(g []guess) calibration {
	c := calibration{Bins: make([]bin, 10)}
	for _, x := range g {
		y := 0.0
		if x.hit {
			y = 1
		}
		c.Brier += (x.p - y) * (x.p - y)
		b := &c.Bins[min(9, int(x.p*10))]
		b.Predicted, b.Observed, b.N = b.Predicted+x.p, b.Observed+y, b.N+1
	}
	n := float64(len(g))
	c.Brier /= n
	for i := range c.Bins {
		b := &c.Bins[i]
		if b.N > 0 {
			b.Predicted, b.Observed = b.Predicted/float64(b.N), b.Observed/float64(b.N)
			c.ECE += float64(b.N) / n * math.Abs(b.Predicted-b.Observed)
		}
	}
	return c
}

// skill is the drop in Brier score from b to a, with a 95% range that resamples whole clusters.
func skill(a, b []guess) (float64, [2]float64) {
	by := map[int32][2]float64{}
	sq := func(g guess) float64 {
		if g.hit {
			return (1 - g.p) * (1 - g.p)
		}
		return g.p * g.p
	}
	var sa, sb float64
	for i := range a {
		x, y := sq(a[i]), sq(b[i])
		sa, sb = sa+x, sb+y
		c := by[a[i].cluster]
		by[a[i].cluster] = [2]float64{c[0] + x, c[1] + y}
	}
	ids := make([]int32, 0, len(by))
	for k := range by {
		ids = append(ids, k)
	}
	sort.Slice(ids, func(i, j int) bool { return ids[i] < ids[j] })
	r := rand.New(rand.NewSource(1))
	boot := make([]float64, 500)
	for i := range boot {
		var x, y float64
		for range ids {
			c := by[ids[r.Intn(len(ids))]]
			x, y = x+c[0], y+c[1]
		}
		boot[i] = 1 - x/y
	}
	sort.Float64s(boot)
	return 1 - sa/sb, [2]float64{boot[12], boot[487]}
}
