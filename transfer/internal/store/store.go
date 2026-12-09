// Package store is cloudy-store, the tusd DataStore for staging uploads on the guarded volume.
//
// Unlike tusd's filestore it is crash-consistent: the SHA-256 state is computed while bytes are
// written, and at every checkpoint (end of each request, and every CheckpointEvery bytes) the data
// file is fsynced, then a sidecar with (offset, hash state, generation) is written atomically. On
// load the data file is truncated to the last checkpoint, discarding torn or unflushed tails, so the
// offset reported to clients is always backed by durable, hashed bytes.
//
// Files per upload in staging/: <id>.bin (data), <id>.info (JSON), <id>.ckpt (checkpoint).
package store

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"hash"
	"hash/crc32"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"

	"cloudy/transfer/internal/guard"
	"cloudy/transfer/internal/objects"
	"cloudy/transfer/internal/tokens"

	"github.com/tus/tusd/v2/pkg/handler"
)

var ckptMagic = []byte("CKP1")

// Problem builds a tusd error rendered as problem+json.
func Problem(status int, code, title string) handler.Error {
	body, _ := json.Marshal(map[string]any{"type": "https://cloudy.invalid/problems/" + code,
		"title": title, "status": status, "code": code})
	return handler.Error{ErrorCode: code, Message: title, HTTPResponse: handler.HTTPResponse{
		StatusCode: status, Body: string(body),
		Header: handler.HTTPHeader{"Content-Type": "application/problem+json", "Cache-Control": "no-store"}}}
}

// StorageProblem maps guard and filesystem errors to responses.
func StorageProblem(err error) handler.Error {
	switch {
	case errors.Is(err, guard.ErrInsufficient), errors.Is(err, syscall.ENOSPC), errors.Is(err, syscall.EDQUOT):
		return Problem(507, "insufficient_storage", "Not enough storage space")
	case errors.Is(err, guard.ErrReadOnly), errors.Is(err, syscall.EROFS):
		return Problem(503, "storage_read_only", "Storage is read-only")
	default:
		return Problem(503, "storage_unavailable", "Storage is unavailable")
	}
}

type Finalized struct {
	Ref    string    `json:"ref"`
	Blob   string    `json:"blob"`
	SHA256 string    `json:"sha256"`
	At     time.Time `json:"at"`
}

type Info struct {
	ID        string            `json:"id"`
	Size      int64             `json:"size"`
	Storage   map[string]string `json:"storage"`
	Created   time.Time         `json:"created"`
	Finalized *Finalized        `json:"finalized,omitempty"`
}

type state struct {
	offset    int64
	h         hash.Hash
	gen       uint64
	restarted bool
}

// Checker is called before and during writes: it re-authorises the upload and re-checks storage.
type Checker func(ctx context.Context, id string, remaining int64) error

type Store struct {
	dir             string
	guard           *guard.Guard
	instance        [16]byte
	CheckpointEvery int64
	CheckBytes      int64
	CheckInterval   time.Duration
	Check           Checker
	Written         func(n int64)

	mu   sync.Mutex
	live map[string]*state
}

func New(root string, g *guard.Guard) *Store {
	s := &Store{dir: filepath.Join(root, "staging"), guard: g, CheckpointEvery: 64 << 20,
		CheckBytes: 8 << 20, CheckInterval: 2 * time.Second, live: map[string]*state{}}
	_, _ = rand.Read(s.instance[:])
	s.Check = func(context.Context, string, int64) error { return nil }
	s.Written = func(int64) {}
	return s
}

func (s *Store) UseIn(c *handler.StoreComposer) {
	c.UseCore(s)
	c.UseTerminater(s)
}

func (s *Store) path(id, ext string) string { return filepath.Join(s.dir, id+ext) }

func (s *Store) DataPath(id string) string { return s.path(id, ".bin") }

