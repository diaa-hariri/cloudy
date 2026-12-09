package service

import (
	"crypto/rand"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"

	"cloudy/transfer/internal/core"
)

// fakeCore implements Cloudy Core's internal transfer API in memory (the real implementation is
// tested in the cloudy_core suites and end to end). It verifies the service signature.
type fakeCore struct {
	t        *testing.T
	secret   []byte
	mu       sync.Mutex
	sessions map[string]*fakeSession
	blobs    map[string]*fakeBlob
	refs     map[string]string // ref -> blob
	failNext map[string]int    // route -> failures to inject (500)
	calls    map[string]int
	orphans  []string
	gcQueue  []string // blob ids to hand out for quarantine
	delQueue []string // released blob ids to hand out for immediate deletion
	gcFailed []map[string]any
	revoked  map[string]bool // devices or sessions whose links are refused
	batches  []int           // sizes of the batched access checks received
	archives map[string][]map[string]any
}

type fakeSession struct {
	User, State, Blob, Ref string
	Size                   int64
}

type fakeBlob struct {
	ID, Key, User, SHA, State, Upload string
	Size                              int64
	Created                           time.Time
}

func newFakeCore(t *testing.T, secret []byte) (*fakeCore, *httptest.Server) {
	c := &fakeCore{t: t, secret: secret, sessions: map[string]*fakeSession{}, blobs: map[string]*fakeBlob{},
		refs: map[string]string{}, failNext: map[string]int{}, calls: map[string]int{}, revoked: map[string]bool{}, archives: map[string][]map[string]any{}}
	srv := httptest.NewServer(http.HandlerFunc(c.serve))
	t.Cleanup(srv.Close)
	return c, srv
}

func uuid4() string {
	b := make([]byte, 16)
	_, _ = rand.Read(b)
	b[6] = b[6]&0x0f | 0x40
	b[8] = b[8]&0x3f | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:16])
}

func (c *fakeCore) addSession(id, user string, size int64) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.sessions[id] = &fakeSession{User: user, State: "ticketed", Size: size}
}

func (c *fakeCore) setState(id, state string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.sessions[id].State = state
}

