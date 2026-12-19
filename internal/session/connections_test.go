package session

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"runtime"
	"sync"
	"testing"
	"time"

	"github.com/telegramdesktop/tproxy-server/internal/config"
	"github.com/telegramdesktop/tproxy-server/internal/frame"
)

func TestConnectionsGeneratedAtIncludesActivityDuringSnapshot(t *testing.T) {
	cfg := testConfig("127.0.0.1:1")
	first := newSession(sessionOptions{profile: &cfg.Profiles[0]})
	second := newSession(sessionOptions{profile: &cfg.Profiles[0]})
	defer first.Close()
	defer second.Close()
	m := &Manager{sessions: map[[32]byte]*Session{{1}: first, {2}: second}}
	// The newer session is inspected first. Hold both locks to force the
	// snapshot to wait before observing activity that happens after it starts.
	second.mu.Lock()
	first.mu.Lock()
	done := make(chan Connections, 1)
	go func() { done <- m.Connections() }()
	// Synchronize on the real blocked snapshot rather than depending on a
	// scheduler delay. No test-only hook or production clock is needed.
	blocked := false
	deadline := time.Now().Add(time.Second)
	for time.Now().Before(deadline) {
		stack := make([]byte, 1<<20)
		n := runtime.Stack(stack, true)
		for _, goroutine := range bytes.Split(stack[:n], []byte("\n\n")) {
			if bytes.Contains(goroutine, []byte("(*Manager).Connections(")) && bytes.Contains(goroutine, []byte("[sync.Mutex.Lock]")) {
				blocked = true
				break
			}
		}
		if blocked {
			break
		}
		runtime.Gosched()
	}
	if !blocked {
		first.mu.Unlock()
		second.mu.Unlock()
		<-done
		t.Fatal("snapshot did not block on the session lock")
	}
	// Activity is a real wall-clock timestamp, never a fabricated future time.
	first.lastActivity = time.Now()
	updatedAt := unixSeconds(first.lastActivity)
	first.mu.Unlock()
	second.mu.Unlock()
	got := <-done
	if len(got.Sessions) != 2 {
		t.Fatalf("unexpected records: %+v", got)
	}
	foundUpdated := false
	for _, row := range got.Sessions {
		if row.ID == first.observationID && row.LastActivityAt == updatedAt {
			foundUpdated = true
		}
		if row.LastActivityAt > got.GeneratedAt {
			t.Fatalf("session activity %.9f exceeds generated_at %.9f", row.LastActivityAt, got.GeneratedAt)
		}
	}
	if !foundUpdated {
		t.Fatal("snapshot failed to observe concurrent activity")
	}
}

func TestConnectionsSortsSerializedTimestampTiesByID(t *testing.T) {
	cfg := testConfig("127.0.0.1:1")
	first := newSession(sessionOptions{profile: &cfg.Profiles[0]})
	second := newSession(sessionOptions{profile: &cfg.Profiles[0]})
	defer first.Close()
	defer second.Close()
	// Unix float seconds cannot represent nanosecond distinctions at today's
	// epoch. Ties in the public timestamp must use the public ID, not hidden ns.
	stamp := time.Unix(1800000000, 0)
	first.createdAt, second.createdAt = stamp, stamp.Add(time.Nanosecond)
	first.observationID, second.observationID = "00000000000000000000000000000001", "ffffffffffffffffffffffffffffffff"
	m := &Manager{sessions: map[[32]byte]*Session{{1}: first, {2}: second}}
	got := m.Connections()
	if got.Sessions[0].CreatedAt != got.Sessions[1].CreatedAt || got.Sessions[0].ID != first.observationID {
		t.Fatalf("float timestamp tie not ordered by ID: %+v", got.Sessions)
	}
}

