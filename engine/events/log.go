package events

import (
	"bufio"
	"bytes"
	"compress/gzip"
	"encoding/binary"
	"errors"
	"fmt"
	"hash/crc32"
	"io"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
)

// One record is 56 bytes: crc32, fetched, ts, date, trip[20], vehicle[8], lat, lon, seq, status.
// Fixed size makes seeking a binary search, and the checksum finds a write cut short by a crash.
const recSize = 56

func encode(b *[recSize]byte, p *Ping) error {
	if len(p.Trip) > 20 || len(p.Vehicle) > 8 {
		return fmt.Errorf("id too long: trip %q vehicle %q", p.Trip, p.Vehicle)
	}
	*b = [recSize]byte{}
	le := binary.LittleEndian
	le.PutUint32(b[4:], uint32(p.Fetched))
	le.PutUint32(b[8:], uint32(p.TS))
	d, _ := strconv.Atoi(p.StartDate)
	le.PutUint32(b[12:], uint32(d))
	copy(b[16:36], p.Trip)
	copy(b[36:44], p.Vehicle)
	le.PutUint32(b[44:], math.Float32bits(p.Lat))
	le.PutUint32(b[48:], math.Float32bits(p.Lon))
	le.PutUint16(b[52:], uint16(p.Seq))
	b[54] = byte(p.Status)
	le.PutUint32(b[:], crc32.ChecksumIEEE(b[4:]))
	return nil
}

func decodeRec(b []byte) (Ping, bool) {
	le := binary.LittleEndian
	if le.Uint32(b) != crc32.ChecksumIEEE(b[4:recSize]) {
		return Ping{}, false
	}
	return Ping{
		Fetched: int64(le.Uint32(b[4:])), TS: int64(le.Uint32(b[8:])), StartDate: strconv.Itoa(int(le.Uint32(b[12:]))),
		Trip: string(bytes.TrimRight(b[16:36], "\x00")), Vehicle: string(bytes.TrimRight(b[36:44], "\x00")),
		Lat: math.Float32frombits(le.Uint32(b[44:])), Lon: math.Float32frombits(le.Uint32(b[48:])),
		Seq: int32(le.Uint16(b[52:])), Status: int8(b[54]),
	}, true
}

// Log is an append-only file ordered by fetch time. One writer, many readers.
type Log struct {
	mu   sync.RWMutex
	f    *os.File
	n    int64
	last map[string]int64 // newest report per vehicle, for dropping repeats
	seen int64            // newest snapshot ingested
	Dup  int64
	Bad  int64
	// Truncated is how many bytes a previous crash left half-written.
	Truncated int64
}

// OpenLog opens or creates the log, dropping a damaged tail.
func OpenLog(path string) (*Log, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return nil, err
	}
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE, 0o644)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		f.Close()
		return nil, fmt.Errorf("%s is being written by another process: %w", path, err)
	}
	st, err := f.Stat()
	if err != nil {
		return nil, err
	}
	l := &Log{f: f, n: st.Size() / recSize, last: map[string]int64{}}
	for l.n > 0 {
		if _, err := l.at(l.n - 1); err == nil {
			break
		}
		l.n--
	}
	if l.Truncated = st.Size() - l.n*recSize; l.Truncated > 0 {
		if err := f.Truncate(l.n * recSize); err != nil {
			return nil, err
		}
	}
	if l.n > 0 {
		p, err := l.at(l.n - 1)
		if err != nil {
			return nil, err
		}
		l.seen = p.Fetched - 1 // the last snapshot may have been cut short: read it again, repeats are dropped
		// repeats can only come from vehicles heard recently
		if err := l.Range(p.Fetched-3600, p.Fetched, func(p Ping) { l.last[p.Vehicle] = max(l.last[p.Vehicle], p.TS) }); err != nil {
			return nil, err
		}
	}
	return l, nil
}

// ReadLog opens the log for reading only. It is safe beside a running writer: whole records are
// used and a half-written tail is ignored, not cut.
func ReadLog(path string) (*Log, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	st, err := f.Stat()
	if err != nil {
		return nil, err
	}
	l := &Log{f: f, n: st.Size() / recSize}
	for l.n > 0 {
		if _, err := l.at(l.n - 1); err == nil {
			break
		}
		l.n--
	}
	return l, nil
}

func (l *Log) Close() error { return l.f.Close() }
func (l *Log) Len() int64   { l.mu.RLock(); defer l.mu.RUnlock(); return l.n }

func (l *Log) at(i int64) (Ping, error) {
	var b [recSize]byte
	if _, err := l.f.ReadAt(b[:], i*recSize); err != nil {
		return Ping{}, err
	}
	p, ok := decodeRec(b[:])
	if !ok {
		return Ping{}, fmt.Errorf("record %d is corrupt", i)
	}
	return p, nil
}

