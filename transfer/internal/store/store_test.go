package store

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"cloudy/transfer/internal/testenv"

	"github.com/tus/tusd/v2/pkg/handler"
)

const id = "0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"

func payload(n int) []byte {
	b := make([]byte, n)
	_, _ = rand.Read(b)
	return b
}

func sum(b []byte) string {
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])
}

func newUpload(t *testing.T, s *Store, size int64) handler.Upload {
	t.Helper()
	u, err := s.NewUpload(context.Background(), handler.FileInfo{ID: id, Size: size, Storage: map[string]string{"user": "u"}})
	if err != nil {
		t.Fatal(err)
	}
	return u
}

func write(t *testing.T, s *Store, offset int64, data []byte) int64 {
	t.Helper()
	u, err := s.GetUpload(context.Background(), id)
	if err != nil {
		t.Fatal(err)
	}
	n, err := u.WriteChunk(context.Background(), offset, bytes.NewReader(data))
	if err != nil {
		t.Fatal(err)
	}
	return n
}

func TestChunkedUploadHashesIncrementally(t *testing.T) {
	root, g, _ := testenv.Root(t, "")
	s := New(root, g)
	s.CheckpointEvery = 1 << 20
	data := payload(5<<20 + 123)
	newUpload(t, s, int64(len(data)))
	off := int64(0)
	for _, n := range []int{1, 3 << 20, len(data) - (3 << 20) - 1} {
		off += write(t, s, off, data[off:off+int64(n)])
	}
	p, err := s.Progress(id)
	if err != nil || p.Offset != int64(len(data)) || p.SHA256 != sum(data) || p.Restarted {
		t.Fatalf("progress %+v err %v", p, err)
	}
}

func TestResumeAfterRestartTruncatesTornTail(t *testing.T) {
	root, g, _ := testenv.Root(t, "")
	s := New(root, g)
	data := payload(3 << 20)
	newUpload(t, s, int64(len(data)))
	write(t, s, 0, data[:1<<20])
	// Simulate bytes that reached the file but not a checkpoint (power loss before fsync).
	f, _ := os.OpenFile(s.DataPath(id), os.O_WRONLY|os.O_APPEND, 0)
	_, _ = f.Write([]byte("torn tail that was never checkpointed"))
	f.Close()

	s2 := New(root, g) // a new process
	u, err := s2.GetUpload(context.Background(), id)
	if err != nil {
		t.Fatal(err)
	}
	fi, _ := u.GetInfo(context.Background())
	if fi.Offset != 1<<20 {
		t.Fatalf("offset after restart %d", fi.Offset)
	}
	if st, _ := os.Stat(s2.DataPath(id)); st.Size() != 1<<20 {
		t.Fatalf("torn tail not truncated: %d", st.Size())
	}
	write(t, s2, 1<<20, data[1<<20:])
	p, _ := s2.Progress(id)
	if p.SHA256 != sum(data) || !p.Restarted {
		t.Fatalf("hash or restart flag wrong after resume: %+v", p)
	}
}

func TestCorruptCheckpointRestartsFromZero(t *testing.T) {
	root, g, _ := testenv.Root(t, "")
	s := New(root, g)
	data := payload(1 << 20)
	newUpload(t, s, int64(len(data)))
	write(t, s, 0, data[:4096])
	ck := filepath.Join(root, "staging", id+".ckpt")
	b, _ := os.ReadFile(ck)
	b[len(b)/2] ^= 0xff
	_ = os.WriteFile(ck, b, 0o600)
	s2 := New(root, g)
	u, _ := s2.GetUpload(context.Background(), id)
	if fi, _ := u.GetInfo(context.Background()); fi.Offset != 0 {
		t.Fatalf("corrupt checkpoint accepted, offset %d", fi.Offset)
	}
	write(t, s2, 0, data)
	if p, _ := s2.Progress(id); p.SHA256 != sum(data) {
		t.Fatal("hash wrong after restart from zero")
	}
}