func TestConnectionsConcurrentTrafficCleanup(t *testing.T) {
	cfg := testConfig("127.0.0.1:1")
	cfg.Limits.NewSessionsBurst = 1000
	cfg.Limits.NewBootstrapsBurst = 1000
	cfg.Limits.MaxSessionsPerIP = 1000
	cfg.Limits.MaxSessionsGlobal = 1000 // cleanup callbacks may lag behind creation
	m := NewManager(cfg, [32]byte{1})
	defer m.Shutdown()
	var wg sync.WaitGroup
	start := make(chan struct{})
	for worker := 0; worker < 4; worker++ {
		wg.Add(1)
		go func(worker int) {
			defer wg.Done()
			<-start
			for i := 0; i < 40; i++ {
				bootstrap, err := m.IssueBootstrap(&cfg.Profiles[0], fmt.Sprintf("198.51.100.%d", worker+1))
				if err != nil {
					t.Error(err)
					return
				}
				created, err := m.Create(bootstrap, "198.51.100.1", frame.Encode(frame.Hello, 0, []byte{1}))
				if err != nil {
					t.Error(err)
					return
				}
				_, err = created.Session.ProcessUp(1, frame.Encode(frame.Pong, 0, nil))
				if err != nil {
					t.Error(err)
					return
				}
				_ = m.Connections()
				created.Session.Close()
				m.mu.Lock()
				m.removeExpiredBootstrapsLocked(time.Now())
				m.mu.Unlock()
			}
		}(worker)
	}
	for reader := 0; reader < 4; reader++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			<-start
			for i := 0; i < 200; i++ {
				got := m.Connections()
				if len(got.Sessions) > 500 || got.Total < len(got.Sessions) || got.Truncated != (got.Total > len(got.Sessions)) {
					t.Error("invalid concurrent snapshot bounds")
				}
			}
		}()
	}
	close(start)
	done := make(chan struct{})
	go func() { wg.Wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("snapshot/cleanup/traffic deadlock")
	}
	waitFor(t, func() bool { return m.Capacity().Sessions == 0 })
	if got := m.Connections(); got.Total != 0 || len(got.Sessions) != 0 || got.Truncated {
		t.Fatalf("cleanup left live records: %+v", got)
	}
}

func TestConnectionsReleasesManagerBeforeSessionLock(t *testing.T) {
	m, _, s := testSession(t)
	defer m.Shutdown()
	s.mu.Lock()
	done := make(chan struct{})
	go func() { _ = m.Connections(); close(done) }()
	// The snapshot is deliberately blocked on session.mu. Other manager work
	// must still proceed, as it must for a session's budget callback.
	time.Sleep(10 * time.Millisecond)
	if !m.mu.TryLock() {
		s.mu.Unlock()
		<-done
		t.Fatal("snapshot holds manager mutex while waiting for session mutex")
	}
	m.mu.Unlock()
	s.mu.Unlock()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("snapshot stuck")
	}
}

func TestConnectionsBoundedStableOrder(t *testing.T) {
	// An isolated in-memory manager avoids admission rate limits while testing
	// snapshot bounds; every session still uses the real constructor.
	cfg := testConfig("127.0.0.1:1")
	m := &Manager{sessions: make(map[[sha256.Size]byte]*Session)}
	now := time.Now()
	var all []*Session
	for i := 0; i < 503; i++ {
		s := newSession(sessionOptions{profile: &cfg.Profiles[0], limits: cfg.Limits, timeouts: cfg.Timeouts})
		s.createdAt = now.Add(time.Duration(i/2) * time.Second)
		var key [32]byte
		binary.LittleEndian.PutUint64(key[:], uint64(i))
		m.sessions[key] = s
		all = append(all, s)
	}
	// A closed pointer can remain in the manager until asynchronous cleanup.
	all[502].Close()
	first := m.Connections()
	second := m.Connections()
	if first.Total != 502 || !first.Truncated || len(first.Sessions) != 500 {
		t.Fatalf("dishonest bound: total=%d truncated=%v rows=%d", first.Total, first.Truncated, len(first.Sessions))
	}
	ids := make(map[string]bool)
	for i, row := range first.Sessions {
		if ids[row.ID] || row.ID == all[502].observationID {
			t.Fatal("duplicate or closed session visible")
		}
		ids[row.ID] = true
		if row.ID != second.Sessions[i].ID {
			t.Fatal("unstable ordering")
		}
		if i > 0 {
			prev := first.Sessions[i-1]
			if prev.CreatedAt < row.CreatedAt || (prev.CreatedAt == row.CreatedAt && prev.ID > row.ID) {
				t.Fatal("order must be creation descending, ID ascending")
			}
		}
	}
	for _, s := range all[3:] {
		s.Close()
	}
	final := m.Connections()
	if final.Total != 3 || final.Truncated || len(final.Sessions) != 3 {
		t.Fatalf("closed sessions counted: %+v", final)
	}
	for _, s := range all {
		s.Close()
	}
}

