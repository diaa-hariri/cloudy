// Package guard verifies, before every storage operation, that Cloudy's storage root is the
// expected external filesystem and that it is usable. It never repairs anything: any doubt makes
// writes (and, when identity is in doubt, reads) fail closed.
package guard

import (
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
)

// Areas of the storage root. Each must exist, be a directory owned by this process's user and
// be private to it (no group or other permissions).
var Areas = []string{"staging", "objects", "library", "derived", "tmp", "quarantine"}

// EnsureArea creates a missing storage area added by an upgrade (library/ since 2026-12-12). It never
// follows a link: Mkdir fails if anything, a symbolic link included, already has the name, and the
// root must carry this installation's marker.
func (g *Guard) EnsureArea(area string) error {
	if _, err := g.readMarker(); err != nil {
		return err
	}
	p := filepath.Join(g.root, area)
	if _, err := os.Lstat(p); err == nil {
		return nil
	}
	if err := os.Mkdir(p, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
		return err
	}
	d, err := os.Open(g.root)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}

const (
	MarkerFile      = ".cloudy-storage-id"
	ext4SuperMagic  = 0xEF53
	stRdonly        = 0x1
	markerCacheTime = 5 * time.Second
)

var (
	ErrUnavailable  = errors.New("storage_unavailable")
	ErrReadOnly     = errors.New("storage_read_only")
	ErrInsufficient = errors.New("insufficient_storage")
)

// Marker is written once by `cloudy.sh storage-init` after the host has verified the mount.
type Marker struct {
	StorageID string `json:"storage_id"`
	FSUUID    string `json:"fs_uuid"`
	Purpose   string `json:"purpose"`
	Created   string `json:"created"`
}

type Status struct {
	Ready      bool   `json:"ready"`
	Writable   bool   `json:"writable"`
	Reason     string `json:"reason,omitempty"`
	Detail     string `json:"detail,omitempty"`
	StorageID  string `json:"storage_id,omitempty"`
	FSUUID     string `json:"fs_uuid"`
	TotalBytes uint64 `json:"total_bytes"`
	FreeBytes  uint64 `json:"free_bytes"`
	FloorBytes uint64 `json:"floor_bytes"`
	// UsedBytes: blocks in use on the filesystem (everything, not only Cloudy). ReservedBytes: blocks
	// ext4 keeps for root (free, but not available to Cloudy). Total = used + reserved + free.
	UsedBytes     uint64    `json:"used_bytes"`
	ReservedBytes uint64    `json:"reserved_bytes"`
	CheckedAt     time.Time `json:"checked_at"`
}

type Guard struct {
	root      string
	fsUUID    string
	fsid      [2]int32
	floor     uint64 // 0: max(5 % of the volume, 20 GiB)
	statfs    func(string, *syscall.Statfs_t) error
	uid       int
	storageID string // when set, the marker must carry exactly this id (one installation, one storage root)
	mu        sync.Mutex
	marker    *Marker
	markerAt  time.Time
	markerErr error
}

func New(root, fsUUID string, floor uint64) (*Guard, error) {
	fsid, err := ExpectedFSID(fsUUID)
	if err != nil {
		return nil, err
	}
	return &Guard{root: filepath.Clean(root), fsUUID: strings.ToLower(fsUUID), fsid: fsid, floor: floor,
		statfs: syscall.Statfs, uid: os.Geteuid()}, nil
}

// ExpectStorageID binds the guard to one installation's storage root: development and production share the
// external disk, so the filesystem alone cannot tell them apart. An empty id keeps the filesystem-only check.
func (g *Guard) ExpectStorageID(id string) { g.storageID = strings.TrimSpace(id) }

// SetStatfs replaces statfs (tests inject read-only, foreign or full filesystems).
func (g *Guard) SetStatfs(f func(string, *syscall.Statfs_t) error) { g.statfs = f }

func (g *Guard) Root() string { return g.root }

// ExpectedFSID derives the f_fsid that Linux reports for an ext4 filesystem with this UUID
// (ext4_statfs: the two little-endian 64-bit halves of s_uuid XOR-ed, split into two 32-bit words).
// It lets an unprivileged container prove which filesystem it is writing to.
func ExpectedFSID(fsUUID string) ([2]int32, error) {
	raw, err := hex.DecodeString(strings.ReplaceAll(fsUUID, "-", ""))
	if err != nil || len(raw) != 16 {
		return [2]int32{}, fmt.Errorf("invalid filesystem UUID %q", fsUUID)
	}
	v := binary.LittleEndian.Uint64(raw[:8]) ^ binary.LittleEndian.Uint64(raw[8:])
	return [2]int32{int32(uint32(v)), int32(uint32(v >> 32))}, nil
}

