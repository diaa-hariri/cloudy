package service

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"mime"
	"net/http"
	"os"
	"regexp"
	"strings"
	"time"

	"cloudy/transfer/internal/core"
	"cloudy/transfer/internal/store"
	"cloudy/transfer/internal/tokens"
)

var (
	contentTypeRE = regexp.MustCompile(`^[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*$`)
	// Types a browser may render inline: images, audio and video only. Everything else (HTML,
	// SVG, PDF, scripts) is an attachment, so stored files can never run in Cloudy's origin.
	inlineRE = regexp.MustCompile(`^(image/(jpeg|png|gif|webp|avif|heic|heif)|video/(mp4|quicktime|webm)|audio/(mpeg|mp4|aac|ogg|wav|flac))$`)
)

// serveDownload serves a committed object for a Core-issued download token. The token may be used
// for many (Range) requests until it expires; each request is re-authorised (cached for the
// revocation TTL), so revoking the device or deleting the reference stops access.
func (s *Service) serveDownload(w http.ResponseWriter, r *http.Request) {
	h := w.Header()
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("Content-Security-Policy", "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox")
	h.Set("Referrer-Policy", "no-referrer")
	h.Set("Cross-Origin-Resource-Policy", "same-origin")
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		h.Set("Allow", "GET, HEAD")
		problem(w, 405, "method_not_allowed", "Method not allowed")
		return
	}
	raw := strings.TrimPrefix(r.URL.Path, DownloadsPath)
	var t tokens.Download
	if err := tokens.Verify(s.cfg.TicketKey, raw, "download", time.Now(), &t); err != nil {
		s.stats.Refused.Add(1)
		if errors.Is(err, tokens.ErrExpired) {
			problem(w, 403, "download_expired", "Download link expired")
			return
		}
		problem(w, 403, "download_invalid", "Invalid download link")
		return
	}
	if err := s.checkAccess(r, t.Ref, t.Key, t.User, t.Device, t.Epoch, t.Session, t.Link); err != nil {
		s.stats.Refused.Add(1)
		writeTusError(w, s.authProblem(err))
		return
	}
	if err := s.guard.RequireReadable(); err != nil {
		writeTusError(w, store.StorageProblem(err))
		return
	}
	path, err := s.objects.Resolve(t.Key, t.Path)
	if err != nil {
		problem(w, 404, "not_found", "Not found")
		return
	}
	f, err := os.Open(path)
	if err != nil && errors.Is(err, fs.ErrNotExist) { // moved after the link was issued (relocation)
		if p, lerr := s.locate(r.Context(), t.Key); lerr == nil {
			f, err = os.Open(p)
		}
	}
	if err != nil {
		s.log.Error("object_missing", "object_key", t.Key)
		problem(w, 404, "not_found", "Not found")
		return
	}
	defer f.Close()
	fi, err := f.Stat()
	if err != nil || !fi.Mode().IsRegular() || fi.Size() != t.Size {
		s.log.Error("object_size_mismatch", "object_key", t.Key)
		problem(w, 500, "integrity_error", "Stored object failed verification")
		return
	}
	ctype := "application/octet-stream"
	if contentTypeRE.MatchString(t.ContentType) {
		ctype = t.ContentType
	}
	disposition := "attachment"
	if t.Inline && inlineRE.MatchString(ctype) {
		disposition = "inline"
	}
	h.Set("Content-Type", ctype)
	h.Set("Content-Disposition", mime.FormatMediaType(disposition, map[string]string{"filename": safeName(t.Name)}))
	h.Set("ETag", `"`+t.Key+`"`) // objects are immutable, so the key is a strong validator
	h.Set("Cache-Control", fmt.Sprintf("private, max-age=%d, immutable", max(0, t.Expires-time.Now().Unix())))
	s.stats.ActiveDownloads.Add(1)
	defer s.stats.ActiveDownloads.Add(-1)
	cw := &countingWriter{ResponseWriter: w}
	http.ServeContent(cw, r, "", fi.ModTime(), f) // Range, If-Range, multipart ranges, 206/416
	s.stats.BytesServed.Add(cw.n)
}

// locate asks Cloudy Core for the current recorded name of a live object.
func (s *Service) locate(ctx context.Context, key string) (string, error) {
	var out struct {
		Path string `json:"path"`
	}
	if err := s.core.Call(ctx, "internal/storage/locate", map[string]any{"key": key}, &out); err != nil {
		return "", err
	}
	return s.objects.Resolve(key, out.Path)
}

// safeName keeps a display name usable in Content-Disposition without path or control characters.
func safeName(name string) string {
	name = name[strings.LastIndexAny(name, `/\`)+1:]
	var b strings.Builder
	for _, r := range name {
		if r >= 0x20 && r != 0x7f && r != '"' {
			b.WriteRune(r)
		}
	}
	out := strings.TrimSpace(b.String())
	if out == "" || out == "." || out == ".." {
		return "download"
	}
	if len(out) > 200 {
		out = out[:200]
	}
	return out
}

type countingWriter struct {
	http.ResponseWriter
	n int64
}

func (w *countingWriter) Write(b []byte) (int, error) {
	n, err := w.ResponseWriter.Write(b)
	w.n += int64(n)
	return n, err
}

// checkAccess re-authorises a link with Core: the reference is live and readable by the user, and the
// device, session epoch and session it was issued in are still valid. Results are cached for a few
// seconds per reference and session, so a gallery or a seeking video player costs Core little.
func (s *Service) checkAccess(r *http.Request, ref, key, user, device string, epoch int64, session, link string) error {
	cacheKey := fmt.Sprintf("ac:%s:%s:%s:%d:%s:%s", ref, user, device, epoch, session, link)
	return s.authz.Check(cacheKey, func() error {
		return s.access.Check(r.Context(), core.Access{Ref: ref, Key: key, User: user, Device: device, Epoch: epoch, Session: session, Link: link})
	})
}
