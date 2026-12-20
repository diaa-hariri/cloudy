package objects

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"testing"
)

const k = "019b1f2e-3c4d-7a5b-8c6d-0123456789ab"
const acct = "6f1c2a3b-4d5e-4f60-8a7b-9c0d1e2f3a4b"

func TestOnlyRecordedLayoutsAreAccepted(t *testing.T) {
	good := []string{
		"",
		"objects/01/9b/" + k, // legacy
		"objects/89/ab/" + k, // random tail
		"library/" + acct + "/2024/02/29/" + k + ".heic", // by capture date
		"library/" + acct + "/1999/12/31/" + k,           // no extension
	}
	for _, rel := range good {
		if !ValidRel(k, rel) {
			t.Errorf("refused %q", rel)
		}
	}
	bad := []string{
		"objects/aa/bb/" + k,                                 // neither scheme
		"library/" + acct + "/2024/13/01/" + k + ".jpg",      // month
		"library/" + acct + "/2024/02/29/" + k + ".JPG",      // upper case
		"library/" + acct + "/2024/02/29/other.jpg",          // file name is not the key
		"library/" + acct + "/2024/02/29/" + k + ".jpg/x",    // deeper
		"library/../etc/2024/02/29/" + k,                     // traversal
		"/library/" + acct + "/2024/02/29/" + k,              // absolute
		"library/" + acct + "/2024/02/29/../" + k,            // dot segments
		"library/alice@example.com/2024/02/29/" + k + ".jpg", // not an account id
		"library/" + acct + "/2024/02/29/" + k + ".tar.gz",   // two extensions
	}
	for _, rel := range bad {
		if ValidRel(k, rel) {
			t.Errorf("accepted %q", rel)
		}
	}
	if ValidRel("../"+k, "") {
		t.Error("accepted a bad key")
	}
}

func TestLinkUnlinkNeverLoseTheBytes(t *testing.T) {
	root := t.TempDir()
	s := New(root)
	from, to := "objects/01/9b/"+k, "library/"+acct+"/2024/02/29/"+k+".jpg"
	src, _ := s.Resolve(k, from)
	_ = os.MkdirAll(filepath.Dir(src), 0o700)
	_ = os.WriteFile(src, []byte("original"), 0o600)
	if err := s.Link(k, from, to); err != nil {
		t.Fatal(err)
	}
	if err := s.Link(k, from, to); err != nil { // retried step
		t.Fatal("retry:", err)
	}
	dst, _ := s.Resolve(k, to)
	if same, _ := SameFile(src, dst); !same {
		t.Fatal("not the same file")
	}
	if err := s.Unlink(k, to, to); err == nil {
		t.Fatal("removed the only recorded name")
	}
	if err := s.Unlink(k, from, to); err != nil {
		t.Fatal(err)
	}
	if err := s.Unlink(k, from, to); err != nil { // retried step
		t.Fatal("retry:", err)
	}
	if b, _ := os.ReadFile(dst); string(b) != "original" {
		t.Fatal("bytes changed")
	}
	if _, err := os.Stat(filepath.Join(root, "objects", "01")); !os.IsNotExist(err) {
		t.Fatal("empty legacy directories left behind")
	}
	// A different file already at the target is never replaced.
	other := "objects/89/ab/" + k
	op, _ := s.Resolve(k, other)
	_ = os.MkdirAll(filepath.Dir(op), 0o700)
	_ = os.WriteFile(op, []byte("different"), 0o600)
	if err := s.Link(k, to, other); err == nil {
		t.Fatal("overwrote an existing file")
	}
	if b, _ := os.ReadFile(op); string(b) != "different" {
		t.Fatal("existing file changed")
	}
	if err := s.Unlink(k, other, to); err == nil {
		t.Fatal("removed a name that is not the kept file")
	}
}

func TestWalkFindsBothLayoutsAndSkipsForeignFiles(t *testing.T) {
	root := t.TempDir()
	s := New(root)
	k2 := "019b1f2e-3c4d-7a5b-8c6d-ffffffff00cd"
	for _, rel := range []string{"objects/01/9b/" + k, "library/" + acct + "/2024/02/29/" + k2 + ".mov", "library/" + acct + "/notes.txt"} {
		p := filepath.Join(root, filepath.FromSlash(rel))
		_ = os.MkdirAll(filepath.Dir(p), 0o700)
		_ = os.WriteFile(p, []byte("x"), 0o600)
	}
	_ = os.Symlink("/etc/passwd", filepath.Join(root, "library", acct, "2024", "02", "29", "019b1f2e-3c4d-7a5b-8c6d-ffffffff00ce.jpg"))
	var got []string
	if err := s.Walk(func(o Object) error { got = append(got, o.Rel); return nil }); err != nil {
		t.Fatal(err)
	}
	if len(got) != 2 {
		t.Fatalf("walk: %v", got)
	}
}

