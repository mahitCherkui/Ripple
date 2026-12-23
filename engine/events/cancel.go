package events

import (
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

// Cancel names one run of a trip: the service day tells last night's run from tonight's.
type Cancel struct{ Trip, Date string }

// DecodeCancelled reads which trips a GTFS-realtime trip-updates message says will not run.
func DecodeCancelled(msg []byte) (map[Cancel]bool, error) {
	out := map[Cancel]bool{}
	err := fields(msg, func(num int, _ uint64, entity []byte) error {
		if num != 2 {
			return nil
		}
		return fields(entity, func(num int, _ uint64, update []byte) error {
			if num != 3 {
				return nil
			}
			return fields(update, func(num int, _ uint64, trip []byte) error {
				if num != 1 {
					return nil
				}
				var c Cancel
				relation := uint64(0)
				if err := fields(trip, func(num int, v uint64, raw []byte) error {
					switch num {
					case 1:
						c.Trip = string(raw)
					case 3:
						c.Date = string(raw)
					case 4:
						relation = v
					}
					return nil
				}); err != nil {
					return err
				}
				if relation == 3 || relation == 7 { // CANCELED, DELETED
					out[c] = true
				}
				return nil
			})
		})
	})
	return out, err
}

// ReadCancelled reads one recorded trip-updates snapshot.
func ReadCancelled(path string) (map[Cancel]bool, error) {
	msg, err := unzip(path)
	if err != nil {
		return nil, err
	}
	return DecodeCancelled(msg)
}

// SnapshotMs is when a recorded snapshot was fetched, from its name.
func SnapshotMs(path string) int64 {
	ms, _ := strconv.ParseInt(strings.TrimSuffix(filepath.Base(path), ".pb.gz"), 10, 64)
	return ms
}

// LatestTripUpdates is the newest recorded trip-updates snapshot, or "" if there is none.
func LatestTripUpdates(raw string) string {
	path := filepath.Join(raw, "trip_updates")
	for range 3 { // day, hour, file: names sort by time
		es, err := os.ReadDir(path)
		if err != nil {
			return ""
		}
		names := []string{}
		for _, e := range es {
			if e.IsDir() || strings.HasSuffix(e.Name(), ".pb.gz") {
				names = append(names, e.Name())
			}
		}
		if len(names) == 0 {
			return ""
		}
		sort.Strings(names)
		path = filepath.Join(path, names[len(names)-1])
	}
	return path
}
