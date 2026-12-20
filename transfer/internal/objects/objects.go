// Package objects manages the immutable object area: placement by atomic link, quarantine and
// streaming verification. Physical names are UUIDs issued by Cloudy Core; nothing here ever derives
// a path from client input.
//
// Layout (storage review of 2026-12-12, docs/implementation/STORAGE-LAYOUT.md). Cloudy Core records
// each object's path relative to the storage root and hands it out with the key; this package only
// accepts the forms below, whose file name must be the key itself:
//
//	library/<account>/<YYYY>/<MM>/<DD>/<key>[.<ext>]  photos and videos, by capture date
//	objects/<k[32:34]>/<k[34:36]>/<key>                other files (random tail of the UUIDv7)
//	objects/<k[0:2]>/<k[2:4]>/<key>                    legacy (an empty path), until migrated
//
// derived/ follows the same random-tail sharding; a legacy derived directory is used while it exists.
package objects

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"time"
)

var keyRE = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)

const keyPat = `[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}`

var (
	libraryRE = regexp.MustCompile(`^library/(` + keyPat + `)/([12][0-9]{3})/(0[1-9]|1[0-2])/(0[1-9]|[12][0-9]|3[01])/(` + keyPat + `)(\.[a-z0-9]{1,10})?$`)
	opaqueRE  = regexp.MustCompile(`^objects/([0-9a-f]{2})/([0-9a-f]{2})/(` + keyPat + `)$`)
)

var ErrBadKey = errors.New("invalid object key")
var ErrBadPath = errors.New("invalid object path")

type Store struct{ root string }

func New(root string) *Store { return &Store{root: root} }

func (s *Store) Root() string { return s.root }

func ValidKey(key string) bool { return keyRE.MatchString(key) }

// LegacyRel is the original layout, sharded on the UUIDv7 timestamp (every key of a month in one
// directory). It stays readable; new objects never use it.
func LegacyRel(key string) string { return "objects/" + key[0:2] + "/" + key[2:4] + "/" + key }

// OpaqueRel shards on the last four hex digits, which are random in a UUIDv7.
func OpaqueRel(key string) string { return "objects/" + key[32:34] + "/" + key[34:36] + "/" + key }

// ValidRel reports whether rel is a path this store accepts for key ("" means legacy).
func ValidRel(key, rel string) bool {
	if !ValidKey(key) {
		return false
	}
	if rel == "" {
		return true
	}
	if m := libraryRE.FindStringSubmatch(rel); m != nil {
		return m[5] == key
	}
	if m := opaqueRE.FindStringSubmatch(rel); m != nil {
		return m[3] == key && (rel == LegacyRel(key) || rel == OpaqueRel(key))
	}
	return false
}

// KeyOf returns the key a relative path names, or "" if the path is not an object path.
func KeyOf(rel string) string {
	if m := libraryRE.FindStringSubmatch(rel); m != nil {
		return m[5]
	}
	if m := opaqueRE.FindStringSubmatch(rel); m != nil && ValidRel(m[3], rel) {
		return m[3]
	}
	return ""
}

// Resolve returns the absolute path of an object from its key and recorded relative path.
func (s *Store) Resolve(key, rel string) (string, error) {
	if !ValidKey(key) {
		return "", ErrBadKey
	}
	if !ValidRel(key, rel) {
		return "", ErrBadPath
	}
	if rel == "" {
		rel = LegacyRel(key)
	}
	return filepath.Join(s.root, filepath.FromSlash(rel)), nil
}

// Path returns the legacy path objects/<k[0:2]>/<k[2:4]>/<key> (objects recorded without a path).
func (s *Store) Path(key string) (string, error) { return s.Resolve(key, "") }

// Variants are the derived files the media worker writes (see cloudy-media): file name and type.
var Variants = map[string]struct{ File, Type string }{
	"thumb":   {"thumb.webp", "image/webp"},
	"preview": {"preview.webp", "image/webp"},
	"play":    {"play.mp4", "video/mp4"},      // browser-playable copy of a video the browser cannot play
	"doc":     {"doc.pdf", "application/pdf"}, // PDF rendition of an office document
	"motion":  {"motion.mp4", "video/mp4"},    // short, small, silent hover preview of a video or Live Photo
	"tile":    {"tile.webp", "image/webp"},    // gallery thumbnail in the picture's own proportions (at most 480 px high)
}