func TestDerivedDirKeepsLegacyUntilMigrated(t *testing.T) {
	root := t.TempDir()
	s := New(root)
	d, _ := s.DerivedDir(k)
	if d != filepath.Join(root, "derived", "89", "ab", k) {
		t.Fatalf("new derived dir: %s", d)
	}
	_ = os.MkdirAll(s.LegacyDerivedDir(k), 0o700)
	if d, _ := s.DerivedDir(k); d != s.LegacyDerivedDir(k) {
		t.Fatal("legacy derived dir ignored")
	}
	_ = os.MkdirAll(s.NewDerivedDir(k), 0o700)
	if err := s.RemoveDerived(k); err != nil {
		t.Fatal(err)
	}
	for _, p := range []string{s.LegacyDerivedDir(k), s.NewDerivedDir(k)} {
		if _, err := os.Stat(p); !os.IsNotExist(err) {
			t.Fatal("derived dir left:", p)
		}
	}
}

func TestMigrateDerivedMovesMergesAndPrunes(t *testing.T) {
	root := t.TempDir()
	s := New(root)
	k2 := "019b1f2e-3c4d-7a5b-8c6d-0123456700cd"
	for _, key := range []string{k, k2} {
		_ = os.MkdirAll(filepath.Join(s.LegacyDerivedDir(key), "faces"), 0o700)
		_ = os.WriteFile(filepath.Join(s.LegacyDerivedDir(key), "thumb.webp"), []byte("old "+key), 0o600)
		_ = os.WriteFile(filepath.Join(s.LegacyDerivedDir(key), "faces", "a.webp"), []byte("face"), 0o600)
	}
	// k2 already has a new directory with a newer thumbnail: merged, nothing replaced.
	_ = os.MkdirAll(s.NewDerivedDir(k2), 0o700)
	_ = os.WriteFile(filepath.Join(s.NewDerivedDir(k2), "thumb.webp"), []byte("new"), 0o600)
	_ = os.MkdirAll(filepath.Join(root, "derived", "01", "a2"), 0o700) // an empty preallocated shard
	_ = os.MkdirAll(filepath.Join(root, "objects", "01", "a2"), 0o700)
	ticks := 0
	r, err := s.MigrateDerived(func() error { ticks++; return nil })
	if err != nil || r.Moved != 1 || r.Merged != 1 || ticks != 2 {
		t.Fatalf("%+v %v ticks %d", r, err, ticks)
	}
	if b, _ := os.ReadFile(filepath.Join(s.NewDerivedDir(k), "faces", "a.webp")); string(b) != "face" {
		t.Fatal("moved directory content")
	}
	if b, _ := os.ReadFile(filepath.Join(s.NewDerivedDir(k2), "thumb.webp")); string(b) != "new" {
		t.Fatal("merge replaced a file")
	}
	if b, _ := os.ReadFile(filepath.Join(s.NewDerivedDir(k2), "faces", "a.webp")); string(b) != "face" {
		t.Fatal("merge lost a file")
	}
	for _, p := range []string{filepath.Join(root, "derived", "01"), filepath.Join(root, "objects", "01")} {
		if _, err := os.Stat(p); !os.IsNotExist(err) {
			t.Fatal("empty shard directories left:", p)
		}
	}
	if d, _ := s.DerivedDir(k); d != s.NewDerivedDir(k) {
		t.Fatal("resolution after migration")
	}
	if r2, _ := s.MigrateDerived(func() error { return nil }); r2.Moved != 0 || r2.Merged != 0 {
		t.Fatal("not idempotent")
	}
}

func TestQuarantinedRecognisesAMovedFile(t *testing.T) {
	s := New(t.TempDir())
	rel := OpaqueRel(k)
	p, _ := s.Resolve(k, rel)
	_ = os.MkdirAll(filepath.Dir(p), 0o700)
	_ = os.WriteFile(p, []byte("x"), 0o600)
	if s.Quarantined("gc", k) {
		t.Fatal("not yet")
	}
	if err := s.Quarantine(k, rel, "gc"); err != nil {
		t.Fatal(err)
	}
	if err := s.Quarantine(k, rel, "gc"); !errors.Is(err, fs.ErrNotExist) || !s.Quarantined("gc", k) {
		t.Fatal("a repeated quarantine must be recognisable", err)
	}
}
