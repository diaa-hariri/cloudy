// Package testenv builds a storage root that passes the guard, for tests. The filesystem identity
// is simulated by replacing statfs; everything else (files, permissions, fsync) is real.
package testenv

import (
	"encoding/json"
	"os"
	"path/filepath"
	"sync/atomic"
	"syscall"
	"testing"

	"cloudy/transfer/internal/guard"
)

const UUID = "a56262e5-6973-4b81-a3b6-54e0d8fe8bf6"

// FS lets a test switch the simulated filesystem state at run time.
type FS struct {
	ReadOnly  atomic.Bool
	Foreign   atomic.Bool
	FreeBytes atomic.Uint64
}

func (f *FS) Statfs(path string, st *syscall.Statfs_t) error {
	var real syscall.Statfs_t
	if err := syscall.Statfs(path, &real); err != nil {
		return err
	}
	uuid := UUID
	if f.Foreign.Load() {
		uuid = "00000000-0000-4000-8000-000000000000"
	}
	fsid, _ := guard.ExpectedFSID(uuid)
	*st = real
	st.Type = 0xEF53
	st.Fsid.X__val = fsid
	st.Bsize = 4096
	st.Blocks = 1 << 30
	st.Bavail = f.FreeBytes.Load() / 4096
	st.Flags = 0
	if f.ReadOnly.Load() {
		st.Flags = 1
	}
	return nil
}

// Root creates the storage layout in dir (a temporary directory when empty) and returns a guard.
func Root(t testing.TB, dir string) (string, *guard.Guard, *FS) {
	t.Helper()
	if dir == "" {
		dir = t.TempDir()
	}
	for _, a := range guard.Areas {
		if err := os.MkdirAll(filepath.Join(dir, a), 0o700); err != nil {
			t.Fatal(err)
		}
	}
	m, _ := json.Marshal(guard.Marker{StorageID: "11111111-2222-4333-8444-555555555555", FSUUID: UUID, Purpose: "test"})
	if err := os.WriteFile(filepath.Join(dir, guard.MarkerFile), m, 0o600); err != nil {
		t.Fatal(err)
	}
	fs := &FS{}
	fs.FreeBytes.Store(1 << 40)
	g, err := guard.New(dir, UUID, 1<<20)
	if err != nil {
		t.Fatal(err)
	}
	g.SetStatfs(fs.Statfs)
	return dir, g, fs
}