// Face thumbnails (cloudy-faces) are a family: face:<16 hex> is derived/<key>/faces/<id>.webp. The id is
// new for every detection, so a cached thumbnail never shows a face from an earlier scan.
var faceVariantRE = regexp.MustCompile(`^face:([0-9a-f]{16})$`)

// VariantFile returns the file (relative to the derived directory) and content type of a variant.
func VariantFile(variant string) (file, contentType string, ok bool) {
	if v, found := Variants[variant]; found {
		return v.File, v.Type, true
	}
	if m := faceVariantRE.FindStringSubmatch(variant); m != nil {
		return filepath.Join("faces", m[1]+".webp"), "image/webp", true
	}
	return "", "", false
}

// DerivedDir returns derived/<k[32:34]>/<k[34:36]>/<key>, the directory of one object's derived
// images, or the legacy derived/<k[0:2]>/<k[2:4]>/<key> while that one exists (not yet migrated).
func (s *Store) DerivedDir(key string) (string, error) {
	if !ValidKey(key) {
		return "", ErrBadKey
	}
	legacy := filepath.Join(s.root, "derived", key[0:2], key[2:4], key)
	if fi, err := os.Lstat(legacy); err == nil && fi.IsDir() {
		return legacy, nil
	}
	return filepath.Join(s.root, "derived", key[32:34], key[34:36], key), nil
}

// LegacyDerivedDir and NewDerivedDir name both locations (migration).
func (s *Store) LegacyDerivedDir(key string) string {
	return filepath.Join(s.root, "derived", key[0:2], key[2:4], key)
}

func (s *Store) NewDerivedDir(key string) string {
	return filepath.Join(s.root, "derived", key[32:34], key[34:36], key)
}

// DerivedPath returns the file of one variant.
func (s *Store) DerivedPath(key, variant string) (string, error) {
	file, _, ok := VariantFile(variant)
	if !ok {
		return "", ErrBadKey
	}
	dir, err := s.DerivedDir(key)
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, file), nil
}

// RemoveDerived deletes an object's derived images (they can always be made again).
func (s *Store) RemoveDerived(key string) error {
	if !ValidKey(key) {
		return ErrBadKey
	}
	if err := os.RemoveAll(s.LegacyDerivedDir(key)); err != nil {
		return err
	}
	return os.RemoveAll(s.NewDerivedDir(key))
}

func (s *Store) QuarantinePath(kind, key string) (string, error) {
	if !ValidKey(key) {
		return "", ErrBadKey
	}
	return filepath.Join(s.root, "quarantine", kind, key), nil
}

// Place hard-links a verified staging file into the object area at the path Cloudy Core chose. The
// link is atomic, cannot overwrite an existing object, and is made durable by fsyncing the directory.
// The staging name is removed only after Cloudy Core has committed the object (store.MarkFinalized),
// so a crash between placement and commit can always be resumed from either name.
func (s *Store) Place(src, key, rel string) error {
	dst, err := s.Resolve(key, rel)
	if err != nil {
		return err
	}
	if err := mkdirSynced(filepath.Dir(dst), s.root); err != nil {
		return err
	}
	if err := syncFile(src); err != nil {
		return err
	}
	if err := os.Link(src, dst); err != nil {
		return err
	}
	return SyncDir(filepath.Dir(dst))
}

// Link gives an object a second name at toRel (relocation). An existing name is never replaced: if
// toRel already names the same file (a retried step) that is success, anything else is an error.
func (s *Store) Link(key, fromRel, toRel string) error {
	src, err := s.Resolve(key, fromRel)
	if err != nil {
		return err
	}
	dst, err := s.Resolve(key, toRel)
	if err != nil {
		return err
	}
	if src == dst {
		return nil
	}
	if same, err := SameFile(src, dst); err == nil && same {
		return nil
	}
	if err := mkdirSynced(filepath.Dir(dst), s.root); err != nil {
		return err
	}
	if err := os.Link(src, dst); err != nil {
		if errors.Is(err, fs.ErrExist) {
			if same, _ := SameFile(src, dst); same {
				return nil
			}
		}
		return err
	}
	return SyncDir(filepath.Dir(dst))
}