func (s *Store) NewUpload(ctx context.Context, fi handler.FileInfo) (handler.Upload, error) {
	if !tokens.ValidID(fi.ID) || fi.SizeIsDeferred || fi.Size < 0 {
		return nil, Problem(400, "invalid_upload", "Invalid upload")
	}
	if err := s.guard.RequireWritable(fi.Size); err != nil {
		return nil, StorageProblem(err)
	}
	f, err := os.OpenFile(s.DataPath(fi.ID), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		if errors.Is(err, fs.ErrExist) {
			return nil, Problem(409, "upload_exists", "Upload already exists")
		}
		return nil, StorageProblem(err)
	}
	defer f.Close()
	info := Info{ID: fi.ID, Size: fi.Size, Storage: fi.Storage, Created: time.Now().UTC()}
	if err := s.writeInfo(info); err != nil {
		return nil, StorageProblem(err)
	}
	st := &state{h: sha256.New()}
	if err := s.checkpoint(fi.ID, st, f); err != nil {
		return nil, StorageProblem(err)
	}
	s.mu.Lock()
	s.live[fi.ID] = st
	s.mu.Unlock()
	return &upload{s: s, info: info}, nil
}

func (s *Store) GetUpload(ctx context.Context, id string) (handler.Upload, error) {
	if !tokens.ValidID(id) {
		return nil, handler.ErrNotFound
	}
	info, err := s.ReadInfo(id)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, handler.ErrNotFound
	}
	if err != nil {
		return nil, StorageProblem(err)
	}
	return &upload{s: s, info: info}, nil
}

func (s *Store) AsTerminatableUpload(u handler.Upload) handler.TerminatableUpload { return u.(*upload) }

type upload struct {
	s    *Store
	info Info
}

func (u *upload) GetInfo(ctx context.Context) (handler.FileInfo, error) {
	fi := handler.FileInfo{ID: u.info.ID, Size: u.info.Size, MetaData: handler.MetaData{}, Storage: u.info.Storage}
	if u.info.Finalized != nil {
		fi.Offset = u.info.Size
		return fi, nil
	}
	st, err := u.s.state(u.info.ID)
	if err != nil {
		return fi, StorageProblem(err)
	}
	fi.Offset = st.offset
	return fi, nil
}

func (u *upload) GetReader(ctx context.Context) (io.ReadCloser, error) {
	return nil, handler.ErrNotImplemented // downloads are served only for committed objects
}

func (u *upload) FinishUpload(ctx context.Context) error { return nil } // checkpointed by WriteChunk

func (u *upload) Terminate(ctx context.Context) error { return u.s.Remove(u.info.ID) }

func (u *upload) WriteChunk(ctx context.Context, offset int64, src io.Reader) (int64, error) {
	s, id := u.s, u.info.ID
	if u.info.Finalized != nil {
		return 0, handler.ErrMismatchOffset
	}
	st, err := s.state(id)
	if err != nil {
		return 0, StorageProblem(err)
	}
	if st.offset != offset {
		return 0, handler.ErrMismatchOffset
	}
	if err := s.Check(ctx, id, u.info.Size-offset); err != nil {
		return 0, err
	}
	f, err := os.OpenFile(s.DataPath(id), os.O_WRONLY, 0)
	if err != nil {
		s.drop(id)
		return 0, StorageProblem(err)
	}
	defer f.Close()
	if _, err := f.Seek(offset, io.SeekStart); err != nil {
		s.drop(id)
		return 0, StorageProblem(err)
	}

	buf := make([]byte, 1<<20)
	var written, sinceCheck, sinceCkpt int64
	lastCheck := time.Now()
	for {
		n, rerr := src.Read(buf)
		if n > 0 {
			w, werr := f.Write(buf[:n])
			st.h.Write(buf[:w])
			st.offset += int64(w)
			written += int64(w)
			sinceCheck += int64(w)
			sinceCkpt += int64(w)
			if werr != nil {
				// The on-disk state is unknown past the last checkpoint: forget the in-memory
				// state so the next request reloads (and truncates to) the checkpoint.
				s.drop(id)
				return written, StorageProblem(werr)
			}
			if sinceCkpt >= s.CheckpointEvery {
				if err := s.checkpoint(id, st, f); err != nil {
					s.drop(id)
					return written, StorageProblem(err)
				}
				sinceCkpt = 0
			}
			if sinceCheck >= s.CheckBytes || time.Since(lastCheck) >= s.CheckInterval {
				if err := s.Check(ctx, id, u.info.Size-st.offset); err != nil {
					if cerr := s.checkpoint(id, st, f); cerr != nil {
						s.drop(id)
					}
					return written, err
				}
				sinceCheck, lastCheck = 0, time.Now()
			}
		}
		if rerr != nil {
			break // EOF or the client went away: keep and checkpoint what arrived
		}
	}
	s.Written(written)
	if err := s.checkpoint(id, st, f); err != nil {
		s.drop(id)
		return written, StorageProblem(err)
	}
	return written, nil
}