func (c *fakeCore) serve(w http.ResponseWriter, r *http.Request) {
	route := r.Header.Get("X-Cloudy-Api-Route")
	body, _ := io.ReadAll(r.Body)
	var ts int64
	var mac string
	if _, err := fmt.Sscanf(r.Header.Get(core.ServiceHeader), "v1:%d:%s", &ts, &mac); err != nil ||
		core.Sign(c.secret, ts, route, body) != r.Header.Get(core.ServiceHeader) {
		w.WriteHeader(401)
		return
	}
	var in map[string]any
	_ = json.Unmarshal(body, &in)
	c.mu.Lock()
	defer c.mu.Unlock()
	c.calls[route]++
	if c.failNext[route] > 0 {
		c.failNext[route]--
		w.WriteHeader(500)
		return
	}
	reply := func(status int, v any) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_ = json.NewEncoder(w).Encode(v)
	}
	deny := func(status int, code string) { reply(status, map[string]string{"code": code}) }
	str := func(k string) string { s, _ := in[k].(string); return s }
	sess := c.sessions[str("upload_id")]
	switch route {
	case "internal/transfer/open":
		switch {
		case sess == nil:
			deny(404, "upload_not_found")
		case sess.State != "ticketed":
			deny(409, "ticket_used")
		default:
			sess.State = "open"
			reply(200, map[string]any{})
		}
	case "internal/transfer/check":
		if sess != nil && sess.State == "committed" {
			reply(200, map[string]any{"committed": map[string]string{"ref_id": sess.Ref, "blob_id": sess.Blob, "sha256": c.blobs[sess.Blob].SHA}})
			return
		}
		if sess == nil || sess.State != "open" {
			deny(403, "upload_revoked")
			return
		}
		reply(200, map[string]any{})
	case "internal/transfer/intent":
		if sess == nil || sess.State != "open" {
			deny(403, "upload_revoked")
			return
		}
		if sess.Blob != "" {
			b := c.blobs[sess.Blob]
			reply(200, map[string]any{"blob_id": b.ID, "object_key": b.Key, "dedup": b.Upload != str("upload_id")})
			return
		}
		for _, b := range c.blobs {
			if b.User == sess.User && b.SHA == str("sha256") && b.State == "committed" {
				sess.Blob = b.ID
				reply(200, map[string]any{"blob_id": b.ID, "object_key": b.Key, "dedup": true})
				return
			}
		}
		b := &fakeBlob{ID: uuid4(), Key: uuid4(), User: sess.User, SHA: str("sha256"), State: "pending",
			Upload: str("upload_id"), Size: int64(in["size"].(float64)), Created: time.Now()}
		c.blobs[b.ID], sess.Blob = b, b.ID
		reply(200, map[string]any{"blob_id": b.ID, "object_key": b.Key, "dedup": false})
	case "internal/transfer/commit":
		if sess == nil {
			deny(404, "upload_not_found")
			return
		}
		if sess.State == "committed" {
			reply(200, map[string]any{"ref_id": sess.Ref, "blob_id": sess.Blob})
			return
		}
		if sess.State != "open" {
			deny(403, "upload_revoked")
			return
		}
		b := c.blobs[str("blob_id")]
		b.State, sess.State, sess.Ref = "committed", "committed", uuid4()
		c.refs[sess.Ref] = b.ID
		reply(200, map[string]any{"ref_id": sess.Ref, "blob_id": b.ID, "sha256": b.SHA})
	case "internal/transfer/fail", "internal/transfer/cancel":
		if sess != nil && sess.State != "committed" {
			sess.State = map[string]string{"internal/transfer/fail": "failed", "internal/transfer/cancel": "cancelled"}[route]
			if b := c.blobs[sess.Blob]; b != nil && b.State == "pending" {
				b.State = "failed"
			}
		}
		reply(200, map[string]any{})
	case "internal/transfer/states":
		states := map[string]string{}
		for _, id := range in["upload_ids"].([]any) {
			if s := c.sessions[id.(string)]; s != nil {
				states[id.(string)] = s.State
			} else {
				states[id.(string)] = "unknown"
			}
		}
		reply(200, map[string]any{"states": states})
	case "internal/transfer/pending":
		var out []map[string]any
		for _, b := range c.blobs {
			if b.State == "pending" {
				out = append(out, map[string]any{"blob_id": b.ID, "upload_id": b.Upload, "object_key": b.Key,
					"size": b.Size, "sha256": b.SHA, "age_seconds": int(time.Since(b.Created).Seconds())})
			}
		}
		reply(200, map[string]any{"blobs": out})
	case "internal/storage/reconcile":
		known := map[string]bool{}
		for _, b := range c.blobs {
			known[b.Key] = true
		}
		unknown := []string{}
		for _, k := range in["keys"].([]any) {
			if !known[k.(string)] {
				unknown = append(unknown, k.(string))
			}
		}
		reply(200, map[string]any{"unknown": unknown, "missing": []string{}})
	case "internal/storage/orphans":
		for _, k := range in["keys"].([]any) {
			c.orphans = append(c.orphans, k.(string))
		}
		reply(200, map[string]any{})
	case "internal/storage/gc/claim":
		var q []map[string]string
		for _, id := range c.gcQueue {
			c.blobs[id].State = "quarantining"
			q = append(q, map[string]string{"blob_id": id, "object_key": c.blobs[id].Key})
		}
		c.gcQueue = nil
		var d []map[string]string
		for _, id := range c.delQueue {
			d = append(d, map[string]string{"blob_id": id, "object_key": c.blobs[id].Key})
		}
		c.delQueue = nil
		reply(200, map[string]any{"quarantine": q, "purge": []any{}, "delete": d})
	case "internal/storage/gc/done":
		for _, id := range in["quarantined"].([]any) {
			c.blobs[id.(string)].State = "quarantined"
		}
		for _, id := range in["deleted"].([]any) {
			c.blobs[id.(string)].State = "deleted"
		}
		for _, f := range in["failed"].([]any) {
			c.gcFailed = append(c.gcFailed, f.(map[string]any))
		}
		reply(200, map[string]any{})
	case "internal/storage/volume":
		reply(200, map[string]any{})
	case "internal/storage/access":
		if status, code := c.access(in); status != 200 {
			deny(status, code)
			return
		}
		reply(200, map[string]any{})
	case "internal/storage/access-many":
		c.batches = append(c.batches, len(in["items"].([]any)))
		results := []map[string]any{}
		for _, item := range in["items"].([]any) {
			status, code := c.access(item.(map[string]any))
			results = append(results, map[string]any{"status": status, "code": code})
		}
		reply(200, map[string]any{"results": results})
	case "internal/storage/archive":
		if c.revoked[str("device")] || c.revoked[str("session")] || c.revoked[str("link")] {
			deny(403, "download_revoked")
			return
		}
		entries, ok := c.archives[str("id")]
		if !ok {
			deny(404, "not_found")
			return
		}
		reply(200, map[string]any{"entries": entries})
	default:
		deny(404, "not_found")
	}
}

// access answers one access check as Core does (the caller holds c.mu).
func (c *fakeCore) access(in map[string]any) (int, string) {
	str := func(k string) string { s, _ := in[k].(string); return s }
	if c.revoked[str("device")] || c.revoked[str("session")] || c.revoked[str("link")] {
		return 403, "download_revoked"
	}
	bid, ok := c.refs[str("ref_id")]
	if !ok || c.blobs[bid].Key != str("object_key") || c.blobs[bid].State != "committed" {
		return 404, "not_found"
	}
	return 200, ""
}