// Unlink removes one name of an object, only while another name keeps its bytes (keepRel), and
// removes directories it leaves empty below library/ or objects/.
func (s *Store) Unlink(key, rel, keepRel string) error {
	p, err := s.Resolve(key, rel)
	if err != nil {
		return err
	}
	keep, err := s.Resolve(key, keepRel)
	if err != nil {
		return err
	}
	if p == keep {
		return errors.New("refusing to unlink the only recorded name")
	}
	if _, err := os.Lstat(p); errors.Is(err, fs.ErrNotExist) {
		return nil // already gone: a retried step
	}
	if same, err := SameFile(p, keep); err != nil || !same {
		return errors.New("the kept name is not the same file")
	}
	if err := os.Remove(p); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	if err := SyncDir(filepath.Dir(p)); err != nil {
		return err
	}
	s.pruneEmpty(filepath.Dir(p))
	return nil
}

// pruneEmpty removes empty directories upwards, stopping at the area's top directory.
func (s *Store) pruneEmpty(dir string) {
	for _, top := range []string{filepath.Join(s.root, "library"), filepath.Join(s.root, "objects"), filepath.Join(s.root, "derived")} {
		if !strings.HasPrefix(dir, top+string(filepath.Separator)) {
			continue
		}
		for d := dir; d != top && strings.HasPrefix(d, top); d = filepath.Dir(d) {
			if os.Remove(d) != nil { // not empty (or gone): stop
				return
			}
			_ = SyncDir(filepath.Dir(d))
		}
		return
	}
}

// SameFile reports whether two paths name the same inode.
func SameFile(a, b string) (bool, error) {
	fa, err := os.Lstat(a)
	if err != nil {
		return false, err
	}
	fb, err := os.Lstat(b)
	if err != nil {
		return false, err
	}
	return os.SameFile(fa, fb), nil
}

// Quarantine moves an object out of the served area. Nothing is deleted.
func (s *Store) Quarantine(key, rel, kind string) error {
	src, err := s.Resolve(key, rel)
	if err != nil {
		return err
	}
	dst, err := s.QuarantinePath(kind, key)
	if err != nil {
		return err
	}
	if err := moveSynced(src, dst, filepath.Join(s.root, "quarantine")); err != nil {
		return err
	}
	s.pruneEmpty(filepath.Dir(src))
	return nil
}

// Quarantined reports whether quarantine/<kind>/<key> holds a regular file.
func (s *Store) Quarantined(kind, key string) bool {
	p, err := s.QuarantinePath(kind, key)
	if err != nil {
		return false
	}
	fi, err := os.Lstat(p)
	return err == nil && fi.Mode().IsRegular()
}

// QuarantineFile moves any file (for example a staging file) into quarantine/<kind>/<name>.
func (s *Store) QuarantineFile(src, kind, name string) error {
	if !ValidKey(name) {
		return ErrBadKey
	}
	return moveSynced(src, filepath.Join(s.root, "quarantine", kind, name), filepath.Join(s.root, "quarantine"))
}

// Delete permanently removes an object from the served area (a file its owner deleted for good,
// D-150). An object that is already gone counts as deleted, so a retried deletion is harmless.
func (s *Store) Delete(key, rel string) error {
	p, err := s.Resolve(key, rel)
	if err != nil {
		return err
	}
	if err := os.Remove(p); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	if err := SyncDir(filepath.Dir(p)); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	s.pruneEmpty(filepath.Dir(p))
	return nil
}

// PurgeQuarantined permanently deletes a quarantined object (garbage collection, after the
// retention period).
func (s *Store) PurgeQuarantined(kind, key string) error {
	p, err := s.QuarantinePath(kind, key)
	if err != nil {
		return err
	}
	if err := os.Remove(p); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	return nil
}

func moveSynced(src, dst, base string) error {
	if err := mkdirSynced(filepath.Dir(dst), base); err != nil {
		return err
	}
	if _, err := os.Lstat(dst); err == nil {
		dst = dst + "." + time.Now().UTC().Format("20060102T150405.000000000")
	}
	if err := os.Rename(src, dst); err != nil {
		return err
	}
	if err := SyncDir(filepath.Dir(dst)); err != nil {
		return err
	}
	return SyncDir(filepath.Dir(src))
}

// HashFile streams a file through SHA-256 with a fixed 1 MiB buffer (bounded memory).
func HashFile(path string) (string, int64, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", 0, err
	}
	defer f.Close()
	h := sha256.New()
	n, err := io.CopyBuffer(h, f, make([]byte, 1<<20))
	if err != nil {
		return "", n, err
	}
	return hex.EncodeToString(h.Sum(nil)), n, nil
}

// Object is one file of the object area found by Walk.
type Object struct {
	Key     string
	Rel     string
	ModTime time.Time
}

