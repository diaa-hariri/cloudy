package service

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"testing"
	"time"

	"cloudy/transfer/internal/testenv"
	"cloudy/transfer/internal/tokens"

	"github.com/tus/tusd/v2/pkg/handler"
)

type harness struct {
	t    *testing.T
	svc  *Service
	core *fakeCore
	srv  *httptest.Server
	priv ed25519.PrivateKey
	fs   *testenv.FS
	root string
}

func newHarness(t *testing.T, tweak func(*Config)) *harness {
	t.Helper()
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	secret := []byte("service-secret-service-secret-01")
	fc, coreSrv := newFakeCore(t, secret)
	root, g, fs := testenv.Root(t, "")
	cfg := Config{StorageRoot: root, FSUUID: testenv.UUID, FloorBytes: 1 << 20, CoreURL: coreSrv.URL, CoreHost: "core",
		MaxUploadBytes: 1 << 30, MaxStreams: 8, Environment: "development", RereadEvery: 0, RereadMinBytes: 1 << 40,
		PendingTimeout: time.Hour, FinalizedKeep: time.Hour, AbandonedAfter: time.Hour, RevocationTTL: 0,
		NetworkTimeout: 10 * time.Second, TicketKey: pub, ServiceSecret: secret,
		SessionSecret: []byte("session-secret-session-secret-01")}
	if tweak != nil {
		tweak(&cfg)
	}
	svc, err := New(cfg, slog.New(slog.NewTextHandler(io.Discard, nil)))
	if err != nil {
		t.Fatal(err)
	}
	svc.useGuard(g)
	srv := httptest.NewServer(svc.Handler())
	t.Cleanup(srv.Close)
	return &harness{t: t, svc: svc, core: fc, srv: srv, priv: priv, fs: fs, root: root}
}

func (h *harness) ticket(user string, size int64, sha string, ttl time.Duration) (string, string) {
	id := uuid4()
	h.core.addSession(id, user, size)
	return id, tokens.Sign(h.priv, tokens.Ticket{Typ: "upload", ID: id, User: user, Device: "d", Epoch: 1, App: "drive",
		Size: size, SHA256: sha, Reservation: "r", Expires: time.Now().Add(ttl).Unix()})
}

func (h *harness) do(method, path string, body io.Reader, headers map[string]string) *http.Response {
	h.t.Helper()
	req, _ := http.NewRequest(method, h.srv.URL+path, body)
	req.Header.Set("Tus-Resumable", "1.0.0")
	for k, v := range headers {
		req.Header.Set(k, v)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		h.t.Fatal(err)
	}
	return resp
}

// create returns (upload id, session token).
func (h *harness) create(user string, size int64, sha string) (string, string) {
	h.t.Helper()
	id, tk := h.ticket(user, size, sha, time.Minute)
	resp := h.do("POST", "/transfer/uploads", nil, map[string]string{"Upload-Length": strconv.FormatInt(size, 10), TicketHeader: tk})
	resp.Body.Close()
	if resp.StatusCode != 201 {
		h.t.Fatalf("create: %d", resp.StatusCode)
	}
	return id, resp.Header.Get(TokenHeader)
}

func (h *harness) patch(id, tok string, offset int64, data []byte) *http.Response {
	h.t.Helper()
	return h.do("PATCH", UploadsPath+id, bytes.NewReader(data), map[string]string{
		"Content-Type": "application/offset+octet-stream", "Upload-Offset": strconv.FormatInt(offset, 10), TokenHeader: tok})
}

func digest(b []byte) string {
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])
}

func randBytes(n int) []byte {
	b := make([]byte, n)
	_, _ = rand.Read(b)
	return b
}

func (h *harness) objectBytes(id string) []byte {
	h.core.mu.Lock()
	b := h.core.blobs[h.core.sessions[id].Blob]
	h.core.mu.Unlock()
	p, _ := h.svc.objects.Resolve(b.Key, b.Path)
	data, err := os.ReadFile(p)
	if err != nil {
		h.t.Fatal(err)
	}
	return data
}

