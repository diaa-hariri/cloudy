package service

import (
	"archive/zip"
	"bytes"
	"io"
	"os"
	"path/filepath"
	"testing"
	"time"

	"cloudy/transfer/internal/tokens"
)

func (h *harness) archive(id, device string, ttl time.Duration) string {
	return tokens.Sign(h.priv, tokens.Archive{Typ: "archive", ID: id, User: "alice", Device: device, Epoch: 1,
		Session: "s-" + device, Name: "Holiday.zip", Expires: time.Now().Add(ttl).Unix()})
}

func (h *harness) object(content string) string {
	key := uuid4()
	dir := filepath.Join(h.root, "objects", key[0:2], key[2:4])
	if err := os.MkdirAll(dir, 0o700); err != nil {
		h.t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, key), []byte(content), 0o600); err != nil {
		h.t.Fatal(err)
	}
	return key
}

func TestArchives(t *testing.T) {
	h := newHarness(t, nil)
	a, b := h.object("first file"), h.object("second, a little longer")
	id := uuid4()
	h.core.mu.Lock()
	h.core.archives[id] = []map[string]any{
		{"key": a, "size": 10, "path": "Holiday/a.txt", "modified": 1700000000},
		{"key": b, "size": 23, "path": "Holiday/Day 2/b.txt", "modified": 0},
	}
	h.core.mu.Unlock()

	r := h.do("GET", ArchivesPath+h.archive(id, "d", time.Hour), nil, nil)
	body, _ := io.ReadAll(r.Body)
	if r.StatusCode != 200 || r.Header.Get("Content-Type") != "application/zip" {
		t.Fatalf("archive: %d %q", r.StatusCode, body)
	}
	if cd := r.Header.Get("Content-Disposition"); cd != `attachment; filename=Holiday.zip` {
		t.Fatalf("disposition: %q", cd)
	}
	zr, err := zip.NewReader(bytes.NewReader(body), int64(len(body)))
	if err != nil || len(zr.File) != 2 {
		t.Fatalf("zip: %v", err)
	}
	for i, want := range []struct{ name, content string }{{"Holiday/a.txt", "first file"}, {"Holiday/Day 2/b.txt", "second, a little longer"}} {
		f := zr.File[i]
		rc, err := f.Open()
		if err != nil {
			t.Fatal(err)
		}
		got, _ := io.ReadAll(rc)
		rc.Close()
		if f.Name != want.name || string(got) != want.content || f.Method != zip.Store {
			t.Fatalf("entry %d: %q %q method %d", i, f.Name, got, f.Method)
		}
	}
	if !zr.File[0].Modified.Equal(time.Unix(1700000000, 0)) {
		t.Fatalf("modified: %v", zr.File[0].Modified)
	}

	cases := map[string]struct {
		tok  string
		want int
	}{
		"expired":        {h.archive(id, "d", -time.Minute), 403},
		"unknown":        {h.archive(uuid4(), "d", time.Hour), 404},
		"download token": {h.download(uuid4(), a, 10, time.Hour), 403},
	}
	for name, c := range cases {
		if r := h.do("GET", ArchivesPath+c.tok, nil, nil); r.StatusCode != c.want {
			t.Fatalf("%s: %d", name, r.StatusCode)
		}
	}
	if r := h.do("POST", ArchivesPath+h.archive(id, "d", time.Hour), nil, nil); r.StatusCode != 405 {
		t.Fatalf("POST: %d", r.StatusCode)
	}
	// Signing the device out ends the link.
	h.core.mu.Lock()
	h.core.revoked["d"] = true
	h.core.mu.Unlock()
	if r := h.do("GET", ArchivesPath+h.archive(id, "d", time.Hour), nil, nil); r.StatusCode != 403 {
		t.Fatalf("revoked device: %d", r.StatusCode)
	}
	// A damaged store fails before the first byte, never with a truncated archive.
	h.core.mu.Lock()
	h.core.archives[id][1]["size"] = 99
	h.core.mu.Unlock()
	if r := h.do("GET", ArchivesPath+h.archive(id, "e", time.Hour), nil, nil); r.StatusCode != 500 {
		t.Fatalf("size mismatch: %d", r.StatusCode)
	}
}
