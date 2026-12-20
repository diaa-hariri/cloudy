package service

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func fileSum(t *testing.T, p string) string {
	t.Helper()
	b, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])
}

// New uploads land at the name Core chose (library/<account>/<date>/<key>.<ext>); an existing
// installation's legacy objects keep working, and both are moved without changing a byte.
func TestUploadsLandWhereCoreRecordsAndMovesKeepTheBytes(t *testing.T) {
	h := newHarness(t, nil)
	ctx := context.Background()
	data := randBytes(200_000)
	id, tok := h.create("alice", int64(len(data)), "")
	r := h.patch(id, tok, 0, data)
	ref := r.Header.Get("Cloudy-Ref-Id")
	b := h.core.blobs[h.core.sessions[id].Blob]
	if !strings.HasPrefix(b.Path, "library/"+accountOf("alice")+"/2024/02/29/") {
		t.Fatalf("recorded path %q", b.Path)
	}
	placed := filepath.Join(h.root, filepath.FromSlash(b.Path))
	want := fileSum(t, placed)
	if want != digest(data) {
		t.Fatal("placed bytes differ")
	}

	// A link issued before a move keeps working through the move and after the old name is gone.
	dl := h.download(ref, b.Key, int64(len(data)), time.Minute)
	b.Target = "library/" + accountOf("alice") + "/2023/07/14/" + b.Key + ".jpg"
	res := h.svc.Relocate(ctx)
	if res["linked"] != 1 || b.Prev == "" || b.Path != "library/"+accountOf("alice")+"/2023/07/14/"+b.Key+".jpg" {
		t.Fatalf("link step: %v %+v", res, b)
	}
	res = h.svc.Relocate(ctx) // the fake has no grace period: the old name goes now
	if res["unlinked"] != 1 || b.Prev != "" {
		t.Fatalf("unlink step: %v %+v", res, b)
	}
	if _, err := os.Stat(placed); !os.IsNotExist(err) {
		t.Fatal("old name left")
	}
	if _, err := os.Stat(filepath.Dir(placed)); !os.IsNotExist(err) {
		t.Fatal("empty day directory left")
	}
	if got := fileSum(t, filepath.Join(h.root, filepath.FromSlash(b.Path))); got != want {
		t.Fatal("bytes changed by the move")
	}
	resp := h.do("GET", DownloadsPath+dl, nil, nil)
	got, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != 200 || !bytes.Equal(got, data) {
		t.Fatalf("download after the move: %d", resp.StatusCode)
	}
}

func TestLegacyInstallationsKeepWorkingAndMigrate(t *testing.T) {
	h := newHarness(t, nil)
	h.core.legacy = true
	ctx := context.Background()
	data := randBytes(50_000)
	id, tok := h.create("bob", int64(len(data)), "")
	r := h.patch(id, tok, 0, data)
	ref := r.Header.Get("Cloudy-Ref-Id")
	b := h.core.blobs[h.core.sessions[id].Blob]
	legacy := filepath.Join(h.root, "objects", b.Key[0:2], b.Key[2:4], b.Key)
	if b.Path != "" || fileSum(t, legacy) != digest(data) {
		t.Fatal("legacy placement")
	}
	resp := h.do("GET", DownloadsPath+h.download(ref, b.Key, int64(len(data)), time.Minute), nil, nil)
	resp.Body.Close()
	if resp.StatusCode != 200 {
		t.Fatalf("legacy download: %d", resp.StatusCode)
	}
	// Migration: Core records the target, transfer links, Core switches, transfer unlinks.
	b.Target = "library/" + accountOf("bob") + "/2019/05/04/" + b.Key + ".heic"
	h.svc.Relocate(ctx)
	h.svc.Relocate(ctx)
	if b.Path != b.Target && b.Path != "library/"+accountOf("bob")+"/2019/05/04/"+b.Key+".heic" {
		t.Fatalf("not migrated: %+v", b)
	}
	if _, err := os.Stat(legacy); !os.IsNotExist(err) {
		t.Fatal("legacy name left")
	}
	if fileSum(t, filepath.Join(h.root, filepath.FromSlash(b.Path))) != digest(data) {
		t.Fatal("bytes changed")
	}
	// Rollback is the same move back to the legacy name.
	b.Target = "objects/" + b.Key[0:2] + "/" + b.Key[2:4] + "/" + b.Key
	h.svc.Relocate(ctx)
	h.svc.Relocate(ctx)
	if fileSum(t, legacy) != digest(data) {
		t.Fatal("rollback")
	}
}

