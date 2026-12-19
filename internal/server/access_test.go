package server

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"
	"time"

	"github.com/telegramdesktop/tproxy-server/internal/config"
	"github.com/telegramdesktop/tproxy-server/internal/frame"
)

func TestAccessUsageAdmin(t *testing.T) {
	app, _ := newConfiguredTestServer(t, startEchoBackend(t), func(c *config.Config) {
		c.Profiles = append(c.Profiles, config.Profile{Name: "k01", Backend: c.Profiles[0].Backend, Capability: [32]byte{1}})
	})
	defer app.Shutdown()
	requestUsage := func(handler http.Handler, method string) *httptest.ResponseRecorder {
		rec := httptest.NewRecorder()
		handler.ServeHTTP(rec, httptest.NewRequest(method, "/access-usage", nil))
		return rec
	}
	if rec := requestUsage(app.Handler(), "GET"); rec.Code != 404 {
		t.Fatalf("public status: %d", rec.Code)
	}
	admin := app.AdminHandler()
	for _, method := range []string{"POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"} {
		rec := requestUsage(admin, method)
		if rec.Code != 405 || rec.Header().Get("Allow") != "GET" || rec.Header().Get("Cache-Control") != "no-store" {
			t.Fatalf("%s: %d %v", method, rec.Code, rec.Header())
		}
	}
	type row struct {
		ID       string `json:"id"`
		Enabled  bool   `json:"enabled"`
		Up       uint64 `json:"up"`
		Down     uint64 `json:"down"`
		Sessions int    `json:"sessions"`
	}
	var instance string
	check := func(want row) {
		t.Helper()
		rec := requestUsage(admin, "GET")
		if rec.Code != 200 || rec.Header().Get("Content-Type") != "application/json" || rec.Header().Get("Cache-Control") != "no-store" {
			t.Fatalf("GET: %d %v", rec.Code, rec.Header())
		}
		var result struct {
			Instance string `json:"instance"`
			Items    []row  `json:"items"`
		}
		raw := rec.Body.Bytes()
		if err := json.Unmarshal(raw, &result); err != nil {
			t.Fatal(err)
		}
		// Require exactly the allowlisted keys, even for zero values.
		canonical, _ := json.Marshal(result)
		if string(raw) != string(canonical)+"\n" {
			t.Fatal("unexpected usage fields")
		}
		id, err := hex.DecodeString(result.Instance)
		if err != nil || len(id) != 16 || (instance != "" && result.Instance != instance) {
			t.Fatal("invalid or changing process ID")
		}
		instance = result.Instance
		if len(result.Items) != 2 || result.Items[0] != (row{ID: "default", Enabled: true}) || result.Items[1] != want {
			t.Fatalf("usage: %+v", result.Items)
		}
	}
	want := row{ID: "k01", Enabled: true}
	check(want)
	// No access file: pre-existing non-default profiles still work.
	bootstrap, err := app.manager.IssueBootstrap(&app.config.Profiles[1], "192.0.2.1")
	if err != nil {
		t.Fatal(err)
	}
	created, err := app.manager.Create(bootstrap, "192.0.2.1", frame.Encode(frame.Hello, 0, []byte{1}))
	if err != nil {
		t.Fatal(err)
	}
	up := append(frame.Encode(frame.Open, 1, nil), frame.Encode(frame.Data, 1, []byte("echo"))...)
	for i := 0; i < 2; i++ {
		if _, err := created.Session.ProcessUp(1, up); err != nil {
			t.Fatal(err)
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	down, _, err := created.Session.Poll(ctx, 0)
	if err != nil || len(down) == 0 {
		t.Fatalf("downlink: %v", err)
	}
	want.Up, want.Down, want.Sessions = uint64(len(up)), uint64(len(down)), 1
	metrics := app.manager.Metrics()
	if metrics.BytesUp != want.Up || metrics.BytesDown != want.Down {
		t.Fatal("global counts disagree")
	}
	check(want)
	created.Session.Close()
	want.Sessions = 0
	check(want)
}

func TestAccessReadyDialsBackendOnce(t *testing.T) {
	l, err := net.ListenTCP("tcp", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	app, _ := newConfiguredTestServer(t, l.Addr().String(), func(c *config.Config) {
		c.Profiles = append(c.Profiles, config.Profile{Name: "k01", Backend: c.Profiles[0].Backend, Capability: [32]byte{1}})
	})
	defer app.Shutdown()
	rec := httptest.NewRecorder()
	app.AdminHandler().ServeHTTP(rec, httptest.NewRequest("GET", "/readyz", nil))
	if rec.Code != 200 {
		t.Fatalf("ready: %d", rec.Code)
	}
	if err := l.SetDeadline(time.Now().Add(time.Second)); err != nil {
		t.Fatal(err)
	}
	conn, err := l.Accept()
	if err != nil {
		t.Fatal(err)
	}
	conn.Close()
	if err := l.SetDeadline(time.Now().Add(50 * time.Millisecond)); err != nil {
		t.Fatal(err)
	}
	if extra, err := l.Accept(); err == nil {
		extra.Close()
		t.Fatal("duplicate backend probe")
	} else if !os.IsTimeout(err) {
		t.Fatal(err)
	}
}
