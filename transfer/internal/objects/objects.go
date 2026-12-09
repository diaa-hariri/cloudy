// Package objects manages the immutable object area: placement by atomic rename, quarantine and
// streaming verification. Physical names are UUIDs issued by Cloudy Core; nothing here ever derives
// a path from client input.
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
	"time"
)

var keyRE = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)

var ErrBadKey = errors.New("invalid object key")

type Store struct{ root string }

func New(root string) *Store { return &Store{root: root} }

func ValidKey(key string) bool { return keyRE.MatchString(key) }

// Path returns objects/<k[0:2]>/<k[2:4]>/<key>.
func (s *Store) Path(key string) (string, error) {
	if !ValidKey(key) {
		return "", ErrBadKey
	}
	return filepath.Join(s.root, "objects", key[0:2], key[2:4], key), nil
}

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

// DerivedDir returns derived/<k[0:2]>/<k[2:4]>/<key>, the directory of one object's derived images.
func (s *Store) DerivedDir(key string) (string, error) {
	if !ValidKey(key) {
		return "", ErrBadKey
	}
	return filepath.Join(s.root, "derived", key[0:2], key[2:4], key), nil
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
	dir, err := s.DerivedDir(key)
	if err != nil {
		return err
	}
	return os.RemoveAll(dir)
}

func (s *Store) QuarantinePath(kind, key string) (string, error) {
	if !ValidKey(key) {
		return "", ErrBadKey
	}
	return filepath.Join(s.root, "quarantine", kind, key), nil
}

// Place hard-links a verified staging file into the object area. The link is atomic, cannot
// overwrite an existing object, and is made durable by fsyncing the directory. The staging name is
// removed only after Cloudy Core has committed the object (store.MarkFinalized), so a crash between
// placement and commit can always be resumed from either name.
func (s *Store) Place(src, key string) error {
	dst, err := s.Path(key)
	if err != nil {
		return err
	}
	if err := mkdirSynced(filepath.Dir(dst), filepath.Join(s.root, "objects")); err != nil {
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

// Quarantine moves an object out of the served area. Nothing is deleted.
func (s *Store) Quarantine(key, kind string) error {
	src, err := s.Path(key)
	if err != nil {
		return err
	}
	dst, err := s.QuarantinePath(kind, key)
	if err != nil {
		return err
	}
	return moveSynced(src, dst, filepath.Join(s.root, "quarantine"))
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
func (s *Store) Delete(key string) error {
	p, err := s.Path(key)
	if err != nil {
		return err
	}
	if err := os.Remove(p); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	return SyncDir(filepath.Dir(p))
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

// Keys lists the object keys present on disk.
func (s *Store) Keys() ([]string, error) {
	var keys []string
	root := filepath.Join(s.root, "objects")
	err := filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.Type().IsRegular() && ValidKey(d.Name()) {
			keys = append(keys, d.Name())
		}
		return nil
	})
	return keys, err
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
	Size   int64  `json:"size"`
	SHA256 string `json:"sha256"`
}

func (s *Store) Scrub(expected []Expected) ScrubResult {
	r := ScrubResult{Missing: []string{}, Mismatch: []string{}}
	for _, e := range expected {
		p, err := s.Path(e.Key)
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