func TestUploadSizesAndCommit(t *testing.T) {
	h := newHarness(t, nil)
	for _, n := range []int{0, 1, 4096, 3<<20 + 7} {
		data := randBytes(n)
		id, tok := h.create("alice", int64(n), digest(data))
		resp := h.patch(id, tok, 0, data)
		resp.Body.Close()
		if resp.StatusCode != 201 && !(n == 0 && resp.StatusCode == 204) {
			t.Fatalf("size %d: status %d", n, resp.StatusCode)
		}
		if n == 0 {
			continue // a zero-length upload is finalised at creation
		}
		if resp.Header.Get("Cloudy-Ref-Id") == "" || resp.Header.Get("Cloudy-Blob-Sha256") != digest(data) {
			t.Fatalf("size %d: missing acknowledgement headers", n)
		}
		if !bytes.Equal(h.objectBytes(id), data) {
			t.Fatalf("size %d: stored bytes differ", n)
		}
		if _, err := os.Stat(h.svc.store.DataPath(id)); !os.IsNotExist(err) {
			t.Fatalf("size %d: staging data left behind", n)
		}
	}
}

func TestResumeWrongOffsetAndIdempotentAcknowledgement(t *testing.T) {
	h := newHarness(t, nil)
	data := randBytes(2 << 20)
	id, tok := h.create("alice", int64(len(data)), "")
	r := h.patch(id, tok, 0, data[:1<<20])
	r.Body.Close()
	if r.StatusCode != 204 || r.Header.Get("Upload-Offset") != strconv.Itoa(1<<20) {
		t.Fatalf("first chunk: %d", r.StatusCode)
	}
	if r := h.patch(id, tok, 10, data[10:]); r.StatusCode != 409 {
		t.Fatalf("wrong offset: %d", r.StatusCode)
	}
	head := h.do("HEAD", UploadsPath+id, nil, map[string]string{TokenHeader: tok})
	if head.Header.Get("Upload-Offset") != strconv.Itoa(1<<20) {
		t.Fatalf("HEAD offset %q", head.Header.Get("Upload-Offset"))
	}
	h.core.mu.Lock()
	h.core.failNext["internal/transfer/commit"] = 1 // acknowledgement lost: Core unavailable at commit
	h.core.mu.Unlock()
	r = h.patch(id, tok, 1<<20, data[1<<20:])
	r.Body.Close()
	if r.StatusCode != 503 {
		t.Fatalf("commit failure should be 503, got %d", r.StatusCode)
	}
	r = h.patch(id, tok, int64(len(data)), nil) // client retries the final request
	r.Body.Close()
	ref := r.Header.Get("Cloudy-Ref-Id")
	if r.StatusCode != 201 || ref == "" {
		t.Fatalf("retry: %d", r.StatusCode)
	}
	head = h.do("HEAD", UploadsPath+id, nil, map[string]string{TokenHeader: tok})
	if head.StatusCode != 200 || head.Header.Get("Cloudy-Ref-Id") != ref {
		t.Fatalf("HEAD after commit must repeat the acknowledgement: %d %q", head.StatusCode, head.Header.Get("Cloudy-Ref-Id"))
	}
	if !bytes.Equal(h.objectBytes(id), data) {
		t.Fatal("bytes differ")
	}
}