// Bounds are the first and last fetch times in the log.
func (l *Log) Bounds() (int64, int64) {
	l.mu.RLock()
	defer l.mu.RUnlock()
	if l.n == 0 {
		return 0, 0
	}
	a, e1 := l.at(0)
	b, e2 := l.at(l.n - 1)
	if e1 != nil || e2 != nil {
		return 0, 0
	}
	return a.Fetched, b.Fetched
}

// Append writes the pings that are new and returns them.
func (l *Log) Append(ps []Ping) ([]Ping, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	var buf bytes.Buffer
	fresh := ps[:0:0]
	newest := map[string]int64{}
	var rec [recSize]byte
	for i := range ps {
		p := &ps[i]
		if p.TS <= max(l.last[p.Vehicle], newest[p.Vehicle]) {
			l.Dup++
			continue
		}
		if err := encode(&rec, p); err != nil {
			l.Bad++
			continue
		}
		newest[p.Vehicle] = p.TS
		buf.Write(rec[:])
		fresh = append(fresh, *p)
	}
	if _, err := l.f.WriteAt(buf.Bytes(), l.n*recSize); err != nil {
		return nil, err
	}
	// only now: a failed write must be retried, not taken for a repeat
	for v, ts := range newest {
		l.last[v] = ts
	}
	l.n += int64(len(fresh))
	return fresh, nil
}

// Range calls fn for every ping fetched in [from, to], in order.
func (l *Log) Range(from, to int64, fn func(Ping)) error {
	l.mu.RLock()
	n := l.n
	l.mu.RUnlock()
	var fail error
	i := sort.Search(int(n), func(i int) bool {
		p, err := l.at(int64(i))
		if err != nil {
			fail = err
			return true
		}
		return p.Fetched >= from
	})
	if fail != nil {
		return fail
	}
	r := bufio.NewReaderSize(io.NewSectionReader(l.f, int64(i)*recSize, (n-int64(i))*recSize), 1<<18)
	var b [recSize]byte
	for {
		if _, err := io.ReadFull(r, b[:]); err != nil {
			if errors.Is(err, io.EOF) {
				return nil
			}
			return err
		}
		p, ok := decodeRec(b[:])
		if !ok {
			return errors.New("corrupt record inside the log")
		}
		if p.Fetched > to {
			return nil
		}
		fn(p)
	}
}

// Snapshots lists recorder files newer than afterMs, oldest first.
func Snapshots(raw string, afterMs int64) ([]string, error) {
	days, err := filepath.Glob(filepath.Join(raw, "vehicle_positions", "*", "*"))
	if err != nil {
		return nil, err
	}
	type f struct {
		ms   int64
		path string
	}
	var fs []f
	for _, d := range days {
		// a folder gains its last file no earlier than that file's own time
		if st, err := os.Stat(d); err == nil && st.ModTime().UnixMilli() < afterMs-60_000 {
			continue
		}
		es, err := os.ReadDir(d)
		if err != nil {
			return nil, err
		}
		for _, e := range es {
			if !strings.HasSuffix(e.Name(), ".pb.gz") {
				continue
			}
			if ms, err := strconv.ParseInt(strings.TrimSuffix(e.Name(), ".pb.gz"), 10, 64); err == nil && ms > afterMs {
				fs = append(fs, f{ms, filepath.Join(d, e.Name())})
			}
		}
	}
	sort.Slice(fs, func(a, b int) bool { return fs[a].ms < fs[b].ms })
	out := make([]string, len(fs))
	for i := range fs {
		out[i] = fs[i].path
	}
	return out, nil
}

func ReadSnapshot(path string) ([]Ping, error) {
	msg, err := unzip(path)
	if err != nil {
		return nil, err
	}
	return Decode(msg, SnapshotMs(path)/1000, nil)
}

func unzip(path string) ([]byte, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	z, err := gzip.NewReader(bytes.NewReader(b))
	if err != nil {
		return nil, err
	}
	return io.ReadAll(z)
}

// Ingest appends every snapshot the log has not seen. A snapshot that cannot be read is counted
// and skipped: one bad file must not stop the stream.
func (l *Log) Ingest(raw string) (files int, fresh []Ping, err error) {
	paths, err := Snapshots(raw, l.seen*1000+999)
	if err != nil {
		return 0, nil, err
	}
	for _, p := range paths {
		ps, err := ReadSnapshot(p)
		if err != nil {
			l.Bad++
			continue
		}
		new, err := l.Append(ps)
		if err != nil {
			return files, fresh, err
		}
		// from the name, so a snapshot without buses is not read again and again
		l.seen = max(l.seen, SnapshotMs(p)/1000)
		fresh = append(fresh, new...)
		files++
	}
	if len(fresh) > 0 {
		return files, fresh, l.f.Sync() // survives a power cut from here on
	}
	return files, fresh, nil
}
