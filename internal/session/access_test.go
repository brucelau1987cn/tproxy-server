package session

import (
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/telegramdesktop/tproxy-server/internal/config"
	"github.com/telegramdesktop/tproxy-server/internal/frame"
)

func accessConfig(path string) config.Config {
	c := testConfig("127.0.0.1:1")
	c.AccessFile = &path
	for i, name := range []string{"k01", "k15"} {
		c.Profiles = append(c.Profiles, config.Profile{Name: name, Backend: c.Profiles[0].Backend, Capability: [32]byte{byte(i + 1)}})
	}
	return c
}

func writeAccess(t *testing.T, path, text string) {
	t.Helper()
	if err := os.WriteFile(path+".new", []byte(text), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(path+".new", path); err != nil {
		t.Fatal(err)
	}
}

func TestAccessStartupAndPoll(t *testing.T) {
	path := filepath.Join(t.TempDir(), "active")
	c := accessConfig(path)
	c.Limits.MaxBootstrapsPerIP = 1
	writeAccess(t, path, "k01\n")
	m := NewManager(c, [32]byte{1})
	defer m.Shutdown()
	issue := func(i int) string {
		t.Helper()
		token, err := m.IssueBootstrap(&c.Profiles[i], "192.0.2.2")
		if err != nil {
			t.Fatal(err)
		}
		return token
	}
	hello := frame.Encode(frame.Hello, 0, []byte{1})
	create := func(token string) CreateResult {
		t.Helper()
		s, err := m.Create(token, "192.0.2.2", hello)
		if err != nil {
			t.Fatal(err)
		}
		return s
	}
	deny := func(i int) {
		t.Helper()
		if token, err := m.IssueBootstrap(&c.Profiles[i], "192.0.2.3"); token != "" || err != ErrAuthentication {
			t.Fatalf("disabled profile %d: %v", i, err)
		}
	}
	deny(2)
	legacy := create(issue(0))
	used := issue(1)
	live := create(used)
	live.Session.onUp(17)
	live.Session.onDown(32)
	pending := issue(1)
	writeAccess(t, path, "k01\ndefault\n") // one bad line invalidates the entire file
	select {
	case <-live.Session.done:
	case <-time.After(2 * time.Second):
		t.Fatal("revoked session not closed")
	}
	deny(1)
	deny(2)
	if _, err := m.Get(live.Token); err != ErrAuthentication {
		t.Fatal("revoked token is live")
	}
	if s, err := m.Get(legacy.Token); err != nil || s != legacy.Session {
		t.Fatal("default session affected")
	}
	if m.HasBootstrap(pending) || m.HasBootstrap(used) {
		t.Fatal("bootstrap survived disable")
	}
	if got := m.AccessUsage().Items[1]; got.Enabled || got.Sessions != 0 || got.Up != 17 || got.Down != 32 {
		t.Fatalf("disabled usage: %+v", got)
	}
	// The pending per-IP reservation must have been returned.
	create(issue(0))
	writeAccess(t, path, "k15\nk01")
	waitFor(t, func() bool { return m.AccessUsage().Items[1].Enabled })
	for _, token := range []string{used, pending} {
		if _, err := m.Create(token, "192.0.2.2", hello); err != ErrAuthentication {
			t.Fatal("old bootstrap revived")
		}
	}
	create(issue(1))
	create(issue(2))
	if got := m.AccessUsage().Items[1]; !got.Enabled || got.Sessions != 1 || got.Up != 17 || got.Down != 32 {
		t.Fatalf("re-enabled usage: %+v", got)
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool { return !m.AccessUsage().Items[1].Enabled })
	deny(1)
	deny(2)
	create(issue(0))
}

func TestAccessFileStrict(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "active")
	check := func(path string, count int) {
		t.Helper()
		ids := readAccessFile(path)
		if len(ids) != count || (count > 0 && !ids["k01"]) {
			t.Fatalf("expected %d entries, got %v", count, ids)
		}
	}
	check(path, 0)
	for _, text := range []string{"", "\n", "k01\n\n", " k01", "k01 ", "k01\r\n", "k01\n#", "k01\nk1", "k01\nK02", "k01\nk00", "k01\nk16", "k01\nk1a", "k01\nk0２", "k01\n\x00", "k01\nk01", "k01\ndefault", "k01\nk02\n\nk03", strings.Repeat("k01\n", 1024)} {
		writeAccess(t, path, text)
		check(path, 0)
	}
	for _, text := range []string{"k01", "k01\n"} {
		writeAccess(t, path, text)
		check(path, 1)
	}
	all := "k01\nk02\nk03\nk04\nk05\nk06\nk07\nk08\nk09\nk10\nk11\nk12\nk13\nk14\nk15\n"
	writeAccess(t, path, all)
	check(path, 15)
	writeAccess(t, path, all+"X")
	check(path, 0)
	writeAccess(t, path, "k01")
	link := filepath.Join(dir, "link")
	if err := os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	check(link, 0)
	parent := filepath.Join(dir, "parent")
	if err := os.Symlink(dir, parent); err != nil {
		t.Fatal(err)
	}
	check(filepath.Join(parent, "active"), 0)
	if err := os.Chmod(path, 0000); err != nil {
		t.Fatal(err)
	}
	check(path, 0) // also reject unreadable mode when testing as root
	check(dir, 0)
	fifo := filepath.Join(dir, "fifo")
	if err := syscall.Mkfifo(fifo, 0600); err != nil {
		t.Fatal(err)
	}
	check(fifo, 0)
}