// state returns the live state of an upload, loading and repairing it from disk when needed.
func (s *Store) state(id string) (*state, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if st, ok := s.live[id]; ok {
		return st, nil
	}
	st, err := s.load(id)
	if err != nil {
		return nil, err
	}
	s.live[id] = st
	return st, nil
}

func (s *Store) drop(id string) {
	s.mu.Lock()
	delete(s.live, id)
	s.mu.Unlock()
}

// load restores the last valid checkpoint and truncates the data file to it. A missing or corrupt
// checkpoint, or a data file shorter than the checkpoint, restarts the upload from offset 0.
func (s *Store) load(id string) (*state, error) {
	st, valid := s.readCheckpoint(id)
	fi, err := os.Stat(s.DataPath(id))
	if err != nil {
		return nil, err
	}
	if !valid || fi.Size() < st.offset {
		st = &state{h: sha256.New()}
	}
	if fi.Size() != st.offset {
		if err := s.guard.RequireWritable(0); err != nil {
			return nil, err
		}
		if err := os.Truncate(s.DataPath(id), st.offset); err != nil {
			return nil, err
		}
	}
	if !valid {
		f, err := os.OpenFile(s.DataPath(id), os.O_WRONLY, 0)
		if err != nil {
			return nil, err
		}
		defer f.Close()
		if err := s.checkpoint(id, st, f); err != nil {
			return nil, err
		}
	}
	return st, nil
}

func (s *Store) readCheckpoint(id string) (*state, bool) {
	data, err := os.ReadFile(s.path(id, ".ckpt"))
	if err != nil || len(data) < 4+1+8+8+16+4+4 || !bytes.Equal(data[:4], ckptMagic) {
		return nil, false
	}
	body, sum := data[:len(data)-4], binary.BigEndian.Uint32(data[len(data)-4:])
	if crc32.ChecksumIEEE(body) != sum {
		return nil, false
	}
	flags := body[4]
	gen := binary.BigEndian.Uint64(body[5:13])
	offset := int64(binary.BigEndian.Uint64(body[13:21]))
	var inst [16]byte
	copy(inst[:], body[21:37])
	hlen := binary.BigEndian.Uint32(body[37:41])
	if int(hlen) != len(body)-41 || offset < 0 {
		return nil, false
	}
	h := sha256.New()
	if err := h.(encoding.BinaryUnmarshaler).UnmarshalBinary(body[41:]); err != nil {
		return nil, false
	}
	// Crossing a process restart forces a full re-read of the data before finalisation.
	restarted := flags&1 != 0 || (inst != s.instance && offset > 0)
	return &state{offset: offset, h: h, gen: gen, restarted: restarted}, true
}