// Walk streams every object file under objects/ and library/ in lexical order, without collecting
// them (bounded memory). Files that are not object paths are skipped; symlinks are never followed.
func (s *Store) Walk(fn func(Object) error) error {
	for _, top := range []string{"library", "objects"} {
		root := filepath.Join(s.root, top)
		err := filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
			if err != nil {
				if errors.Is(err, fs.ErrNotExist) && p == root {
					return nil
				}
				return err
			}
			if !d.Type().IsRegular() {
				return nil
			}
			rel, err := filepath.Rel(s.root, p)
			if err != nil {
				return nil
			}
			rel = filepath.ToSlash(rel)
			key := KeyOf(rel)
			if key == "" {
				return nil
			}
			info, err := d.Info()
			if err != nil {
				return nil // removed meanwhile
			}
			return fn(Object{Key: key, Rel: rel, ModTime: info.ModTime()})
		})
		if err != nil {
			return err
		}
	}
	return nil
}

// Keys lists the object keys present on disk (tests and small areas; the scan uses Walk).
func (s *Store) Keys() ([]string, error) {
	var keys []string
	err := s.Walk(func(o Object) error { keys = append(keys, o.Key); return nil })
	return keys, err
}

// QuarantineKinds are the quarantine subdirectories (reason a file was set aside).
var QuarantineKinds = []string{"gc", "orphans", "refused", "integrity"}

// WalkQuarantine streams the files of every quarantine kind: kind, file name, the key it starts with
// and the time it was quarantined (inode change time).
func (s *Store) WalkQuarantine(fn func(kind, name, key string, changed time.Time) error) error {
	for _, kind := range QuarantineKinds {
		dir := filepath.Join(s.root, "quarantine", kind)
		entries, err := os.ReadDir(dir)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return err
		}
		for _, e := range entries {
			if !e.Type().IsRegular() || len(e.Name()) < 36 || !ValidKey(e.Name()[:36]) {
				continue
			}
			info, err := e.Info()
			if err != nil {
				continue
			}
			if err := fn(kind, e.Name(), e.Name()[:36], ChangeTime(info)); err != nil {
				return err
			}
		}
	}
	return nil
}

// PurgeQuarantinedName deletes one quarantined file by its name (key, optionally with the suffix a
// second quarantine of the same key gets).
func (s *Store) PurgeQuarantinedName(kind, name string) error {
	known := false
	for _, k := range QuarantineKinds {
		known = known || k == kind
	}
	if !known || len(name) < 36 || !ValidKey(name[:36]) || strings.ContainsAny(name, "/\\") || strings.Contains(name, "..") {
		return ErrBadKey
	}
	p := filepath.Join(s.root, "quarantine", kind, name)
	if err := os.Remove(p); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	return SyncDir(filepath.Dir(p))
}

// MigrateResult reports a derived-file migration.
type MigrateResult struct {
	Moved       int `json:"moved"`
	Merged      int `json:"merged"`
	EmptyPruned int `json:"empty_dirs_removed"`
}

// MigrateDerived renames every legacy derived directory to the random-tail sharding (one rename each,
// same file system), merging into an existing new directory without replacing any file, then removes
// shard directories left empty under derived/ and objects/. tick is called between directories (the
// caller renews its hold there).
func (s *Store) MigrateDerived(tick func() error) (MigrateResult, error) {
	var r MigrateResult
	top := filepath.Join(s.root, "derived")
	err := forShards(top, func(dir string) error {
		entries, err := os.ReadDir(dir)
		if err != nil {
			return err
		}
		for _, e := range entries {
			key := e.Name()
			if !e.IsDir() || !ValidKey(key) || filepath.Join(top, key[0:2], key[2:4]) != dir {
				continue // not a legacy directory (already migrated, or a coincidence of both shardings)
			}
			if err := tick(); err != nil {
				return err
			}
			legacy, dst := filepath.Join(dir, key), s.NewDerivedDir(key)
			if legacy == dst {
				continue
			}
			if _, err := os.Lstat(dst); err == nil {
				if err := mergeDir(legacy, dst); err != nil {
					return err
				}
				if err := os.RemoveAll(legacy); err != nil { // every file now has a name in dst
					return err
				}
				r.Merged++
				continue
			}
			if err := mkdirSynced(filepath.Dir(dst), top); err != nil {
				return err
			}
			if err := os.Rename(legacy, dst); err != nil {
				return err
			}
			_ = SyncDir(filepath.Dir(dst))
			_ = SyncDir(dir)
			r.Moved++
		}
		return nil
	})
	if err != nil {
		return r, err
	}
	for _, area := range []string{"derived", "objects", "library"} {
		r.EmptyPruned += pruneEmptyTree(filepath.Join(s.root, area))
	}
	return r, nil
}