func TestTicketAndTokenRefusals(t *testing.T) {
	h := newHarness(t, nil)
	_, expired := h.ticket("alice", 10, "", -time.Second)
	_, good := h.ticket("alice", 10, "", time.Minute)
	cases := map[string]map[string]string{
		"no ticket":    {"Upload-Length": "10"},
		"bad ticket":   {"Upload-Length": "10", TicketHeader: good[:len(good)-4] + "AAAA"},
		"expired":      {"Upload-Length": "10", TicketHeader: expired},
		"size differs": {"Upload-Length": "11", TicketHeader: good},
		"concat":       {"Upload-Length": "10", TicketHeader: good, "Upload-Concat": "partial"},
		"deferred":     {"Upload-Defer-Length": "1", TicketHeader: good},
	}
	for name, hd := range cases {
		r := h.do("POST", "/transfer/uploads", nil, hd)
		r.Body.Close()
		if r.StatusCode < 400 || r.StatusCode >= 500 {
			t.Errorf("%s: status %d", name, r.StatusCode)
		}
	}
	r := h.do("POST", "/transfer/uploads", nil, map[string]string{"Upload-Length": "10", TicketHeader: good})
	r.Body.Close()
	if r.StatusCode != 201 {
		t.Fatalf("valid ticket: %d", r.StatusCode)
	}
	r = h.do("POST", "/transfer/uploads", nil, map[string]string{"Upload-Length": "10", TicketHeader: good})
	r.Body.Close()
	if r.StatusCode != 409 {
		t.Fatalf("ticket reuse: %d", r.StatusCode)
	}
	id, _ := h.create("alice", 10, "")
	for _, tok := range []string{"", "us1." + id + ".AAAA", tokens.SessionToken([]byte("wrong-secret-wrong-secret-wrong!"), id)} {
		if r := h.patch(id, tok, 0, []byte("0123456789")); r.StatusCode != 401 {
			t.Errorf("token %q: %d", tok, r.StatusCode)
		}
	}
	if r := h.do("GET", UploadsPath+id, nil, nil); r.StatusCode != 405 {
		t.Errorf("tusd download endpoint must be disabled: %d", r.StatusCode)
	}
}

func TestChecksumMismatchReleasesAndCleansUp(t *testing.T) {
	h := newHarness(t, nil)
	data := randBytes(4096)
	id, tok := h.create("alice", int64(len(data)), digest([]byte("something else")))
	r := h.patch(id, tok, 0, data)
	r.Body.Close()
	if r.StatusCode != 422 {
		t.Fatalf("status %d", r.StatusCode)
	}
	if h.core.sessions[id].State != "failed" {
		t.Fatal("Core not told about the failure")
	}
	if _, err := os.Stat(h.svc.store.DataPath(id)); !os.IsNotExist(err) {
		t.Fatal("staging data kept after checksum mismatch")
	}
}

func TestRevocationDuringTransfer(t *testing.T) {
	h := newHarness(t, nil)
	data := randBytes(24 << 20)
	id, tok := h.create("alice", int64(len(data)), "")
	pr, pw := io.Pipe()
	done := make(chan *http.Response)
	go func() {
		req, _ := http.NewRequest("PATCH", h.srv.URL+UploadsPath+id, pr)
		req.Header.Set("Tus-Resumable", "1.0.0")
		req.Header.Set("Content-Type", "application/offset+octet-stream")
		req.Header.Set("Upload-Offset", "0")
		req.Header.Set(TokenHeader, tok)
		resp, _ := http.DefaultClient.Do(req)
		done <- resp
	}()
	_, _ = pw.Write(data[:9<<20])
	h.core.setState(id, "revoked") // device revoked in Cloudy Core
	go func() { _, _ = pw.Write(data[9<<20:]); pw.Close() }()
	resp := <-done
	if resp == nil || resp.StatusCode != 403 {
		t.Fatalf("in-flight upload not stopped: %v", resp)
	}
	if r := h.patch(id, tok, 0, data); r.StatusCode != 403 && r.StatusCode != 409 {
		t.Fatalf("revoked upload accepted a new request: %d", r.StatusCode)
	}
}