func TestConnectionsTracksRealCarrierTraffic(t *testing.T) {
	for _, carrier := range []config.CarrierMode{config.CarrierHTTPS, config.CarrierHTTPSLanes, config.CarrierWebSocket, config.CarrierWebSocketLanes} {
		t.Run(string(carrier), func(t *testing.T) {
			listener, err := net.Listen("tcp", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			defer listener.Close()
			go func() {
				conn, err := listener.Accept()
				if err == nil {
					defer conn.Close()
					_, _ = io.Copy(conn, conn)
				}
			}()
			cfg := testConfig(listener.Addr().String())
			cfg.Profiles[0].CarrierMode = carrier
			m := NewManager(cfg, [32]byte{1})
			defer m.Shutdown()
			bootstrap, err := m.IssueBootstrap(&cfg.Profiles[0], "198.51.100.77")
			if err != nil {
				t.Fatal(err)
			}
			created, err := m.Create(bootstrap, "198.51.100.77", frame.Encode(frame.Hello, 0, []byte{1}))
			if err != nil {
				t.Fatal(err)
			}
			s := created.Session
			initial := m.Connections().Sessions[0]
			time.Sleep(time.Millisecond)
			payload := []byte("actual relay payload")
			up := append(frame.Encode(frame.Open, 1, nil), frame.Encode(frame.Data, 1, payload)...)
			lanes := carrier == config.CarrierHTTPSLanes || carrier == config.CarrierWebSocketLanes
			if lanes {
				_, err = s.ProcessUpLane(1, 1, up)
			} else {
				_, err = s.ProcessUp(1, up)
			}
			if err != nil {
				t.Fatal(err)
			}
			ctx, cancel := context.WithTimeout(context.Background(), time.Second)
			defer cancel()
			var cursor uint64
			var downBytes uint64
			var echoed []byte
			for !bytes.Equal(echoed, payload) {
				var body []byte
				if lanes {
					body, cursor, _, err = s.PollLane(ctx, 1, cursor)
				} else {
					body, cursor, err = s.Poll(ctx, cursor)
				}
				if err != nil {
					t.Fatal(err)
				}
				downBytes += uint64(len(body))
				frames, err := frame.ParseAll(body, frame.MaxPayload)
				if err != nil {
					t.Fatal(err)
				}
				for _, f := range frames {
					if f.Type == frame.Data {
						echoed = append(echoed, f.Payload...)
					}
				}
			}
			got := m.Connections().Sessions[0]
			metrics := m.Metrics()
			if got.BytesUp != uint64(len(up)) || got.BytesDown != downBytes || got.BytesUp != metrics.BytesUp || got.BytesDown != metrics.BytesDown {
				t.Fatalf("session bytes up/down=%d/%d; metrics=%d/%d; expected=%d/%d", got.BytesUp, got.BytesDown, metrics.BytesUp, metrics.BytesDown, len(up), downBytes)
			}
			if got.Streams != 1 || got.PendingBytes <= 0 || got.LastActivityAt <= initial.LastActivityAt || got.CreatedAt != initial.CreatedAt || got.ID != initial.ID {
				t.Fatalf("incorrect live session state: initial=%+v now=%+v", initial, got)
			}
			if _, err := m.Get(got.ID); err == nil {
				t.Fatal("observation ID authenticated as a token")
			}
			last := s.LastActivity()
			time.Sleep(time.Millisecond)
			again := m.Connections().Sessions[0]
			if again.LastActivityAt != got.LastActivityAt || s.LastActivity() != last {
				t.Fatal("snapshot changes actual activity")
			}
			if lanes {
				_, err = s.ProcessUpLane(1, 1, up)
			} else {
				_, err = s.ProcessUp(1, up)
			}
			if err != nil {
				t.Fatal(err)
			}
			if m.Connections().Sessions[0].BytesUp != got.BytesUp {
				t.Fatal("uplink retry double counted")
			}
		})
	}
}
