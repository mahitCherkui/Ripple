// Package events turns recorded GTFS-realtime snapshots into an append-only, checksummed log of
// vehicle positions, and rebuilds the network's state at any moment from it.
package events

import (
	"encoding/binary"
	"errors"
	"math"
)

// Ping is one vehicle position.
type Ping struct {
	TS, Fetched int64 // unix seconds: when the bus reported, when we received it
	Vehicle     string
	Trip        string
	StartDate   string // service day of the trip, YYYYMMDD
	Lat, Lon    float32
	Seq         int32 // stop the bus is heading to or standing at
	Status      int8  // 0 arriving, 1 stopped at, 2 in transit to
}

var errWire = errors.New("malformed protobuf")

// fields walks one protobuf message. Only the wire format is needed to read the feed, which
// keeps the engine free of dependencies.
func fields(b []byte, fn func(num int, varint uint64, raw []byte) error) error {
	for len(b) > 0 {
		key, n := binary.Uvarint(b)
		if n <= 0 {
			return errWire
		}
		b = b[n:]
		num := int(key >> 3)
		var v uint64
		var raw []byte
		switch key & 7 {
		case 0:
			if v, n = binary.Uvarint(b); n <= 0 {
				return errWire
			}
			b = b[n:]
		case 1:
			if len(b) < 8 {
				return errWire
			}
			v, b = binary.LittleEndian.Uint64(b), b[8:]
		case 2:
			l, n := binary.Uvarint(b)
			if n <= 0 || l > uint64(len(b)-n) {
				return errWire
			}
			raw, b = b[n:n+int(l)], b[n+int(l):]
		case 5:
			if len(b) < 4 {
				return errWire
			}
			v, b = uint64(binary.LittleEndian.Uint32(b)), b[4:]
		default:
			return errWire
		}
		if err := fn(num, v, raw); err != nil {
			return err
		}
	}
	return nil
}

// Decode reads the vehicle positions in one GTFS-realtime FeedMessage.
func Decode(msg []byte, fetched int64, out []Ping) ([]Ping, error) {
	err := fields(msg, func(num int, _ uint64, entity []byte) error {
		if num != 2 {
			return nil
		}
		return fields(entity, func(num int, _ uint64, vp []byte) error {
			if num != 4 {
				return nil
			}
			p := Ping{Fetched: fetched, Status: 2}
			pos := false
			if err := fields(vp, func(num int, v uint64, raw []byte) error {
				switch num {
				case 1:
					return fields(raw, func(num int, _ uint64, raw []byte) error {
						switch num {
						case 1:
							p.Trip = string(raw)
						case 3:
							p.StartDate = string(raw)
						}
						return nil
					})
				case 2:
					pos = true
					return fields(raw, func(num int, v uint64, _ []byte) error {
						switch num {
						case 1:
							p.Lat = math.Float32frombits(uint32(v))
						case 2:
							p.Lon = math.Float32frombits(uint32(v))
						}
						return nil
					})
				case 3:
					p.Seq = int32(v)
				case 4:
					p.Status = int8(v)
				case 5:
					p.TS = int64(v)
				case 8:
					return fields(raw, func(num int, _ uint64, raw []byte) error {
						if num == 1 {
							p.Vehicle = string(raw)
						}
						return nil
					})
				}
				return nil
			}); err != nil {
				return err
			}
			if pos && p.Vehicle != "" && p.Trip != "" && p.TS > 0 && p.TS <= fetched+60 { // a clock ahead of ours would mute the bus
				out = append(out, p)
			}
			return nil
		})
	})
	return out, err
}