func TestDeduplicationWithinOwner(t *testing.T) {
	h := newHarness(t, nil)
	data := randBytes(8192)
	a, ta := h.create("alice", int64(len(data)), "")
	h.patch(a, ta, 0, data).Body.Close()
	b, tb := h.create("alice", int64(len(data)), "")
	r := h.patch(b, tb, 0, data)
	r.Body.Close()
	if r.StatusCode != 201 || h.core.sessions[a].Blob != h.core.sessions[b].Blob {
		t.Fatalf("same owner, same bytes: expected one blob (%d)", r.StatusCode)
	}
	c, tc := h.create("bob", int64(len(data)), "")
	h.patch(c, tc, 0, data).Body.Close()
	if h.core.sessions[c].Blob == h.core.sessions[a].Blob {
		t.Fatal("cross-user deduplication must not happen")
	}
	keys, _ := h.svc.objects.Keys()
	if len(keys) != 2 {
		t.Fatalf("expected 2 objects on disk, got %d", len(keys))
	}
}

func TestConcurrentUploadsAndStreamLimit(t *testing.T) {
	h := newHarness(t, func(c *Config) { c.MaxStreams = 2 })
	var wg sync.WaitGroup
	results := make([]int, 6)
	payloads := make([][]byte, 6)
	for i := range results {
		payloads[i] = randBytes(1<<20 + i)
		id, tok := h.create(fmt.Sprintf("user%d", i), int64(len(payloads[i])), digest(payloads[i]))
		wg.Add(1)
		go func(i int, id, tok string) {
			defer wg.Done()
			for attempt := 0; attempt < 50; attempt++ {
				r := h.patch(id, tok, 0, payloads[i])
				r.Body.Close()
				results[i] = r.StatusCode
				if r.StatusCode != 503 {
					return
				}
				time.Sleep(20 * time.Millisecond)
			}
		}(i, id, tok)
	}
	wg.Wait()
	for i, s := range results {
		if s != 201 {
			t.Fatalf("upload %d: %d", i, s)
		}
	}
}

func TestStorageFailuresRefuseWrites(t *testing.T) {
	h := newHarness(t, nil)
	h.fs.FreeBytes.Store(10 << 20)
	_, tk := h.ticket("alice", 20<<20, "", time.Minute)
	r := h.do("POST", "/transfer/uploads", nil, map[string]string{"Upload-Length": strconv.Itoa(20 << 20), TicketHeader: tk})
	if r.StatusCode != 507 {
		t.Fatalf("insufficient space: %d", r.StatusCode)
	}
	h.fs.FreeBytes.Store(1 << 40)
	id, tok := h.create("alice", 100, "")
	h.fs.ReadOnly.Store(true)
	if r := h.patch(id, tok, 0, randBytes(100)); r.StatusCode != 503 {
		t.Fatalf("read-only: %d", r.StatusCode)
	}
	h.fs.ReadOnly.Store(false)
	h.fs.Foreign.Store(true)
	if r := h.patch(id, tok, 0, randBytes(100)); r.StatusCode != 503 {
		t.Fatalf("foreign filesystem: %d", r.StatusCode)
	}
	h.fs.Foreign.Store(false)
	if r := h.patch(id, tok, 0, randBytes(100)); r.StatusCode != 201 {
		t.Fatalf("after recovery: %d", r.StatusCode)
	}
}

func (h *harness) download(ref, key string, size int64, ttl time.Duration) string {
	path := ""
	if b := h.core.byKey(key); b != nil {
		path = b.Path
	}
	return tokens.Sign(h.priv, tokens.Download{Typ: "download", ID: uuid4(), Ref: ref, Key: key, Path: path, User: "alice", Device: "d",
		Epoch: 1, Size: size, Name: "../clip \"one\".mp4", ContentType: "video/mp4", Inline: true, Expires: time.Now().Add(ttl).Unix()})
}

