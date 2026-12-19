package session

import (
	"sort"
	"time"
)

const maxConnectionRecords = 500

// Connection contains only explicitly allowlisted, non-credential metadata.
type Connection struct {
	ID             string  `json:"id"`
	Profile        string  `json:"profile"`
	ClientIP       string  `json:"client_ip"`
	Carrier        string  `json:"carrier"`
	CreatedAt      float64 `json:"created_at"`
	LastActivityAt float64 `json:"last_activity_at"`
	Streams        int     `json:"streams"`
	BytesUp        uint64  `json:"bytes_up"`
	BytesDown      uint64  `json:"bytes_down"`
	PendingBytes   int     `json:"pending_bytes"`
}

type Connections struct {
	GeneratedAt float64      `json:"generated_at"`
	Total       int          `json:"total"`
	Truncated   bool         `json:"truncated"`
	Sessions    []Connection `json:"sessions"`
}

func (m *Manager) Connections() Connections {
	// Never hold manager.mu while taking session.mu: traffic callbacks take them
	// in the opposite order. Pointers keep sessions alive across concurrent removal.
	m.mu.Lock()
	sessions := make([]*Session, 0, len(m.sessions))
	for _, s := range m.sessions {
		sessions = append(sessions, s)
	}
	m.mu.Unlock()
	// Immutable creation metadata can be sorted without session locks. Count all
	// live candidates, but materialize at most 500 allowlisted records.
	sort.Slice(sessions, func(i, j int) bool {
		left, right := unixSeconds(sessions[i].createdAt), unixSeconds(sessions[j].createdAt)
		if left == right {
			return sessions[i].observationID < sessions[j].observationID
		}
		return left > right
	})
	result := Connections{Sessions: make([]Connection, 0)}
	for _, s := range sessions {
		s.mu.Lock()
		if !s.closed {
			result.Total++
			if len(result.Sessions) < maxConnectionRecords {
				result.Sessions = append(result.Sessions, Connection{
					ID: s.observationID, Profile: s.profile.Name, ClientIP: s.clientIP,
					Carrier: string(s.carrier), CreatedAt: unixSeconds(s.createdAt),
					LastActivityAt: unixSeconds(s.lastActivity), Streams: len(s.streams), PendingBytes: s.pendingCost,
					BytesUp: s.bytesUp.Load(), BytesDown: s.bytesDown.Load(),
				})
			}
		}
		s.mu.Unlock()
	}
	// Timestamp completion, not the start: activity observed while waiting for
	// a session lock must not be newer than the enclosing snapshot timestamp.
	result.GeneratedAt = unixSeconds(time.Now())
	result.Truncated = result.Total > len(result.Sessions)
	return result
}

func unixSeconds(t time.Time) float64 { return float64(t.UnixNano()) / 1e9 }
