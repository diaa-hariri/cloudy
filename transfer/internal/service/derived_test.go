package service

import (
	"io"
	"net/http"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"cloudy/transfer/internal/tokens"
)

// derivedRef is the reference the derived tokens of a test are issued for.
var derivedRef = uuid4()

func (h *harness) derived(key, variant, device string, ttl time.Duration) string {
	return tokens.Sign(h.priv, tokens.Derived{Typ: "derived", ID: uuid4(), Ref: derivedRef, Key: key, Variant: variant,
		User: "alice", Device: device, Epoch: 1, Session: "s-" + device, Expires: time.Now().Add(ttl).Unix()})
}

func TestDerivedImages(t *testing.T) {
	h := newHarness(t, nil)
	key := uuid4()
	dir := filepath.Join(h.root, "derived", key[0:2], key[2:4], key)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "thumb.webp"), []byte("RIFF....WEBP"), 0o600); err != nil {
		t.Fatal(err)
	}
	h.core.mu.Lock()
	h.core.blobs["b-derived"] = &fakeBlob{ID: "b-derived", Key: key, User: "alice", State: "committed"}
	h.core.refs[derivedRef] = "b-derived"
	h.core.mu.Unlock()
	r := h.do("GET", DerivedPath+h.derived(key, "thumb", "d", time.Hour), nil, nil)
	body, _ := io.ReadAll(r.Body)
	if r.StatusCode != 200 || string(body) != "RIFF....WEBP" || r.Header.Get("Content-Type") != "image/webp" {
		t.Fatalf("thumb: %d %q", r.StatusCode, body)
	}
	if cc := r.Header.Get("Cache-Control"); cc == "" || r.Header.Get("ETag") != `"`+key+`-thumb"` {
		t.Fatalf("cache headers: %q", cc)
	}
	cases := map[string]string{
		"missing variant file": h.derived(key, "preview", "d", time.Hour),
		"unknown variant":      h.derived(key, "../../objects", "d", time.Hour),
		"expired":              h.derived(key, "thumb", "d", -time.Minute),
		"download token":       h.download(uuid4(), key, 12, time.Hour),
		"garbage":              "c1.abc.def",
	}
	want := map[string]int{"missing variant file": 404, "unknown variant": 403, "expired": 403, "download token": 403, "garbage": 403}
	for name, tok := range cases {
		if r := h.do("GET", DerivedPath+tok, nil, nil); r.StatusCode != want[name] {
			t.Fatalf("%s: %d", name, r.StatusCode)
		}
	}
	// Through a share link (no account, no device): works until the link is revoked.
	viaLink := tokens.Sign(h.priv, tokens.Derived{Typ: "derived", ID: uuid4(), Ref: derivedRef, Key: key, Variant: "thumb",
		User: "alice", Epoch: 1, Link: "link-1", Expires: time.Now().Add(time.Hour).Unix()})
	if r := h.do("GET", DerivedPath+viaLink, nil, nil); r.StatusCode != 200 {
		t.Fatalf("share link: %d", r.StatusCode)
	}
	h.core.revoked["link-1"] = true // the harness runs without the authorisation cache
	if r := h.do("GET", DerivedPath+viaLink, nil, nil); r.StatusCode != 403 {
		t.Fatalf("revoked share link: %d", r.StatusCode)
	}
	h.core.revoked["lost-phone"] = true
	if r := h.do("GET", DerivedPath+h.derived(key, "thumb", "lost-phone", time.Hour), nil, nil); r.StatusCode != 403 {
		t.Fatalf("revoked device: %d", r.StatusCode)
	}
	h.core.revoked["s-signed-out"] = true
	if r := h.do("GET", DerivedPath+h.derived(key, "thumb", "signed-out", time.Hour), nil, nil); r.StatusCode != 403 {
		t.Fatalf("ended session: %d", r.StatusCode)
	}
	// Deleting or unsharing drops the reference: its links end although they have not expired.
	h.core.mu.Lock()
	delete(h.core.refs, derivedRef)
	h.core.mu.Unlock()
	if r := h.do("GET", DerivedPath+h.derived(key, "thumb", "other", time.Hour), nil, nil); r.StatusCode != 404 {
		t.Fatalf("dropped reference: %d", r.StatusCode)
	}
	if r := h.do("POST", DerivedPath+h.derived(key, "thumb", "d", time.Hour), nil, nil); r.StatusCode != 405 {
		t.Fatalf("POST: %d", r.StatusCode)
	}
}

// A gallery screen: many thumbnails of different references requested together are authorised in a
// few batched Core calls, and a refused item is refused alone.
func TestDerivedChecksAreBatched(t *testing.T) {
	h := newHarness(t, nil)
	const n = 40
	paths := make([]string, n)
	h.core.mu.Lock()
	for i := range n {
		key, ref := uuid4(), uuid4()
		dir := filepath.Join(h.root, "derived", key[0:2], key[2:4], key)
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, "tile.webp"), []byte("RIFF....WEBP"), 0o600); err != nil {
			t.Fatal(err)
		}
		if i != 7 { // item 7's reference was deleted
			h.core.blobs["b-"+key] = &fakeBlob{ID: "b-" + key, Key: key, User: "alice", State: "committed"}
			h.core.refs[ref] = "b-" + key
		}
		paths[i] = DerivedPath + tokens.Sign(h.priv, tokens.Derived{Typ: "derived", ID: uuid4(), Ref: ref, Key: key,
			Variant: "tile", User: "alice", Device: "d", Epoch: 1, Session: "s-d", Expires: time.Now().Add(time.Hour).Unix()})
	}
	h.core.mu.Unlock()
	codes := make([]int, n)
	var wg sync.WaitGroup
	for i, p := range paths {
		wg.Go(func() {
			r, err := http.Get(h.srv.URL + p)
			if err != nil {
				return
			}
			r.Body.Close()
			codes[i] = r.StatusCode
		})
	}
	wg.Wait()
	for i, c := range codes {
		if want := map[bool]int{true: 404, false: 200}[i == 7]; c != want {
			t.Fatalf("item %d: %d, want %d", i, c, want)
		}
	}
	h.core.mu.Lock()
	defer h.core.mu.Unlock()
	total := 0
	for _, b := range h.core.batches {
		total += b
	}
	if total != n || len(h.core.batches) >= n/2 || h.core.calls["internal/storage/access"] != 0 {
		t.Fatalf("batches %v, single checks %d", h.core.batches, h.core.calls["internal/storage/access"])
	}
}