func TestDownloadsWithRepeatedRanges(t *testing.T) {
	h := newHarness(t, nil)
	data := randBytes(3 << 20)
	id, tok := h.create("alice", int64(len(data)), "")
	r := h.patch(id, tok, 0, data)
	ref := r.Header.Get("Cloudy-Ref-Id")
	key := h.core.blobs[h.core.sessions[id].Blob].Key
	dl := h.download(ref, key, int64(len(data)), time.Minute)
	for i, rg := range [][2]int{{0, 99}, {1 << 20, 2<<20 - 1}, {len(data) - 10, len(data) - 1}, {5, 5}} {
		r := h.do("GET", DownloadsPath+dl, nil, map[string]string{"Range": fmt.Sprintf("bytes=%d-%d", rg[0], rg[1])})
		got, _ := io.ReadAll(r.Body)
		r.Body.Close()
		if r.StatusCode != 206 || !bytes.Equal(got, data[rg[0]:rg[1]+1]) {
			t.Fatalf("range %d: %d", i, r.StatusCode)
		}
		if r.Header.Get("ETag") != `"`+key+`"` || r.Header.Get("Accept-Ranges") != "bytes" {
			t.Fatal("missing validators")
		}
		if cd := r.Header.Get("Content-Disposition"); cd != `inline; filename="clip \"one\".mp4"` && cd != `inline; filename="clip one.mp4"` {
			t.Logf("content-disposition %s", cd)
		}
	}
	// Resume an interrupted download: If-Range with the ETag keeps the partial response.
	r = h.do("GET", DownloadsPath+dl, nil, map[string]string{"Range": "bytes=1000-", "If-Range": `"` + key + `"`})
	got, _ := io.ReadAll(r.Body)
	if r.StatusCode != 206 || !bytes.Equal(got, data[1000:]) {
		t.Fatalf("If-Range resume: %d", r.StatusCode)
	}
	r = h.do("GET", DownloadsPath+dl, nil, map[string]string{"Range": "bytes=999999999-"})
	if r.StatusCode != 416 {
		t.Fatalf("unsatisfiable range: %d", r.StatusCode)
	}
	if r := h.do("GET", DownloadsPath+h.download(ref, key, int64(len(data)), -time.Second), nil, nil); r.StatusCode != 403 {
		t.Fatalf("expired token: %d", r.StatusCode)
	}
	// A token for an object that is not committed is refused, even though the bytes are on disk.
	h.core.blobs[h.core.sessions[id].Blob].State = "pending"
	if r := h.do("GET", DownloadsPath+dl, nil, nil); r.StatusCode != 404 {
		t.Fatalf("uncommitted object served: %d", r.StatusCode)
	}
	h.core.blobs[h.core.sessions[id].Blob].State = "committed"
	delete(h.core.refs, ref) // reference deleted: access stops
	if r := h.do("GET", DownloadsPath+dl, nil, nil); r.StatusCode != 404 {
		t.Fatalf("deleted reference still served: %d", r.StatusCode)
	}
	for _, bad := range []string{"..%2F..%2Fetc%2Fpasswd", "c1.x.y", ""} {
		if r := h.do("GET", DownloadsPath+bad, nil, nil); r.StatusCode != 403 && r.StatusCode != 404 {
			t.Fatalf("bad token %q: %d", bad, r.StatusCode)
		}
	}
}

func TestReconcilerResolvesInterruptedFinalisation(t *testing.T) {
	h := newHarness(t, nil)
	ctx := context.Background()
	// Crash after intent, before placement: Blob pending, bytes staged.
	data := randBytes(5000)
	id, tok := h.create("alice", int64(len(data)), "")
	h.core.failNext["internal/transfer/commit"] = 1
	h.patch(id, tok, 0, data).Body.Close() // intent + place done, commit failed -> pending
	if h.core.blobs[h.core.sessions[id].Blob].State != "pending" {
		t.Fatal("setup: blob should be pending")
	}
	res := h.svc.Reconcile(ctx)
	if res["committed"] != 1 || h.core.sessions[id].State != "committed" {
		t.Fatalf("reconcile: %v", res)
	}
	// An object without any Blob row is quarantined, never deleted.
	orphan := uuid4()
	p, _ := h.svc.objects.Path(orphan)
	_ = os.MkdirAll(filepath.Dir(p), 0o700)
	_ = os.WriteFile(p, []byte("orphan"), 0o600)
	h.svc.OrphanScan(ctx)
	q, _ := h.svc.objects.QuarantinePath("orphans", orphan)
	if _, err := os.Stat(q); err != nil || len(h.core.orphans) != 1 {
		t.Fatal("orphan not quarantined and reported")
	}
	// Garbage collection moves claimed objects to quarantine and reports them.
	bid := h.core.sessions[id].Blob
	h.core.gcQueue = []string{bid}
	h.svc.CollectGarbage(ctx)
	if h.core.blobs[bid].State != "quarantined" {
		t.Fatal("gc did not quarantine")
	}
	if _, err := os.Stat(filepath.Join(h.root, "quarantine", "gc", h.core.blobs[bid].Key)); err != nil {
		t.Fatal("gc object not in quarantine")
	}
}

