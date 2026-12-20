package guard

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"testing"
)

const testUUID = "a56262e5-6973-4b81-a3b6-54e0d8fe8bf6"

// fakeFS returns an ext4 statfs for the given UUID with adjustable flags and free space.
func fakeFS(uuid string, flags int64, freeBlocks uint64) func(string, *syscall.Statfs_t) error {
	fsid, _ := ExpectedFSID(uuid)
	return func(_ string, st *syscall.Statfs_t) error {
		*st = syscall.Statfs_t{Type: ext4SuperMagic, Bsize: 4096, Blocks: 1 << 28, Bavail: freeBlocks, Flags: flags}
		st.Fsid.X__val = fsid
		return nil
	}
}

func layout(t *testing.T, uuid string) string {
	t.Helper()
	root := t.TempDir()
	for _, a := range Areas {
		if err := os.Mkdir(filepath.Join(root, a), 0o700); err != nil {
			t.Fatal(err)
		}
	}
	m, _ := json.Marshal(Marker{StorageID: "11111111-2222-4333-8444-555555555555", FSUUID: uuid, Purpose: "test"})
	if err := os.WriteFile(filepath.Join(root, MarkerFile), m, 0o600); err != nil {
		t.Fatal(err)
	}
	return root
}

func newGuard(t *testing.T, root string, statfs func(string, *syscall.Statfs_t) error) *Guard {
	t.Helper()
	g, err := New(root, testUUID, 0)
	if err != nil {
		t.Fatal(err)
	}
	g.SetStatfs(statfs)
	return g
}

func TestExpectedFSIDMatchesExt4(t *testing.T) {
	// Real check on the external disk when the test runs with it mounted (cloudy.sh go-test).
	path := os.Getenv("CLOUDY_TEST_REAL_STORAGE")
	if path == "" {
		t.Skip("CLOUDY_TEST_REAL_STORAGE not set")
	}
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil {
		t.Fatal(err)
	}
	want, _ := ExpectedFSID(testUUID)
	if st.Type != ext4SuperMagic || st.Fsid.X__val != want {
		t.Fatalf("fsid %v type %x, want %v ext4", st.Fsid.X__val, st.Type, want)
	}
	other, _ := ExpectedFSID("00000000-0000-4000-8000-000000000000")
	if other == want {
		t.Fatal("different UUIDs must give different fsids")
	}
}

func TestReadyAndWritable(t *testing.T) {
	g := newGuard(t, layout(t, testUUID), fakeFS(testUUID, 0, 1<<27))
	st := g.Check()
	if !st.Ready || !st.Writable || st.StorageID == "" {
		t.Fatalf("unexpected status %+v", st)
	}
	if err := g.RequireWritable(1 << 30); err != nil {
		t.Fatal(err)
	}
}

func TestFailsClosed(t *testing.T) {
	good := layout(t, testUUID)
	cases := []struct {
		name   string
		root   string
		statfs func(string, *syscall.Statfs_t) error
		read   error
		write  error
	}{
		{"missing root", filepath.Join(good, "nope"), fakeFS(testUUID, 0, 1<<27), ErrUnavailable, ErrUnavailable},
		{"wrong filesystem", good, fakeFS("00000000-0000-4000-8000-000000000000", 0, 1<<27), ErrUnavailable, ErrUnavailable},
		{"statfs error", good, func(string, *syscall.Statfs_t) error { return syscall.EIO }, ErrUnavailable, ErrUnavailable},
		{"read-only", good, fakeFS(testUUID, stRdonly, 1<<27), nil, ErrReadOnly},
		{"below floor", good, fakeFS(testUUID, 0, 1000), nil, ErrInsufficient},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			g := newGuard(t, c.root, c.statfs)
			if err := g.RequireReadable(); !errors.Is(err, c.read) && !(c.read == nil && err == nil) {
				t.Fatalf("read: got %v want %v", err, c.read)
			}
			if err := g.RequireWritable(1); !errors.Is(err, c.write) {
				t.Fatalf("write: got %v want %v", err, c.write)
			}
		})
	}
}

func TestMarkerAndAreas(t *testing.T) {
	root := layout(t, "00000000-0000-4000-8000-000000000000") // marker names another disk
	if err := newGuard(t, root, fakeFS(testUUID, 0, 1<<27)).RequireReadable(); err == nil {
		t.Fatal("foreign marker accepted")
	}
	root = layout(t, testUUID)
	_ = os.Chmod(filepath.Join(root, "objects"), 0o755)
	if err := newGuard(t, root, fakeFS(testUUID, 0, 1<<27)).RequireReadable(); err == nil {
		t.Fatal("group/other-accessible area accepted")
	}
	root = layout(t, testUUID)
	_ = os.Remove(filepath.Join(root, MarkerFile))
	if err := newGuard(t, root, fakeFS(testUUID, 0, 1<<27)).RequireReadable(); err == nil {
		t.Fatal("missing marker accepted")
	}
}

// Development and production share one disk: a guard bound to one installation refuses the other's storage root.
func TestStorageIDBindsOneInstallation(t *testing.T) {
	root := layout(t, testUUID)
	g := newGuard(t, root, fakeFS(testUUID, 0, 1<<27))
	g.ExpectStorageID("11111111-2222-4333-8444-555555555555")
	if st := g.Check(); !st.Ready || !st.Writable {
		t.Fatalf("own storage refused: %+v", st)
	}
	other := newGuard(t, root, fakeFS(testUUID, 0, 1<<27))
	other.ExpectStorageID("99999999-2222-4333-8444-555555555555")
	st := other.Check()
	if st.Ready || st.Writable || st.Reason != "storage_unavailable" {
		t.Fatalf("another installation's storage accepted: %+v", st)
	}
	if err := other.RequireWritable(1); !errors.Is(err, ErrUnavailable) {
		t.Fatalf("writes allowed on another installation's storage: %v", err)
	}
}

func TestReportsUsedAndReservedSpace(t *testing.T) {
	fsid, _ := ExpectedFSID(testUUID)
	statfs := func(_ string, st *syscall.Statfs_t) error {
		// 1,000 blocks: 600 in use, 400 free of which 50 are kept for root.
		*st = syscall.Statfs_t{Type: ext4SuperMagic, Bsize: 4096, Blocks: 1000, Bfree: 400, Bavail: 350}
		st.Fsid.X__val = fsid
		return nil
	}
	st := newGuard(t, layout(t, testUUID), statfs).Check()
	if st.TotalBytes != 1000*4096 || st.UsedBytes != 600*4096 || st.ReservedBytes != 50*4096 || st.FreeBytes != 350*4096 {
		t.Fatalf("unexpected space %+v", st)
	}
	if st.UsedBytes+st.ReservedBytes+st.FreeBytes != st.TotalBytes {
		t.Fatal("used + reserved + free must equal the total")
	}
}
