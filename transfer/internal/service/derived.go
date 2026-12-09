package service

import (
	"errors"
	"fmt"
	"net/http"
	"os"
	"strings"
	"time"

	"cloudy/transfer/internal/objects"
	"cloudy/transfer/internal/store"
	"cloudy/transfer/internal/tokens"
)

// serveDerived serves a thumbnail or preview written by cloudy-media. The token names the reference it
// was issued for; like downloads, each request re-checks that reference and the session (cached).
func (s *Service) serveDerived(w http.ResponseWriter, r *http.Request) {
	h := w.Header()
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("Content-Security-Policy", "default-src 'none'; sandbox")
	h.Set("Referrer-Policy", "no-referrer")
	h.Set("Cross-Origin-Resource-Policy", "same-origin")
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		h.Set("Allow", "GET, HEAD")
		problem(w, 405, "method_not_allowed", "Method not allowed")
		return
	}
	var t tokens.Derived
	if err := tokens.Verify(s.cfg.TicketKey, strings.TrimPrefix(r.URL.Path, DerivedPath), "derived", time.Now(), &t); err != nil {
		s.stats.Refused.Add(1)
		if errors.Is(err, tokens.ErrExpired) {
			problem(w, 403, "download_expired", "Link expired")
			return
		}
		problem(w, 403, "download_invalid", "Invalid link")
		return
	}
	path, err := s.objects.DerivedPath(t.Key, t.Variant)
	if err != nil {
		problem(w, 403, "download_invalid", "Invalid link")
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
	f, err := os.Open(path)
	if err != nil {
		problem(w, 404, "not_found", "Not found")
		return
	}
	defer f.Close()
	fi, err := f.Stat()
	if err != nil || !fi.Mode().IsRegular() {
		problem(w, 404, "not_found", "Not found")
		return
	}
	_, contentType, _ := objects.VariantFile(t.Variant)
	h.Set("Content-Type", contentType)
	h.Set("Content-Disposition", "inline")
	h.Set("ETag", `"`+t.Key+"-"+t.Variant+`"`)
	h.Set("Cache-Control", fmt.Sprintf("private, max-age=%d, immutable", max(0, t.Expires-time.Now().Unix())))
	http.ServeContent(w, r, "", fi.ModTime(), f)
}
