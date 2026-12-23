// ripple is the transit engine: event log, router, planner, digital twin and API in one binary.
//
//	ripple ingest             recorded snapshots -> event log
//	ripple backtest           score probabilities and plans against what buses really did
//	ripple serve              HTTP API and live stream
//	ripple bench              speed and scale measurements
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"runtime/pprof"
	"sort"
	"time"
	_ "time/tzdata"

	"ripple/engine/events"
	"ripple/engine/netw"
)

type world struct {
	data, gtfs, raw string
	loc             *time.Location
	fixed           bool // the timetable was named on the command line
}

func (w *world) net(date string) (*netw.Network, error) { return netw.Load(w.gtfs, date, w.loc) }

func (w *world) path(name string) string { return filepath.Join(w.data, name) }

func latest(raw string) (string, error) {
	z, _ := filepath.Glob(filepath.Join(raw, "gtfs_static", "*", "*", "*.zip"))
	if len(z) == 0 {
		return "", fmt.Errorf("no GTFS zip under %s; run the recorder", raw)
	}
	sort.Strings(z)
	return z[len(z)-1], nil
}

func save(path string, v any) error {
	b, err := json.MarshalIndent(v, "", " ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, append(b, '\n'), 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

func main() {
	log.SetFlags(log.Ltime)
	if len(os.Args) < 2 {
		log.Fatal("usage: ripple ingest|backtest|serve|bench [flags]")
	}
	cmds := map[string]func(*world, *flag.FlagSet, []string) error{
		"ingest": ingest, "backtest": backtest, "serve": serve, "bench": bench,
	}
	run, ok := cmds[os.Args[1]]
	if !ok {
		log.Fatalf("unknown command %q", os.Args[1])
	}
	w := &world{}
	fs := flag.NewFlagSet(os.Args[1], flag.ExitOnError)
	fs.StringVar(&w.data, "data", "data/engine", "engine data folder")
	fs.StringVar(&w.raw, "raw", "data/raw", "recorder folder")
	fs.StringVar(&w.gtfs, "gtfs", "", "GTFS zip (default: newest recorded)")
	var err error
	if w.loc, err = time.LoadLocation("America/Chicago"); err != nil {
		log.Fatal(err)
	}
	if f := os.Getenv("RIPPLE_CPUPROFILE"); f != "" {
		o, err := os.Create(f)
		if err != nil {
			log.Fatal(err)
		}
		pprof.StartCPUProfile(o)
		defer pprof.StopCPUProfile()
	}
	if err := run(w, fs, os.Args[2:]); err != nil {
		log.Fatal(err)
	}
}

// parse finishes flag parsing and fills in the newest feed.
func (w *world) parse(fs *flag.FlagSet, args []string) error {
	if err := fs.Parse(args); err != nil {
		return err
	}
	w.fixed = w.gtfs != ""
	if !w.fixed {
		var err error
		w.gtfs, err = latest(w.raw)
		return err
	}
	return nil
}

func ingest(w *world, fs *flag.FlagSet, args []string) error {
	if err := w.parse(fs, args); err != nil {
		return err
	}
	l, err := events.OpenLog(w.path("events.log"))
	if err != nil {
		return err
	}
	defer l.Close()
	t := time.Now()
	files, fresh, err := l.Ingest(w.raw)
	if err != nil {
		return err
	}
	s := time.Since(t).Seconds()
	log.Printf("%d snapshots, %d new events, %d repeats dropped, %d bad, %.1fs; log holds %d", files, len(fresh), l.Dup, l.Bad, s, l.Len())
	return nil
}