func (s *Store) checkpoint(id string, st *state, f *os.File) error {
	if err := f.Sync(); err != nil {
		return err
	}
	hs, err := st.h.(encoding.BinaryMarshaler).MarshalBinary()
	if err != nil {
		return err
	}
	st.gen++
	var b bytes.Buffer
	b.Write(ckptMagic)
	var flags byte
	if st.restarted {
		flags |= 1
	}
	b.WriteByte(flags)
	_ = binary.Write(&b, binary.BigEndian, st.gen)
	_ = binary.Write(&b, binary.BigEndian, uint64(st.offset))
	b.Write(s.instance[:])
	_ = binary.Write(&b, binary.BigEndian, uint32(len(hs)))
	b.Write(hs)
	_ = binary.Write(&b, binary.BigEndian, crc32.ChecksumIEEE(b.Bytes()))
	return s.writeAtomic(s.path(id, ".ckpt"), b.Bytes())
}

func (s *Store) writeAtomic(path string, data []byte) error {
	tmp := path + ".tmp"
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	if _, err := f.Write(data); err != nil {
		f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		return err
	}
	return objects.SyncDir(s.dir)
}

func (s *Store) writeInfo(info Info) error {
	data, err := json.Marshal(info)
	if err != nil {
		return err
	}
	return s.writeAtomic(s.path(info.ID, ".info"), data)
}

func (s *Store) ReadInfo(id string) (Info, error) {
	var info Info
	data, err := os.ReadFile(s.path(id, ".info"))
	if err != nil {
		return info, err
	}
	if err := json.Unmarshal(data, &info); err != nil || info.ID != id {
		return info, errors.New("corrupt upload info")
	}
	return info, nil
}

// Progress describes a staged upload for finalisation.
type Progress struct {
	Info      Info
	Offset    int64
	SHA256    string // incremental hash of the bytes received so far
	Restarted bool
}

func (s *Store) Progress(id string) (Progress, error) {
	info, err := s.ReadInfo(id)
	if err != nil {
		return Progress{}, err
	}
	p := Progress{Info: info}
	if info.Finalized != nil {
		p.Offset = info.Size
		return p, nil
	}
	st, err := s.state(id)
	if err != nil {
		return p, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	hs, _ := st.h.(encoding.BinaryMarshaler).MarshalBinary()
	clone := sha256.New()
	_ = clone.(encoding.BinaryUnmarshaler).UnmarshalBinary(hs)
	p.Offset, p.Restarted, p.SHA256 = st.offset, st.restarted, hex.EncodeToString(clone.Sum(nil))
	return p, nil
}

// MarkFinalized records the committed result (for idempotent retries) and drops the staging data.
func (s *Store) MarkFinalized(id string, fin Finalized) error {
	info, err := s.ReadInfo(id)
	if err != nil {
		return err
	}
	info.Finalized = &fin
	if err := s.writeInfo(info); err != nil {
		return err
	}
	_ = os.Remove(s.path(id, ".ckpt"))
	_ = os.Remove(s.DataPath(id))
	s.drop(id)
	return objects.SyncDir(s.dir)
}

// Remove deletes every staging file of an upload.
func (s *Store) Remove(id string) error {
	if !tokens.ValidID(id) {
		return errors.New("invalid upload id")
	}
	var first error
	for _, ext := range []string{".bin", ".ckpt", ".ckpt.tmp", ".info", ".info.tmp"} {
		if err := os.Remove(s.path(id, ext)); err != nil && !errors.Is(err, fs.ErrNotExist) && first == nil {
			first = err
		}
	}
	s.drop(id)
	if first != nil {
		return first
	}
	return objects.SyncDir(s.dir)
}

// List returns the ids of all staged uploads.
func (s *Store) List() ([]string, error) {
	entries, err := os.ReadDir(s.dir)
	if err != nil {
		return nil, err
	}
	var ids []string
	for _, e := range entries {
		if id, ok := strings.CutSuffix(e.Name(), ".info"); ok && tokens.ValidID(id) {
			ids = append(ids, id)
		}
	}
	return ids, nil
}
