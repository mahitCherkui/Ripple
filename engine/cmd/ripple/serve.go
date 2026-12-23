package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"ripple/engine/delay"
	"ripple/engine/events"
	"ripple/engine/server"
)

func (w *world) model(name string) (*delay.Model, error) {
	m, err := delay.Load(w.path(name))
	if err != nil {
		return nil, err
	}
	if b, err := os.ReadFile(w.path("twin_tuning.json")); err == nil {
		if err := json.Unmarshal(b, &m.Dyn.Tune); err != nil {
			return nil, err
		}
	}
	return m, nil
}

func (w *world) server(logName string) (*server.Server, error) {
	m, err := w.model("delay_model.json")
	if err != nil {
		return nil, err
	}
	l, err := events.OpenLog(w.path(logName))
	if err != nil {
		return nil, err
	}
	s := &server.Server{GTFS: w.gtfs, Raw: w.raw, Data: w.data, Results: "docs/results", Loc: w.loc, Model: m, Log: l}
	return s, nil
}

func serve(w *world, fs *flag.FlagSet, args []string) error {
	addr := fs.String("addr", "127.0.0.1:8090", "address to listen on")
	origins := fs.String("origins", "http://localhost:3000,http://127.0.0.1:3000", "websites allowed to call the API")
	if err := w.parse(fs, args); err != nil {
		return err
	}
	s, err := w.server("events.log")
	if err != nil {
		return err
	}
	defer s.Log.Close()
	s.Origins = map[string]bool{}
	for _, o := range strings.Split(*origins, ",") {
		s.Origins[o] = true
	}
	t := time.Now()
	if err := s.Start(); err != nil {
		return err
	}
	s.Newest = w.newest()
	stop, ran := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(ran)
		s.Run(2*time.Second, stop)
	}()
	open, hangUp := context.WithCancel(context.Background())
	defer hangUp()
	h := &http.Server{BaseContext: func(net.Listener) context.Context { return open },
		Addr: *addr, Handler: s.Handler(), ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second, IdleTimeout: 60 * time.Second}
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt, syscall.SIGTERM)
	done := make(chan struct{})
	go func() {
		defer close(done)
		<-sig
		close(stop)
		hangUp() // ends the live streams, which would otherwise never finish
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		h.Shutdown(ctx)
	}()
	log.Printf("ready in %.1fs on http://%s", time.Since(t).Seconds(), *addr)
	if err := h.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	<-done // requests are finished
	<-ran  // and so is the last write to the log
	return nil
}

// newest looks for a timetable or delay model newer than the ones in use.
func (w *world) newest() func(string, *delay.Model) (string, *delay.Model, error) {
	stamp := func() time.Time {
		st, err := os.Stat(w.path("delay_model.json"))
		if err != nil {
			return time.Time{}
		}
		return st.ModTime()
	}
	seen, have := stamp(), (*delay.Model)(nil)
	return func(gtfs string, m *delay.Model) (string, *delay.Model, error) {
		if !w.fixed {
			z, err := latest(w.raw)
			if err != nil {
				return "", nil, err
			}
			gtfs = z
		}
		if t := stamp(); t.After(seen) {
			x, err := w.model("delay_model.json")
			if err != nil {
				return "", nil, err
			}
			have, seen = x, t
		}
		if have != nil {
			m = have // offered until it is in use, even if the timetable beside it fails
		}
		return gtfs, m, nil
	}
}
