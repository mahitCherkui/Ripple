package server

import (
	"archive/zip"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"ripple/engine/delay"
	"ripple/engine/events"
	"ripple/engine/netw"
)

// A line of six stops with a bus every 20 minutes, 06:00 to 22:00, every day.
func feed(t *testing.T) string {
	var st, tr strings.Builder
	st.WriteString("trip_id,arrival_time,departure_time,stop_id,stop_sequence,timepoint\n")
	tr.WriteString("route_id,service_id,trip_id,trip_headsign,direction_id,block_id,shape_id\n")
	for m := 360; m < 1320; m += 20 {
		fmt.Fprintf(&tr, "10,all,t%d,North,0,b%d,s\n", m, m%60)
		for k := range 6 {
			x := fmt.Sprintf("%02d:%02d:00", (m+5*k)/60, (m+5*k)%60)
			fmt.Fprintf(&st, "t%d,%s,%s,%d,%d,1\n", m, x, x, k, k+1)
		}
	}
	stops, shape := "stop_id,stop_name,stop_lat,stop_lon\n", "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\n"
	for k := range 6 {
		stops += fmt.Sprintf("%d,Stop %d,%f,-97.74\n", k, k, 30.2+0.02*float64(k))
		shape += fmt.Sprintf("s,%f,-97.74,%d\n", 30.2+0.02*float64(k), k)
	}
	path := filepath.Join(t.TempDir(), "gtfs.zip")
	f, err := os.Create(path)
	if err != nil {
		t.Fatal(err)
	}
	z := zip.NewWriter(f)
	for name, text := range map[string]string{"stops.txt": stops, "shapes.txt": shape, "trips.txt": tr.String(), "stop_times.txt": st.String(),
		"routes.txt":         "route_id,route_short_name,route_long_name,route_type,route_color\n10,10,Main,3,004A97\n",
		"calendar.txt":       "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nall,1,1,1,1,1,1,1,20260101,20271231\n",
		"calendar_dates.txt": "service_id,date,exception_type\n"} {
		w, _ := z.Create(name)
		w.Write([]byte(text))
	}
	z.Close()
	f.Close()
	return path
}

