package session

import (
	"crypto/rand"
	"encoding/hex"
	"sync/atomic"
)

var processInstance = func() string {
	var id [16]byte
	if _, err := rand.Read(id[:]); err != nil {
		panic("process identity entropy unavailable")
	}
	return hex.EncodeToString(id[:])
}()

type profileAccess struct {
	enabled  bool // protected by Manager.mu
	up, down atomic.Uint64
}

type AccessItem struct {
	ID       string `json:"id"`
	Enabled  bool   `json:"enabled"`
	Up       uint64 `json:"up"`
	Down     uint64 `json:"down"`
	Sessions int    `json:"sessions"`
}

type AccessUsage struct {
	Instance string       `json:"instance"`
	Items    []AccessItem `json:"items"`
}

func (m *Manager) AccessUsage() AccessUsage {
	m.mu.Lock()
	defer m.mu.Unlock()
	// Session removal is asynchronous. The closed channel is authoritative
	// and can be inspected without taking a session lock under Manager.mu.
	live := make(map[string]int, len(m.access))
	for _, s := range m.sessions {
		select {
		case <-s.done:
		default:
			live[s.profile.Name]++
		}
	}
	items := make([]AccessItem, 0, len(m.access))
	for _, p := range m.config.Profiles {
		a := m.access[p.Name]
		items = append(items, AccessItem{ID: p.Name, Enabled: a.enabled, Up: a.up.Load(), Down: a.down.Load(), Sessions: live[p.Name]})
	}
	return AccessUsage{Instance: processInstance, Items: items}
}

// Called synchronously before the manager is published, then only by cleanupLoop.
// Keep disabled capabilities recognizable by the public secret scanner. Admission
// instead checks enabled in the same critical section as issuance and revocation.
func (m *Manager) applyAccess(ids map[string]bool) {
	m.mu.Lock()
	revoked := false
	for name, state := range m.access {
		enabled := name == "default" || ids[name]
		if state.enabled && !enabled {
			revoked = true
		}
		state.enabled = enabled
	}
	var closing []*Session
	if revoked {
		for hash, entry := range m.bootstraps {
			if !m.access[entry.profile.Name].enabled {
				m.removeBootstrapLocked(hash, entry)
			}
		}
		for hash, s := range m.sessions {
			if !m.access[s.profile.Name].enabled {
				m.removeSessionLocked(hash, s)
				closing = append(closing, s)
			}
		}
	}
	m.mu.Unlock()
	// Close can synchronously return pending budget, which takes Manager.mu.
	for _, s := range closing {
		s.Close()
	}
}
