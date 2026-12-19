package server

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"github.com/telegramdesktop/tproxy-server/internal/config"
	"github.com/telegramdesktop/tproxy-server/internal/frame"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestConnectionsLiveHandshakeContract(t *testing.T) {
	application, _ := newTestServer(t, "127.0.0.1:1")
	defer application.Shutdown()
	hosted := httptest.NewServer(application.Handler())
	defer hosted.Close()
	secret, _ := hex.DecodeString("000102030405060708090a0b0c0d0e0f")
	capability := config.CapabilityString(config.DeriveCapability(testHost, "", secret))
	bridge := perform(t, hosted.Client(), request(t, http.MethodGet, hosted.URL+"/?bridge="+capability, nil, ""))
	bridgeBody := readResponse(t, bridge)
	const marker = `bootstrap="`
	_, tail, ok := strings.Cut(string(bridgeBody), marker)
	if !ok {
		t.Fatal("real bridge handshake missing bootstrap")
	}
	bootstrap, _, _ := strings.Cut(tail, `"`)
	create := apiRequest(t, http.MethodPost, hosted.URL+"/api/v1/session", bootstrap, frame.Encode(frame.Hello, 0, []byte{1}))
	create.Header.Set("X-Forwarded-For", "198.51.100.22")
	response := perform(t, hosted.Client(), create)
	if response.StatusCode != 200 || !bytes.Equal(readResponse(t, response), frame.Encode(frame.Welcome, 0, nil)) {
		t.Fatal("real HELLO/WELCOME failed")
	}
	token := response.Header.Get("X-Session-Token")
	recorder := httptest.NewRecorder()
	application.AdminHandler().ServeHTTP(recorder, httptest.NewRequest("GET", "/connections", nil))
	var snapshot struct {
		Total     int                          `json:"total"`
		Truncated bool                         `json:"truncated"`
		Sessions  []map[string]json.RawMessage `json:"sessions"`
	}
	if err := json.Unmarshal(recorder.Body.Bytes(), &snapshot); err != nil {
		t.Fatal(err)
	}
	if snapshot.Total != 1 || snapshot.Truncated || len(snapshot.Sessions) != 1 {
		t.Fatalf("live session absent: %s", recorder.Body.String())
	}
	row := snapshot.Sessions[0]
	keys := []string{"id", "profile", "client_ip", "carrier", "created_at", "last_activity_at", "streams", "bytes_up", "bytes_down", "pending_bytes"}
	if len(row) != len(keys) {
		t.Fatalf("unexpected fields: %v", row)
	}
	for _, key := range keys {
		if row[key] == nil {
			t.Fatalf("missing %s", key)
		}
	}
	if string(row["client_ip"]) != `"198.51.100.22"` || string(row["profile"]) != `"default"` || string(row["carrier"]) != `"https"` {
		t.Fatalf("wrong session identity: %s", recorder.Body.String())
	}
	var id string
	if err := json.Unmarshal(row["id"], &id); err != nil {
		t.Fatal(err)
	}
	decoded, err := hex.DecodeString(id)
	if err != nil || len(decoded) < 16 {
		t.Fatalf("ID must be opaque 16+ byte hex: %q", id)
	}
	hash := sha256.Sum256([]byte(token))
	for _, sensitive := range []string{token, bootstrap, capability, hex.EncodeToString(secret), hex.EncodeToString(hash[:]), "127.0.0.1:1"} {
		if strings.Contains(recorder.Body.String(), sensitive) {
			t.Fatal("snapshot leaked credential or backend")
		}
	}
	for _, internal := range []bool{false, true} {
		req := request(t, "GET", hosted.URL+"/connections", nil, "")
		if internal {
			req.Header.Set("Authorization", "Bearer "+token)
		}
		public := perform(t, hosted.Client(), req)
		body := readResponse(t, public)
		if public.StatusCode != 404 || bytes.Contains(body, []byte(id)) {
			t.Fatalf("connections exposed outside AdminHandler: %d", public.StatusCode)
		}
	}
	value, err := application.manager.Get(token)
	if err != nil {
		t.Fatal(err)
	}
	value.Close()
	recorder = httptest.NewRecorder()
	application.AdminHandler().ServeHTTP(recorder, httptest.NewRequest("GET", "/connections", nil))
	if !strings.Contains(recorder.Body.String(), `"total":0`) {
		t.Fatalf("closed session still visible: %s", recorder.Body.String())
	}
}

func TestConnectionsReadOnly(t *testing.T) {
	application, _ := newTestServer(t, "127.0.0.1:1")
	defer application.Shutdown()
	for _, method := range []string{http.MethodPost, http.MethodPut, http.MethodPatch, http.MethodDelete, http.MethodHead, http.MethodOptions} {
		recorder := httptest.NewRecorder()
		application.AdminHandler().ServeHTTP(recorder, httptest.NewRequest(method, "/connections", nil))
		if recorder.Code != http.StatusMethodNotAllowed || recorder.Header().Get("Cache-Control") != "no-store" || recorder.Header().Get("Allow") != "GET" {
			t.Fatalf("%s response: %d %v", method, recorder.Code, recorder.Header())
		}
	}
}

func TestConnectionsEmptyAdminContract(t *testing.T) {
	application, _ := newTestServer(t, "127.0.0.1:1")
	defer application.Shutdown()
	recorder := httptest.NewRecorder()
	before := float64(time.Now().UnixNano()) / 1e9
	application.AdminHandler().ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/connections", nil))
	if recorder.Code != http.StatusOK {
		t.Fatalf("GET /connections status=%d, want 200", recorder.Code)
	}
	if recorder.Header().Get("Content-Type") != "application/json" || recorder.Header().Get("Cache-Control") != "no-store" {
		t.Fatalf("unsafe response headers: %v", recorder.Header())
	}
	var got map[string]json.RawMessage
	if err := json.Unmarshal(recorder.Body.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	if len(got) != 4 || string(got["total"]) != "0" || string(got["truncated"]) != "false" || string(got["sessions"]) != "[]" {
		t.Fatalf("unexpected contract: %s", recorder.Body.String())
	}
	var generated float64
	if err := json.Unmarshal(got["generated_at"], &generated); err != nil {
		t.Fatal(err)
	}
	if generated < before || generated > float64(time.Now().UnixNano())/1e9 {
		t.Fatalf("invalid generation time: %v", generated)
	}
}