func TestWrongOffsetIsRefused(t *testing.T) {
	root, g, _ := testenv.Root(t, "")
	s := New(root, g)
	newUpload(t, s, 100)
	u, _ := s.GetUpload(context.Background(), id)
	if _, err := u.WriteChunk(context.Background(), 10, bytes.NewReader([]byte("x"))); !errors.Is(err, handler.ErrMismatchOffset) {
		t.Fatalf("got %v", err)
	}
}

func TestStorageGuardAndChecksStopWrites(t *testing.T) {
	root, g, fs := testenv.Root(t, "")
	s := New(root, g)
	newUpload(t, s, 64<<20)
	fs.ReadOnly.Store(true)
	s.Check = func(ctx context.Context, _ string, remaining int64) error {
		if err := g.RequireWritable(remaining); err != nil {
			return StorageProblem(err)
		}
		return nil
	}
	u, _ := s.GetUpload(context.Background(), id)
	if _, err := u.WriteChunk(context.Background(), 0, bytes.NewReader(payload(10))); err == nil {
		t.Fatal("write accepted on a read-only filesystem")
	}
	fs.ReadOnly.Store(false)
	// Revocation in the middle of a stream: the checker refuses after the first 8 MiB.
	calls := 0
	s.Check = func(context.Context, string, int64) error {
		calls++
		if calls > 1 {
			return Problem(403, "upload_revoked", "revoked")
		}
		return nil
	}
	n, err := u.WriteChunk(context.Background(), 0, bytes.NewReader(payload(32<<20)))
	var te handler.Error
	if !errors.As(err, &te) || te.HTTPResponse.StatusCode != 403 || n > 9<<20 {
		t.Fatalf("revocation not enforced mid-stream: n=%d err=%v", n, err)
	}
	if p, _ := s.Progress(id); p.Offset != n {
		t.Fatalf("checkpoint after refusal: %d vs %d", p.Offset, n)
	}
}

func TestDiskFullDuringWrite(t *testing.T) {
	dir := os.Getenv("CLOUDY_TEST_SMALL_FS") // a small tmpfs (cloudy.sh go-test mounts one)
	if dir == "" {
		t.Skip("CLOUDY_TEST_SMALL_FS not set")
	}
	root, g, _ := testenv.Root(t, filepath.Join(dir, "root"))
	defer os.RemoveAll(root)
	s := New(root, g)
	data := payload(64 << 20) // larger than the filesystem
	newUpload(t, s, int64(len(data)))
	u, _ := s.GetUpload(context.Background(), id)
	n, err := u.WriteChunk(context.Background(), 0, bytes.NewReader(data))
	var te handler.Error
	if !errors.As(err, &te) || te.HTTPResponse.StatusCode != 507 {
		t.Fatalf("expected 507 on ENOSPC, got n=%d err=%v", n, err)
	}
	// The next load resumes from the last durable checkpoint, never past it.
	s2 := New(root, g)
	u2, _ := s2.GetUpload(context.Background(), id)
	fi, err := u2.GetInfo(context.Background())
	if err != nil || fi.Offset > n {
		t.Fatalf("offset %d after ENOSPC (wrote %d): %v", fi.Offset, n, err)
	}
}

func TestFinalizeAndRemove(t *testing.T) {
	root, g, _ := testenv.Root(t, "")
	s := New(root, g)
	newUpload(t, s, 3)
	write(t, s, 0, []byte("abc"))
	if err := s.MarkFinalized(id, Finalized{Ref: "r", Blob: "b", SHA256: sum([]byte("abc"))}); err != nil {
		t.Fatal(err)
	}
	u, _ := s.GetUpload(context.Background(), id)
	fi, _ := u.GetInfo(context.Background())
	if fi.Offset != 3 {
		t.Fatal("finalized upload must report its full length")
	}
	if _, err := os.Stat(s.DataPath(id)); !os.IsNotExist(err) {
		t.Fatal("staging data kept after finalisation")
	}
	if err := s.Remove(id); err != nil {
		t.Fatal(err)
	}
	if ids, _ := s.List(); len(ids) != 0 {
		t.Fatal("upload still listed after removal")
	}
	if _, err := s.GetUpload(context.Background(), "../../etc/passwd"); !errors.Is(err, handler.ErrNotFound) {
		t.Fatal("path-like id accepted")
	}
}