// A crash between the link and Core's switch leaves a second name nobody records: the scan removes
// it when it is the same file, and never touches it while the recorded name is missing.
func TestOrphanScanHandlesStrayNamesAndPagesBeyondCoresLimit(t *testing.T) {
	h := newHarness(t, nil)
	ctx := context.Background()
	data := randBytes(1000)
	id, tok := h.create("alice", int64(len(data)), "")
	h.patch(id, tok, 0, data).Body.Close()
	b := h.core.blobs[h.core.sessions[id].Blob]
	stray := "library/" + accountOf("alice") + "/2001/01/01/" + b.Key + ".jpg"
	if err := h.svc.objects.Link(b.Key, b.Path, stray); err != nil {
		t.Fatal(err)
	}
	// 1500 unknown files: more than one page (Core takes at most 1000 per call).
	for i := 0; i < 1500; i++ {
		k := uuid4()
		p := filepath.Join(h.root, "objects", k[32:34], k[34:36], k)
		_ = os.MkdirAll(filepath.Dir(p), 0o700)
		_ = os.WriteFile(p, []byte("x"), 0o600)
	}
	res := h.svc.OrphanScan(ctx)
	if res["error"] != nil || res["quarantined"] != 1500 || res["removed_names"] != 1 || len(h.core.orphans) != 1500 {
		t.Fatalf("scan: %v (orphans %d)", res, len(h.core.orphans))
	}
	if p, _ := h.svc.objects.Resolve(b.Key, stray); fileExistsAt(p) {
		t.Fatal("stray name left")
	}
	if fileSum(t, filepath.Join(h.root, filepath.FromSlash(b.Path))) != digest(data) {
		t.Fatal("recorded file touched")
	}
	if b.State != "committed" {
		t.Fatal("live object reported missing")
	}
	// The recorded file disappears: it is reported missing; a different file under another name is
	// kept in place, never moved away.
	other := "objects/" + b.Key[32:34] + "/" + b.Key[34:36] + "/" + b.Key
	op, _ := h.svc.objects.Resolve(b.Key, other)
	_ = os.MkdirAll(filepath.Dir(op), 0o700)
	_ = os.WriteFile(op, data, 0o600)
	_ = os.Remove(filepath.Join(h.root, filepath.FromSlash(b.Path)))
	res = h.svc.OrphanScan(ctx)
	if res["missing"] != 1 || !fileExistsAt(op) {
		t.Fatalf("missing: %v", res)
	}
	// Files younger than Core's minimum age are not judged.
	h.core.minAge = 3600
	k := uuid4()
	p := filepath.Join(h.root, "objects", k[32:34], k[34:36], k)
	_ = os.MkdirAll(filepath.Dir(p), 0o700)
	_ = os.WriteFile(p, []byte("new"), 0o600)
	h.svc.OrphanScan(ctx)
	if !fileExistsAt(p) {
		t.Fatal("a recent file was quarantined")
	}
}

func TestQuarantineExpiresUngovernedFilesAfterRetention(t *testing.T) {
	h := newHarness(t, nil)
	ctx := context.Background()
	data := randBytes(800)
	id, tok := h.create("alice", int64(len(data)), "")
	h.patch(id, tok, 0, data).Body.Close()
	live := h.core.blobs[h.core.sessions[id].Blob]
	orphan, recent := uuid4(), uuid4()
	put := func(kind, name string) string {
		p := filepath.Join(h.root, "quarantine", kind, name)
		_ = os.MkdirAll(filepath.Dir(p), 0o700)
		_ = os.WriteFile(p, []byte("q"), 0o600)
		return p
	}
	old := put("orphans", orphan)
	liveCopy := put("integrity", live.Key)
	fresh := put("orphans", recent)
	res := h.svc.ExpireQuarantine(ctx) // within the retention period: nothing goes
	if res["error"] != nil || res["purged"] != 0 || !fileExistsAt(old) || !fileExistsAt(fresh) {
		t.Fatalf("purged within retention: %v", res)
	}
	quarantineNow = func() time.Time { return time.Now().Add(8 * 24 * time.Hour) }
	defer func() { quarantineNow = time.Now }()
	res = h.svc.ExpireQuarantine(ctx)
	if res["error"] != nil || fileExistsAt(old) || fileExistsAt(fresh) {
		t.Fatalf("ungoverned files past retention kept: %v", res)
	}
	if !fileExistsAt(liveCopy) || res["reported"] != 1 || len(h.core.quarantine) < 1 {
		t.Fatalf("possible only copy of a live object not kept and reported: %v", res)
	}
}