// forShards calls fn for every derived/<xx>/<yy> shard directory.
func forShards(top string, fn func(dir string) error) error {
	first, err := os.ReadDir(top)
	if err != nil {
		return err
	}
	for _, a := range first {
		if !a.IsDir() || len(a.Name()) != 2 {
			continue
		}
		second, err := os.ReadDir(filepath.Join(top, a.Name()))
		if err != nil {
			return err
		}
		for _, b := range second {
			if b.IsDir() && len(b.Name()) == 2 {
				if err := fn(filepath.Join(top, a.Name(), b.Name())); err != nil {
					return err
				}
			}
		}
	}
	return nil
}

// mergeDir gives every file of src a name in dst (a hard link) unless dst already has one.
func mergeDir(src, dst string) error {
	return filepath.WalkDir(src, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(src, p)
		target := filepath.Join(dst, rel)
		if d.IsDir() {
			return os.MkdirAll(target, 0o700)
		}
		if !d.Type().IsRegular() {
			return nil
		}
		if _, err := os.Lstat(target); err == nil {
			return nil // the newer file wins; the legacy one goes with its directory below
		}
		return os.Link(p, target)
	})
}

// pruneEmptyTree removes empty directories below top (never top itself, never a file), bottom-up. Workers' own
// folders (.work, .scanpages) are left alone: a worker may be about to publish into them.
func pruneEmptyTree(top string) int {
	removed := 0
	var walk func(dir string) bool
	walk = func(dir string) bool {
		entries, err := os.ReadDir(dir)
		if err != nil {
			return false
		}
		empty := true
		for _, e := range entries {
			if e.IsDir() && e.Type()&fs.ModeSymlink == 0 && !strings.HasPrefix(e.Name(), ".") {
				if !walk(filepath.Join(dir, e.Name())) {
					empty = false
				}
			} else {
				empty = false
			}
		}
		if empty && dir != top && os.Remove(dir) == nil {
			removed++
			return true
		}
		return false
	}
	walk(top)
	return removed
}

// ChangeTime is when a file's inode last changed (a rename into quarantine sets it).
func ChangeTime(fi fs.FileInfo) time.Time {
	if st, ok := fi.Sys().(*syscall.Stat_t); ok {
		return time.Unix(int64(st.Ctim.Sec), int64(st.Ctim.Nsec))
	}
	return fi.ModTime()
}

// ScrubResult reports a verification pass over objects with known size and SHA-256.
type ScrubResult struct {
	Checked  int      `json:"checked"`
	Bytes    int64    `json:"bytes"`
	Missing  []string `json:"missing"`
	Mismatch []string `json:"mismatch"`
}

type Expected struct {
	Key    string `json:"key"`
	Path   string `json:"path,omitempty"`
	Size   int64  `json:"size"`
	SHA256 string `json:"sha256"`
}

func (s *Store) Scrub(expected []Expected) ScrubResult {
	r := ScrubResult{Missing: []string{}, Mismatch: []string{}}
	for _, e := range expected {
		p, err := s.Resolve(e.Key, e.Path)
		if err != nil {
			r.Mismatch = append(r.Mismatch, e.Key)
			continue
		}
		sum, n, err := HashFile(p)
		r.Checked++
		r.Bytes += n
		switch {
		case errors.Is(err, fs.ErrNotExist):
			r.Missing = append(r.Missing, e.Key)
		case err != nil || n != e.Size || sum != e.SHA256:
			r.Mismatch = append(r.Mismatch, e.Key)
		}
	}
	return r
}

func mkdirSynced(dir, base string) error {
	if _, err := os.Stat(dir); err == nil {
		return nil
	}
	parent := filepath.Dir(dir)
	if dir != base && parent != dir {
		if err := mkdirSynced(parent, base); err != nil {
			return err
		}
	}
	if err := os.Mkdir(dir, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
		return err
	}
	return SyncDir(parent)
}

func syncFile(path string) error {
	f, err := os.OpenFile(path, os.O_RDWR, 0)
	if err != nil {
		return err
	}
	defer f.Close()
	return f.Sync()
}

func SyncDir(dir string) error {
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}