func start(t *testing.T, now time.Time, seen ...events.Ping) http.Handler {
	l, err := events.OpenLog(filepath.Join(t.TempDir(), "events.log"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { l.Close() })
	if _, err := l.Append(seen); err != nil {
		t.Fatal(err)
	}
	flat := []float64{-20, 0, 20}
	m := &delay.Model{Levels: []float64{0.1, 0.5, 0.9}, Horizons: []float64{600}, Growth: [][][]float64{{flat}}, Start: [][]float64{flat}, StartUnknown: flat,
		Dyn: delay.Dynamics{TripRate: []float64{0, 0, 0}, HopNoise: flat, Tune: delay.Tuning{HopScale: 1, RateScale: 1, StartScale: 1}}}
	s := &Server{GTFS: feed(t), Raw: t.TempDir(), Data: t.TempDir(), Results: t.TempDir(), Loc: now.Location(), Model: m, Log: l, Clock: now.Unix}
	if err := s.Start(); err != nil {
		t.Fatal(err)
	}
	return s.Handler()
}

func call(t *testing.T, h http.Handler, path, body string) (int, map[string]any) {
	r := httptest.NewRequest("POST", path, strings.NewReader(body))
	r.Header.Set("Content-Type", "application/json")
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	out := map[string]any{}
	json.Unmarshal(w.Body.Bytes(), &out)
	return w.Code, out
}

const ends = `"from":{"lat":30.2,"lon":-97.74},"to":{"lat":30.3,"lon":-97.74}`

func TestPlansForTomorrowUseTheRealPresent(t *testing.T) {
	loc, err := time.LoadLocation("America/Chicago")
	if err != nil {
		t.Skip(err)
	}
	h := start(t, time.Date(2026, 12, 22, 23, 30, 0, 0, loc))
	nine := time.Date(2026, 12, 23, 9, 0, 0, 0, loc).Unix()
	code, out := call(t, h, "/v1/arrive-by", fmt.Sprintf(`{%s,"deadline":%d,"confidence":0.95}`, ends, nine))
	if code != 200 || out["reached"] != true {
		t.Fatalf("no way to arrive by 9 tomorrow: %d %v", code, out)
	}
	if lead := nine - int64(out["leave_by"].(float64)); lead < 25*60 || lead > 60*60 {
		t.Fatalf("leave %d s ahead of a 25-minute ride", lead)
	}
	code, out = call(t, h, "/v1/plan", fmt.Sprintf(`{%s,"depart":%d}`, ends, nine))
	if ps := out["plans"].([]any); code != 200 || len(ps) == 0 {
		t.Fatalf("no plan: %d %v", code, out)
	} else if got := ps[0].(map[string]any)["arrive"].(float64) - float64(nine); got > 40*60 {
		t.Fatalf("arrives %.0f s after leaving", got)
	}
}

func TestBadRequestsAreRefused(t *testing.T) {
	h := start(t, time.Date(2026, 12, 22, 12, 0, 0, 0, time.FixedZone("CST", -6*3600)))
	for _, c := range [][2]string{
		{"/v1/plan", `{`}, {"/v1/plan", `{}`}, {"/v1/plan", `{"from":{"lat":999,"lon":0},"to":{"lat":1,"lon":1}}`},
		{"/v1/arrive-by", `{` + ends + `,"deadline":1,"confidence":0.9}`},
		{"/v1/scenario", `{"events":[]}`}, {"/v1/scenario", `{"events":[{"kind":"nonsense"}]}`},
	} {
		if code, out := call(t, h, c[0], c[1]); code != 400 || out["error"] == nil {
			t.Errorf("%s %s: %d %v", c[0], c[1], code, out)
		}
	}
}

// CapMetro runs several services on one day and moves a bus between them mid-block.
func TestBlockCrossesServices(t *testing.T) {
	path := filepath.Join(t.TempDir(), "g.zip")
	f, _ := os.Create(path)
	z := zip.NewWriter(f)
	for name, text := range map[string]string{
		"stops.txt":          "stop_id,stop_name,stop_lat,stop_lon\na,A,30.2,-97.7\nb,B,30.3,-97.7\n",
		"routes.txt":         "route_id,route_short_name,route_long_name,route_type,route_color\n1,1,One,3,\n",
		"trips.txt":          "route_id,service_id,trip_id,block_id\n1,x,first,7\n1,y,second,7\n1,x,late,8\n",
		"stop_times.txt":     "trip_id,arrival_time,departure_time,stop_id,stop_sequence\nfirst,08:00:00,08:00:00,a,1\nfirst,08:30:00,08:30:00,b,2\nsecond,08:40:00,08:40:00,b,1\nsecond,09:10:00,09:10:00,a,2\nlate,23:20:00,23:20:00,a,1\nlate,23:55:00,23:55:00,b,2\n",
		"calendar_dates.txt": "service_id,date,exception_type\nx,20261101,1\ny,20261101,1\nx,20261102,1\n"} {
		w, _ := z.Create(name)
		w.Write([]byte(text))
	}
	z.Close()
	f.Close()
	loc, err := time.LoadLocation("America/Chicago")
	if err != nil {
		t.Skip(err)
	}
	n, err := netw.Load(path, "20261101", loc)
	if err != nil {
		t.Fatal(err)
	}
	a, _ := n.FindTrip("first", false)
	if b, _ := n.FindTrip("second", false); n.Trips[a].Next != b {
		t.Fatal("the same bus was not followed into its next trip")
	}
	// the clocks went back on the 1st, a 25-hour day: 23:55 is 5 minutes before midnight all the same
	if n, err = netw.Load(path, "20261102", loc); err != nil {
		t.Fatal(err)
	}
	id, ok := n.FindTrip("late", true)
	if !ok {
		t.Fatal("a bus still finishing yesterday's trip was dropped at midnight")
	}
	if got := n.Trips[id].End(); got != -300 {
		t.Fatalf("yesterday's 23:55 is at %d s today", got)
	}
}

func TestShortReachStaysShort(t *testing.T) {
	h := start(t, time.Date(2026, 12, 22, 12, 0, 0, 0, time.FixedZone("CST", -6*3600)))
	_, out := call(t, h, "/v1/reach", `{"from":{"lat":30.2,"lon":-97.74},"minutes":10}`)
	if a := out["area_km2"].(map[string]any); a["60"] != nil && a["60"] != a["10"] {
		t.Fatalf("asked for 10 minutes, got %v", a)
	}
}

// The leave-by time must carry the chance that is shown with it.
func TestLeaveByIsTheTimeThatWasTested(t *testing.T) {
	now := time.Date(2026, 12, 22, 7, 0, 0, 0, time.FixedZone("CST", -6*3600))
	h := start(t, now)
	_, out := call(t, h, "/v1/arrive-by", fmt.Sprintf(`{"from":{"lat":30.2,"lon":-97.74},"to":{"lat":30.3,"lon":-97.74},"deadline":%d,"confidence":0.9}`, now.Unix()+3*3600))
	curve, _ := out["curve"].([]any)
	if len(curve) == 0 || out["plan"] == nil {
		t.Fatalf("no plan: %v", out)
	}
	last := curve[len(curve)-1].(map[string]any)
	if out["leave_by"] != last["leave"] || out["plan"].(map[string]any)["on_time"] != last["on_time"] {
		t.Fatalf("advised %v, tested %v", out["leave_by"], last)
	}
}

func TestNowCanBeReplayed(t *testing.T) {
	now := time.Date(2026, 12, 22, 7, 0, 0, 0, time.FixedZone("CST", -6*3600))
	h := start(t, now, events.Ping{TS: now.Unix() - 8, Fetched: now.Unix() - 5, Vehicle: "1", Trip: "t420", StartDate: "20261222", Lat: 30.2, Lon: -97.74, Seq: 1})
	for at, want := range map[int64]int{now.Unix(): 200, now.Unix() + 60: 400, now.Unix() - 3600: 400} {
		w := httptest.NewRecorder()
		h.ServeHTTP(w, httptest.NewRequest("GET", fmt.Sprintf("/v1/replay?at=%d", at), nil))
		if w.Code != want {
			t.Fatalf("replay at now%+d: %d %s", at-now.Unix(), w.Code, w.Body)
		}
	}
}
