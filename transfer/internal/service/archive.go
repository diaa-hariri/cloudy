package service

import (
	"archive/zip"
	"errors"
	"io"
	"mime"
	"net/http"
	"os"
	"strings"
	"time"

	"cloudy/transfer/internal/store"
	"cloudy/transfer/internal/tokens"
)

type archiveEntry struct {
	Key      string `json:"key"`
	Object   string `json:"object_path"` // recorded name (empty: legacy layout)
	Size     int64  `json:"size"`
	Path     string `json:"path"` // name inside the archive
	Modified int64  `json:"modified"`
}

// serveArchive streams a ZIP of several committed objects for a Core-issued archive token. Core
// re-checks every file when the download starts and returns only those still readable. Entries are
// stored, not compressed: photos, videos and office files are compressed already, and storing keeps
// the server's CPU idle and memory flat whatever the size (ZIP64 is used above 4 GiB).
func (s *Service) serveArchive(w http.ResponseWriter, r *http.Request) {
	h := w.Header()
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("Content-Security-Policy", "default-src 'none'; sandbox")
	h.Set("Referrer-Policy", "no-referrer")
	h.Set("Cross-Origin-Resource-Policy", "same-origin")
	if r.Method != http.MethodGet {
		h.Set("Allow", "GET")
		problem(w, 405, "method_not_allowed", "Method not allowed")
		return
	}
	var t tokens.Archive
	if err := tokens.Verify(s.cfg.TicketKey, strings.TrimPrefix(r.URL.Path, ArchivesPath), "archive", time.Now(), &t); err != nil {
		s.stats.Refused.Add(1)
		if errors.Is(err, tokens.ErrExpired) {
			problem(w, 403, "download_expired", "Download link expired")
			return
		}
		problem(w, 403, "download_invalid", "Invalid download link")
		return
	}
	var list struct {
		Entries []archiveEntry `json:"entries"`
	}
	body := map[string]any{"id": t.ID, "user": t.User, "device": t.Device, "epoch": t.Epoch, "session": t.Session}
	if t.Link != "" {
		body["link"] = t.Link
	}
	if err := s.core.Call(r.Context(), "internal/storage/archive", body, &list); err != nil {
		s.stats.Refused.Add(1)
		writeTusError(w, s.authProblem(err))
		return
	}
	if err := s.guard.RequireReadable(); err != nil {
		writeTusError(w, store.StorageProblem(err))
		return
	}
	// Every object must be present with its recorded size before the first byte is sent, so a
	// damaged store fails with an error instead of a truncated archive.
	paths := make([]string, len(list.Entries))
	for i, e := range list.Entries {
		p, err := s.objects.Resolve(e.Key, e.Object)
		if err == nil && !fileExistsAt(p) { // moved since Core answered (relocation)
			p, err = s.locate(r.Context(), e.Key)
		}
		fi, statErr := os.Stat(p)
		if err != nil || statErr != nil || !fi.Mode().IsRegular() || fi.Size() != e.Size {
			s.log.Error("archive_object_invalid", "object_key", e.Key)
			problem(w, 500, "integrity_error", "Stored object failed verification")
			return
		}
		paths[i] = p
	}
	h.Set("Content-Type", "application/zip")
	h.Set("Content-Disposition", mime.FormatMediaType("attachment", map[string]string{"filename": safeName(t.Name)}))
	h.Set("Cache-Control", "no-store")
	s.stats.ActiveDownloads.Add(1)
	defer s.stats.ActiveDownloads.Add(-1)
	cw := &countingWriter{ResponseWriter: w}
	defer func() { s.stats.BytesServed.Add(cw.n) }()
	zw := zip.NewWriter(cw)
	for i, e := range list.Entries {
		if err := s.addToArchive(zw, e, paths[i]); err != nil {
			// Headers are sent: end the connection so the browser reports a failed download
			// rather than saving an archive that looks complete.
			s.log.Error("archive_aborted", "object_key", e.Key, "error", err.Error())
			panic(http.ErrAbortHandler)
		}
	}
	if err := zw.Close(); err != nil {
		panic(http.ErrAbortHandler)
	}
}

func (s *Service) addToArchive(zw *zip.Writer, e archiveEntry, path string) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	hdr := &zip.FileHeader{Name: e.Path, Method: zip.Store, UncompressedSize64: uint64(e.Size)}
	if e.Modified > 0 {
		hdr.Modified = time.Unix(e.Modified, 0).UTC()
	}
	hdr.SetMode(0o644)
	out, err := zw.CreateHeader(hdr)
	if err != nil {
		return err
	}
	n, err := io.Copy(out, f)
	if err == nil && n != e.Size {
		err = errors.New("object size changed")
	}
	return err
}