// Files deleted for good (D-150) are deleted at once with their derived files, with no quarantine; an
// object already gone counts as deleted (retries are harmless) and a failure is reported for retry.
func TestGCDeletesReleasedAtOnce(t *testing.T) {
	h := newHarness(t, nil)
	ctx := context.Background()
	data := randBytes(3000)
	id, tok := h.create("alice", int64(len(data)), "")
	h.patch(id, tok, 0, data).Body.Close()
	bid := h.core.sessions[id].Blob
	key := h.core.blobs[bid].Key
	obj, _ := h.svc.objects.Resolve(key, h.core.blobs[bid].Path)
	derived, _ := h.svc.objects.DerivedDir(key)
	_ = os.MkdirAll(derived, 0o700)
	_ = os.WriteFile(filepath.Join(derived, "thumb.webp"), []byte("t"), 0o600)
	h.core.blobs[bid].State = "releasing"
	h.core.delQueue = []string{bid}
	res := h.svc.CollectGarbage(ctx)
	if h.core.blobs[bid].State != "deleted" || res["deleted"] != 1 {
		t.Fatalf("not deleted: %v %s", res, h.core.blobs[bid].State)
	}
	if _, err := os.Stat(obj); !errors.Is(err, fs.ErrNotExist) {
		t.Fatal("object still on disk")
	}
	if _, err := os.Stat(derived); !errors.Is(err, fs.ErrNotExist) {
		t.Fatal("derived files still on disk")
	}
	if _, err := os.Stat(filepath.Join(h.root, "quarantine", "gc", key)); !errors.Is(err, fs.ErrNotExist) {
		t.Fatal("released object must not be quarantined")
	}
	// Claimed again (Core did not record the first result): still deleted, no error.
	h.core.blobs[bid].State = "releasing"
	h.core.delQueue = []string{bid}
	h.svc.CollectGarbage(ctx)
	if h.core.blobs[bid].State != "deleted" || len(h.core.gcFailed) != 0 {
		t.Fatal("retry of a finished deletion must succeed")
	}
	// A deletion that fails is reported with its error and the Blob stays releasing.
	bad := &fakeBlob{ID: uuid4(), Key: "not-a-key", User: "alice", State: "releasing"}
	h.core.blobs[bad.ID] = bad
	h.core.delQueue = []string{bad.ID}
	h.svc.CollectGarbage(ctx)
	if bad.State != "releasing" || len(h.core.gcFailed) != 1 || h.core.gcFailed[0]["error"] == "" {
		t.Fatalf("failure not reported: %v", h.core.gcFailed)
	}
}

func TestSweepRemovesAbandonedAndCancelled(t *testing.T) {
	h := newHarness(t, nil)
	a, ta := h.create("alice", 100, "")
	h.patch(a, ta, 0, randBytes(10)).Body.Close()
	b, tb := h.create("alice", 100, "")
	if r := h.do("DELETE", UploadsPath+b, nil, map[string]string{TokenHeader: tb}); r.StatusCode != 204 {
		t.Fatalf("cancel: %d", r.StatusCode)
	}
	if h.core.sessions[b].State != "cancelled" {
		t.Fatal("Core not told about cancellation")
	}
	h.core.setState(a, "expired")
	h.svc.Sweep(context.Background())
	if ids, _ := h.svc.store.List(); len(ids) != 0 {
		t.Fatalf("staging not swept: %v", ids)
	}
}

