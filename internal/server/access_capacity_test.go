package server

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/telegramdesktop/tproxy-server/internal/config"
)

func TestAccessUsageSupportsFullDynamicInventory(t *testing.T) {
	app, _ := newConfiguredTestServer(t, startEchoBackend(t), func(c *config.Config) {
		for i := 1; i <= 15; i++ {
			p := c.Profiles[0]
			p.Name = fmt.Sprintf("k%02d", i)
			p.Capability[0] = byte(i)
			c.Profiles = append(c.Profiles, p)
		}
	})
	defer app.Shutdown()
	rec := httptest.NewRecorder()
	app.AdminHandler().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/access-usage", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("capacity profiles rejected: %d %s", rec.Code, rec.Body.String())
	}
	var payload struct {
		Items []struct {
			ID string `json:"id"`
		} `json:"items"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatal(err)
	}
	if len(payload.Items) != 16 || payload.Items[15].ID != "k15" {
		t.Fatalf("unexpected inventory size: %d", len(payload.Items))
	}
}
