package events

import (
	"compress/gzip"
	"encoding/binary"
	"math"
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

func field(num int, raw []byte) []byte {
	b := binary.AppendUvarint(nil, uint64(num<<3|2))
	return append(binary.AppendUvarint(b, uint64(len(raw))), raw...)
}
func varint(num int, v uint64) []byte {
	return binary.AppendUvarint(binary.AppendUvarint(nil, uint64(num<<3)), v)
}
func float(num int, v float32) []byte {
	return binary.LittleEndian.AppendUint32(binary.AppendUvarint(nil, uint64(num<<3|5)), math.Float32bits(v))
}
func cat(bs ...[]byte) (o []byte) {
	for _, b := range bs {
		o = append(o, b...)
	}
	return
}

func feed() []byte {
	vp := cat(field(1, cat(field(1, []byte("T1")), field(3, []byte("20261222")))),
		field(2, cat(float(1, 30.25), float(2, -97.75))), varint(3, 7), varint(4, 1), varint(5, 1000), field(8, field(1, []byte("V9"))))
	return cat(field(1, field(1, []byte("2.0"))), field(2, cat(field(1, []byte("e")), field(4, vp))))
}

func TestDecode(t *testing.T) {
	got, err := Decode(feed(), 1003, nil)
	want := []Ping{{TS: 1000, Fetched: 1003, Vehicle: "V9", Trip: "T1", StartDate: "20261222", Lat: 30.25, Lon: -97.75, Seq: 7, Status: 1}}
	if err != nil || !reflect.DeepEqual(got, want) {
		t.Fatalf("%v %+v", err, got)
	}
	m := feed()
	for i := range m { // no truncation may panic
		Decode(m[:i], 0, nil)
	}
}

func FuzzDecode(f *testing.F) {
	f.Add(feed())
	f.Fuzz(func(t *testing.T, b []byte) { Decode(b, 0, nil) })
}

func ping(v string, ts int64) Ping {
	return Ping{TS: ts, Fetched: ts + 2, Vehicle: v, Trip: "T", StartDate: "20261222", Lat: 1, Lon: 2, Seq: 3}
}

func TestCrashRecovery(t *testing.T) {
	path := filepath.Join(t.TempDir(), "log")
	l, err := OpenLog(path)
	if err != nil {
		t.Fatal(err)
	}
	fresh, _ := l.Append([]Ping{ping("a", 10), ping("b", 11), ping("a", 10)})
	if len(fresh) != 2 || l.Dup != 1 {
		t.Fatal("repeat not dropped")
	}
	l.Append([]Ping{ping("a", 20)})
	if _, err := OpenLog(path); err == nil {
		t.Fatal("two writers on one log")
	}
	if r, err := ReadLog(path); err != nil || r.Len() != 3 {
		t.Fatal("a reader must work beside the writer", err)
	}
	l.Close()
	// a crash in the middle of the last write
	st, _ := os.Stat(path)
	os.Truncate(path, st.Size()-9)
	l, err = OpenLog(path)
	if err != nil || l.Len() != 2 || l.Truncated == 0 {
		t.Fatalf("%v len %d truncated %d", err, l.Len(), l.Truncated)
	}
	if fresh, _ = l.Append([]Ping{ping("a", 20), ping("b", 11)}); len(fresh) != 1 {
		t.Fatal("the lost record must be accepted again and the kept one refused")
	}
	s, err := l.Replay(12) // before the last fetch
	if err != nil || len(s) != 1 || s["a"].TS != 10 {
		t.Fatalf("replay saw the future: %+v %v", s, err)
	}
}

// Several buses come in one write. If only the first survives a crash, the rest must be read again.
func TestTornSnapshotIsReadAgain(t *testing.T) {
	dir := t.TempDir()
	raw := filepath.Join(dir, "vehicle_positions", "2026-12-22", "10")
	os.MkdirAll(raw, 0o755)
	bus := func(id string) []byte {
		return field(2, cat(field(1, []byte("e")), field(4, cat(field(1, cat(field(1, []byte("T1")), field(3, []byte("20261222")))),
			field(2, cat(float(1, 30.25), float(2, -97.75))), varint(5, 1000), field(8, field(1, []byte(id)))))))
	}
	f, _ := os.Create(filepath.Join(raw, "1003000.pb.gz"))
	z := gzip.NewWriter(f)
	z.Write(cat(bus("a"), bus("b"), bus("c")))
	z.Close()
	f.Close()
	path := filepath.Join(dir, "log")
	l, _ := OpenLog(path)
	if _, fresh, err := l.Ingest(dir); err != nil || len(fresh) != 3 {
		t.Fatalf("%v, %d buses", err, len(fresh))
	}
	l.Close()
	os.Truncate(path, recSize+20)
	l, err := OpenLog(path)
	if err != nil {
		t.Fatal(err)
	}
	if _, fresh, err := l.Ingest(dir); err != nil || len(fresh) != 2 || l.Len() != 3 {
		t.Fatalf("%v, %d buses read again, %d stored", err, len(fresh), l.Len())
	}
	l.f.Close() // the disk fails
	if _, err := l.Append([]Ping{ping("d", 2000)}); err == nil {
		t.Fatal("a failed write went unnoticed")
	}
	if l.last["d"] != 0 {
		t.Fatal("a ping that was never stored would be dropped as a repeat")
	}
}

func TestClockAheadIsRefused(t *testing.T) {
	if got, _ := Decode(feed(), 900, nil); len(got) != 0 { // reported at 1000
		t.Fatal("accepted a report from the future")
	}
}

func TestCancelledTripsAreRead(t *testing.T) {
	update := func(trip string, relation uint64) []byte {
		return field(2, cat(field(1, []byte("e")), field(3, field(1, cat(field(1, []byte(trip)), field(3, []byte("20261222")), varint(4, relation))))))
	}
	got, err := DecodeCancelled(cat(update("runs", 0), update("cut", 3)))
	if want := (map[Cancel]bool{{"cut", "20261222"}: true}); err != nil || !reflect.DeepEqual(got, want) {
		t.Fatalf("%v %v", got, err)
	}
}

func TestSnapshotWithoutBusesIsReadOnce(t *testing.T) {
	dir := t.TempDir()
	raw := filepath.Join(dir, "vehicle_positions", "2026-12-22", "10")
	os.MkdirAll(raw, 0o755)
	f, _ := os.Create(filepath.Join(raw, "1003000.pb.gz"))
	gzip.NewWriter(f).Close()
	f.Close()
	l, _ := OpenLog(filepath.Join(dir, "log"))
	defer l.Close()
	l.Ingest(dir)
	if n, _, err := l.Ingest(dir); n != 0 || err != nil {
		t.Fatalf("read %d snapshots again, %v", n, err)
	}
}