// stageDirect creates n staging records the way an interrupted upload leaves them, without HTTP, and
// tells the fake Core their state.
func (h *harness) stageDirect(t *testing.T, n int, state string) []string {
	t.Helper()
	ids := make([]string, n)
	for i := range ids {
		ids[i] = uuid4()
		if _, err := h.svc.store.NewUpload(context.Background(), handler.FileInfo{ID: ids[i], Size: 10}); err != nil {
			t.Fatal(err)
		}
		h.core.mu.Lock()
		h.core.sessions[ids[i]] = &fakeSession{User: "alice", State: state, Size: 10}
		h.core.mu.Unlock()
	}
	return ids
}

// More staged records than Core accepts in one call (1000): the sweep asks in batches, a failed batch
// does not stop the others, and live uploads are kept (storage review of 2026-12-12).
func TestSweepBatchesBeyondCoresLimit(t *testing.T) {
	h := newHarness(t, nil)
	expired := h.stageDirect(t, 1200, "expired")
	open := h.stageDirect(t, 3, "open")
	unknown := h.stageDirect(t, 2, "ticketed")
	for _, id := range unknown {
		delete(h.core.sessions, id) // Core has no session: unknown, but younger than AbandonedAfter
	}

	cancelled, cancel := context.WithCancel(context.Background())
	cancel()
	h.svc.Sweep(cancelled) // an interrupted sweep removes nothing and breaks nothing
	if ids, _ := h.svc.store.List(); len(ids) != 1205 {
		t.Fatalf("interrupted sweep removed records: %d left", len(ids))
	}

	h.core.failNext["internal/transfer/states"] = 1
	res := h.svc.Sweep(context.Background())
	if res["batches"] != 3 || res["failed_batches"] != 1 {
		t.Fatalf("batches: %v", res)
	}
	for _, n := range h.core.statesCalls {
		if n > SweepBatch {
			t.Fatalf("asked Core about %d ids in one call", n)
		}
	}
	left, _ := h.svc.store.List()
	if len(left) != 1205-res["removed"].(int) || len(left) <= 5 {
		t.Fatalf("first sweep: removed %v, %d left", res["removed"], len(left))
	}

	res = h.svc.Sweep(context.Background()) // the failed batch is asked again
	left, _ = h.svc.store.List()
	keep := map[string]bool{}
	for _, id := range append(open, unknown...) {
		keep[id] = true
	}
	if len(left) != len(keep) || res["failed_batches"] != 0 {
		t.Fatalf("second sweep: %v, %d left", res, len(left))
	}
	for _, id := range left {
		if !keep[id] {
			t.Fatalf("removed a live upload or kept an expired one: %s", id)
		}
	}
	_ = expired
}

// A sweep running while uploads are written never removes their files.
func TestSweepDuringConcurrentUploads(t *testing.T) {
	h := newHarness(t, nil)
	h.stageDirect(t, 1100, "expired")
	var wg sync.WaitGroup
	done := make(chan struct{})
	wg.Add(1)
	go func() {
		defer wg.Done()
		for {
			select {
			case <-done:
				return
			default:
				h.svc.Sweep(context.Background())
			}
		}
	}()
	data := randBytes(4096)
	for i := 0; i < 5; i++ {
		id, tok := h.create("alice", int64(len(data)), "")
		for off := 0; off < len(data); off += 1024 {
			want := 204
			if off+1024 == len(data) {
				want = 201 // the last chunk commits the upload
			}
			if r := h.patch(id, tok, int64(off), data[off:off+1024]); r.StatusCode != want {
				t.Fatalf("patch %d during sweep: %d", off, r.StatusCode)
			} else {
				r.Body.Close()
			}
		}
		if !bytes.Equal(h.objectBytes(id), data) {
			t.Fatal("upload corrupted by a concurrent sweep")
		}
	}
	close(done)
	wg.Wait()
}