// Check runs every verification and reports the result without side effects.
func (g *Guard) Check() Status {
	st := Status{FSUUID: g.fsUUID, CheckedAt: time.Now().UTC()}
	fail := func(reason, detail string) Status { st.Reason, st.Detail = reason, detail; return st }

	info, err := os.Lstat(g.root)
	if err != nil || !info.IsDir() {
		return fail("storage_unavailable", "storage root is missing")
	}
	var fs syscall.Statfs_t
	if err := g.statfs(g.root, &fs); err != nil {
		return fail("storage_unavailable", "statfs failed")
	}
	if fs.Type != ext4SuperMagic || fs.Fsid.X__val != g.fsid {
		return fail("storage_wrong_filesystem", "storage root is not on the expected filesystem")
	}
	marker, err := g.readMarker()
	if err != nil {
		return fail("storage_unavailable", err.Error())
	}
	if !strings.EqualFold(marker.FSUUID, g.fsUUID) {
		return fail("storage_wrong_filesystem", "storage marker names another filesystem")
	}
	if g.storageID != "" && marker.StorageID != g.storageID {
		return fail("storage_unavailable", "storage marker belongs to another Cloudy installation")
	}
	st.StorageID = marker.StorageID
	for _, area := range Areas {
		if err := g.checkArea(area); err != nil {
			return fail("storage_unavailable", err.Error())
		}
	}
	bsize := uint64(fs.Bsize)
	st.TotalBytes = fs.Blocks * bsize
	st.FreeBytes = fs.Bavail * bsize
	if fs.Bfree >= fs.Bavail && fs.Blocks >= fs.Bfree {
		st.UsedBytes = (fs.Blocks - fs.Bfree) * bsize
		st.ReservedBytes = (fs.Bfree - fs.Bavail) * bsize
	}
	st.FloorBytes = g.floorFor(st.TotalBytes)
	st.Ready = true
	if fs.Flags&stRdonly != 0 {
		st.Reason, st.Detail = "storage_read_only", "filesystem is read-only"
		return st
	}
	if st.FreeBytes <= st.FloorBytes {
		st.Reason, st.Detail = "insufficient_storage", "free space is below the reserve floor"
		return st
	}
	st.Writable = true
	return st
}

func (g *Guard) floorFor(total uint64) uint64 {
	if g.floor > 0 {
		return g.floor
	}
	return max(total/20, 20<<30)
}

func (g *Guard) checkArea(area string) error {
	info, err := os.Lstat(filepath.Join(g.root, area))
	if err != nil || !info.IsDir() {
		return fmt.Errorf("storage area %s is missing", area)
	}
	sys, ok := info.Sys().(*syscall.Stat_t)
	if !ok || int(sys.Uid) != g.uid || info.Mode().Perm()&0o077 != 0 {
		return fmt.Errorf("storage area %s has unexpected ownership or permissions", area)
	}
	return nil
}

func (g *Guard) readMarker() (*Marker, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	if time.Since(g.markerAt) < markerCacheTime {
		return g.marker, g.markerErr
	}
	g.marker, g.markerErr = nil, nil
	data, err := os.ReadFile(filepath.Join(g.root, MarkerFile))
	if err == nil {
		var m Marker
		if err = json.Unmarshal(data, &m); err == nil && m.StorageID != "" {
			g.marker = &m
		} else {
			err = errors.New("storage marker is invalid")
		}
	} else {
		err = errors.New("storage marker is missing")
	}
	g.markerErr, g.markerAt = err, time.Now()
	return g.marker, g.markerErr
}

// RequireReadable fails unless the storage is the expected filesystem and fully laid out.
func (g *Guard) RequireReadable() error {
	if st := g.Check(); !st.Ready {
		return fmt.Errorf("%w: %s", ErrUnavailable, st.Detail)
	}
	return nil
}

// RequireWritable additionally needs a writable filesystem with `need` bytes above the floor.
func (g *Guard) RequireWritable(need int64) error {
	st := g.Check()
	switch {
	case !st.Ready:
		return fmt.Errorf("%w: %s", ErrUnavailable, st.Detail)
	case st.Reason == "storage_read_only":
		return ErrReadOnly
	case !st.Writable || (need > 0 && st.FreeBytes-st.FloorBytes < uint64(need)):
		return ErrInsufficient
	}
	return nil
}

// RequireWritableArea checks one area mounted on its own: the cloudy-media worker sees the storage
// root read-only and only derived/ writable. The area must be the same filesystem, writable and above
// the floor.
func (g *Guard) RequireWritableArea(area string, need int64) error {
	st := g.Check()
	if !st.Ready {
		return fmt.Errorf("%w: %s", ErrUnavailable, st.Detail)
	}
	var fs syscall.Statfs_t
	if err := g.statfs(filepath.Join(g.root, area), &fs); err != nil || fs.Fsid.X__val != g.fsid {
		return fmt.Errorf("%w: %s is not on the storage filesystem", ErrUnavailable, area)
	}
	if fs.Flags&stRdonly != 0 {
		return ErrReadOnly
	}
	free := fs.Bavail * uint64(fs.Bsize)
	if free <= st.FloorBytes || (need > 0 && free-st.FloorBytes < uint64(need)) {
		return ErrInsufficient
	}
	return nil
}