func TestAccessDisableDuringAdmission(t *testing.T) {
	c := accessConfig("")
	c.AccessFile = nil // drive updates synchronously instead of racing the timer
	m := NewManager(c, [32]byte{1})
	defer m.Shutdown()
	const ip = "192.0.2.4"
	p := &c.Profiles[1]
	hello := frame.Encode(frame.Hello, 0, []byte{1})
	boot, err := m.IssueBootstrap(p, ip)
	if err != nil {
		t.Fatal(err)
	}
	live, err := m.Create(boot, ip, hello)
	if err != nil {
		t.Fatal(err)
	}
	// Hold session.mu so Close must block, including a real budget refund
	// that reacquires Manager.mu. Admission must already be shut off.
	s := live.Session
	s.mu.Lock()
	locked := true
	defer func() {
		if locked {
			s.mu.Unlock()
		}
	}()
	if !s.queueFrameLocked(frame.Data, 1, []byte("data")) {
		t.Fatal("queue failed")
	}
	start := make(chan struct{})
	done := make(chan struct{})
	var wg sync.WaitGroup
	for i := 0; i < 32; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			<-start
			token, err := m.IssueBootstrap(p, ip)
			if err == nil {
				_, err = m.Create(token, ip, hello)
			}
			if err != nil && err != ErrAuthentication {
				t.Error(err)
			}
			m.AccessUsage()
		}()
	}
	go func() { <-start; m.applyAccess(nil); close(done) }()
	close(start)
	waitFor(t, func() bool { return !m.AccessUsage().Items[1].Enabled })
	wg.Wait()
	if _, err := m.Get(live.Token); err != ErrAuthentication {
		t.Error("session still accessible during close")
	}
	if _, err := m.IssueBootstrap(p, ip); err != ErrAuthentication {
		t.Error("issuance during close")
	}
	if _, err := m.Create(boot, ip, hello); err != ErrAuthentication {
		t.Error("idempotent create during close")
	}
	if m.acquireStream(p) {
		t.Error("new stream during close")
	}
	s.mu.Unlock()
	locked = false
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("disable stuck returning pending budget")
	}
	if got := m.Capacity(); got != (Capacity{}) {
		t.Fatalf("capacity leak: %+v", got)
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if len(m.bootstraps)+len(m.bootstrapsPerIP)+len(m.sessionsPerProfile)+len(m.sessionsPerIP) != 0 {
		t.Fatal("admission leaked across revoke")
	}
}
