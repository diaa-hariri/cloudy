// Package service is the cloudy-transfer HTTP service: tusd behind Cloudy's authorisation
// middleware, crash-consistent finalisation (Revision 1, 03 §10), protected Range downloads and the
// background sweeper, reconciler and garbage collector.
package service

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"cloudy/transfer/internal/core"
	"cloudy/transfer/internal/guard"
	"cloudy/transfer/internal/objects"
	"cloudy/transfer/internal/store"
	"cloudy/transfer/internal/tokens"

	"github.com/tus/tusd/v2/pkg/handler"
	"github.com/tus/tusd/v2/pkg/memorylocker"
	tusslog "golang.org/x/exp/slog"
)

const (
	UploadsPath   = "/transfer/uploads/"
	DownloadsPath = "/transfer/download/"
	DerivedPath   = "/transfer/derived/"
	ArchivesPath  = "/transfer/archive/"
	TicketHeader  = "Cloudy-Upload-Ticket"
	TokenHeader   = "Cloudy-Upload-Token"
)

type Service struct {
	cfg     Config
	log     *slog.Logger
	guard   *guard.Guard
	store   *store.Store
	objects *objects.Store
	core    *core.Client
	authz   *core.Cache
	access  *core.Batcher
	locker  *memorylocker.MemoryLocker
	tus     *handler.Handler
	tusHTTP http.Handler // tus with the base path stripped (tusd routes on relative paths)
	streams chan struct{}
	started time.Time
	stats   Stats
	faults  sync.Map // fault point -> upload id ("*" for any), development only
}

// Stats are exported in the diagnostics document.
type Stats struct {
	UploadsCreated   atomic.Int64
	UploadsFinalized atomic.Int64
	UploadsFailed    atomic.Int64
	Deduplicated     atomic.Int64
	BytesReceived    atomic.Int64
	BytesServed      atomic.Int64
	Rereads          atomic.Int64
	ActiveStreams    atomic.Int64
	ActiveDownloads  atomic.Int64
	Refused          atomic.Int64
	rereadCounter    atomic.Int64

	mu             sync.Mutex
	LastReconcile  map[string]any
	LastOrphan     map[string]any
	LastGC         map[string]any
	LastRelocate   map[string]any
	LastQuarantine map[string]any
	LastSweep      map[string]any
}

func New(cfg Config, log *slog.Logger) (*Service, error) {
	g, err := guard.New(cfg.StorageRoot, cfg.FSUUID, cfg.FloorBytes)
	if err == nil {
		g.ExpectStorageID(cfg.StorageID)
	}
	if err != nil {
		return nil, err
	}
	if err := g.EnsureArea("library"); err != nil {
		log.Warn("storage_area_not_created", "area", "library", "error", err.Error())
	}
	s := &Service{
		cfg: cfg, log: log, guard: g,
		store:   store.New(cfg.StorageRoot, g),
		objects: objects.New(cfg.StorageRoot),
		core:    core.New(cfg.CoreURL, cfg.CoreHost, cfg.ServiceSecret),
		authz:   core.NewCache(cfg.RevocationTTL),
		locker:  memorylocker.New(),
		streams: make(chan struct{}, cfg.MaxStreams),
		started: time.Now(),
	}
	// Access checks of a gallery screen arrive within a few milliseconds of each other.
	s.access = core.NewBatcher(s.core, 3*time.Millisecond, 3)
	s.store.Check = s.checkUpload
	s.store.Written = func(n int64) { s.stats.BytesReceived.Add(n) }

	composer := handler.NewStoreComposer()
	s.store.UseIn(composer)
	s.locker.UseIn(composer)
	s.tus, err = handler.NewHandler(handler.Config{
		StoreComposer:              composer,
		BasePath:                   UploadsPath,
		MaxSize:                    cfg.MaxUploadBytes,
		DisableDownload:            true, // objects are served only after commit, by serveDownload
		DisableConcatenation:       true,
		EnableExperimentalProtocol: false, // IETF resumable uploads: pending the native-app PoC
		Cors:                       &handler.CorsConfig{Disable: true},
		RespectForwardedHeaders:    true,
		NetworkTimeout:             cfg.NetworkTimeout,
		PreUploadCreateCallback:    s.preCreate,
		PreFinishResponseCallback:  s.preFinish,
		PreUploadTerminateCallback: s.preTerminate,
		Logger:                     tusslog.New(tusslog.NewJSONHandler(os.Stdout, &tusslog.HandlerOptions{Level: tusslog.LevelWarn})),
	})
	if err != nil {
		return nil, err
	}
	s.tusHTTP = http.StripPrefix(strings.TrimSuffix(UploadsPath, "/"), s.tus)
	return s, nil
}

// useGuard replaces the storage guard (tests simulate filesystem states through it).
func (s *Service) useGuard(g *guard.Guard) {
	s.guard = g
	check, written := s.store.Check, s.store.Written
	*s.store = *store.New(s.cfg.StorageRoot, g)
	s.store.Check, s.store.Written = check, written
}

// Handler serves the public transfer paths.
func (s *Service) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.Handle(UploadsPath, s.uploads())
	mux.Handle("/transfer/uploads", s.uploads())
	mux.HandleFunc(DownloadsPath, s.serveDownload)
	mux.HandleFunc(DerivedPath, s.serveDerived)
	mux.HandleFunc(ArchivesPath, s.serveArchive)
	mux.HandleFunc("/transfer/health", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
	})
	secured := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Referrer-Policy", "no-referrer")
		mux.ServeHTTP(w, r)
	})
	return s.logRequests(secured)
}

// ---- authorisation middleware around tusd ----

func (s *Service) uploads() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		id := strings.Trim(strings.TrimPrefix(r.URL.Path, strings.TrimSuffix(UploadsPath, "/")), "/")
		switch {
		case id == "" && r.Method == http.MethodPost:
			if r.Header.Get("Upload-Concat") != "" || r.Header.Get("Upload-Defer-Length") != "" {
				problem(w, 400, "unsupported_upload", "Concatenation and deferred lengths are not supported")
				return
			}
			s.tusHTTP.ServeHTTP(w, r) // the ticket is verified in preCreate
		case id == "" && r.Method == http.MethodOptions:
			s.tusHTTP.ServeHTTP(w, r)
		case id != "" && (r.Method == http.MethodHead || r.Method == http.MethodPatch || r.Method == http.MethodDelete):
			if !tokens.ValidID(id) || !tokens.VerifySession(s.cfg.SessionSecret, id, r.Header.Get(TokenHeader)) {
				s.stats.Refused.Add(1)
				problem(w, 401, "upload_token_invalid", "Missing or invalid upload token")
				return
			}
			s.serveSession(w, r, id)
		default:
			problem(w, 405, "method_not_allowed", "Method not allowed")
		}
	})
}

func (s *Service) serveSession(w http.ResponseWriter, r *http.Request, id string) {
	lock, err := s.lock(r.Context(), id)
	if err != nil {
		problem(w, 423, "upload_locked", "Upload is busy")
		return
	}
	prog, err := s.store.Progress(id)
	lock.Unlock()
	if errors.Is(err, os.ErrNotExist) {
		problem(w, 404, "upload_not_found", "Upload not found")
		return
	}
	if err != nil {
		writeTusError(w, store.StorageProblem(err))
		return
	}
	if fin := prog.Info.Finalized; fin != nil {
		// Idempotent acknowledgement: the result of a committed upload, whatever the request.
		if r.Method == http.MethodDelete {
			problem(w, 409, "upload_committed", "Upload is already committed")
			return
		}
		s.writeResult(w, r.Method, prog.Info.Size, *fin)
		return
	}
	if err := s.authorize(r.Context(), id); err != nil {
		var done *committedError
		if errors.As(err, &done) {
			// Committed in Cloudy Core, but the process stopped before recording it here (crash after
			// commit): record it now and repeat the acknowledgement.
			fin := s.recordCommitted(r.Context(), id, done)
			if r.Method == http.MethodDelete {
				problem(w, 409, "upload_committed", "Upload is already committed")
				return
			}
			s.writeResult(w, r.Method, prog.Info.Size, fin)
			return
		}
		if r.Method == http.MethodDelete && core.IsDenied(err) {
			_ = s.store.Remove(id) // revoked or expired upload: cancelling it just cleans up
			w.WriteHeader(http.StatusNoContent)
			return
		}
		writeTusError(w, s.authProblem(err))
		return
	}
	if r.Method == http.MethodPatch {
		select {
		case s.streams <- struct{}{}:
			defer func() { <-s.streams }()
		default:
			w.Header().Set("Retry-After", "5")
			problem(w, 503, "too_many_transfers", "Too many concurrent transfers")
			return
		}
		s.stats.ActiveStreams.Add(1)
		defer s.stats.ActiveStreams.Add(-1)
		if prog.Offset == prog.Info.Size {
			// All bytes are staged but the acknowledgement was lost or finalisation failed: retry it.
			s.retryFinalize(w, r, id)
			return
		}
	}
	s.tusHTTP.ServeHTTP(w, r)
}

func (s *Service) retryFinalize(w http.ResponseWriter, r *http.Request, id string) {
	off, err := strconv.ParseInt(r.Header.Get("Upload-Offset"), 10, 64)
	prog, perr := s.store.Progress(id)
	if err != nil || perr != nil || off != prog.Info.Size || r.ContentLength > 0 {
		writeTusError(w, handler.ErrMismatchOffset)
		return
	}
	lock, err := s.lock(r.Context(), id)
	if err != nil {
		problem(w, 423, "upload_locked", "Upload is busy")
		return
	}
	defer lock.Unlock()
	fin, terr := s.finalize(r.Context(), id)
	if terr != nil {
		writeTusError(w, *terr)
		return
	}
	s.writeResult(w, r.Method, prog.Info.Size, fin)
}

func (s *Service) writeResult(w http.ResponseWriter, method string, size int64, fin store.Finalized) {
	h := w.Header()
	h.Set("Tus-Resumable", "1.0.0")
	h.Set("Upload-Offset", strconv.FormatInt(size, 10))
	h.Set("Upload-Length", strconv.FormatInt(size, 10))
	h.Set("Cloudy-Ref-Id", fin.Ref)
	h.Set("Cloudy-Blob-Sha256", fin.SHA256)
	if method == http.MethodHead {
		w.WriteHeader(http.StatusOK)
		return
	}
	w.WriteHeader(http.StatusCreated)
}

func (s *Service) lock(ctx context.Context, id string) (handler.Lock, error) {
	lock, err := s.locker.NewLock(id)
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	if err := lock.Lock(ctx, func() {}); err != nil {
		return nil, err
	}
	return lock, nil
}

// preCreate verifies the ticket and opens the session in Cloudy Core (single use).
func (s *Service) preCreate(ev handler.HookEvent) (handler.HTTPResponse, handler.FileInfoChanges, error) {
	var t tokens.Ticket
	if err := tokens.Verify(s.cfg.TicketKey, ev.HTTPRequest.Header.Get(TicketHeader), "upload", time.Now(), &t); err != nil {
		s.stats.Refused.Add(1)
		code := "ticket_invalid"
		if errors.Is(err, tokens.ErrExpired) {
			code = "ticket_expired"
		}
		return handler.HTTPResponse{}, handler.FileInfoChanges{}, store.Problem(401, code, "Missing, invalid or expired upload ticket")
	}
	if ev.Upload.SizeIsDeferred || ev.Upload.Size != t.Size {
		return handler.HTTPResponse{}, handler.FileInfoChanges{}, store.Problem(400, "size_mismatch", "Upload-Length must equal the authorised size")
	}
	if err := s.guard.RequireWritable(t.Size); err != nil {
		return handler.HTTPResponse{}, handler.FileInfoChanges{}, store.StorageProblem(err)
	}
	if err := s.core.Call(ev.Context, "internal/transfer/open", map[string]any{"upload_id": t.ID, "size": t.Size}, nil); err != nil {
		return handler.HTTPResponse{}, handler.FileInfoChanges{}, s.authProblem(err)
	}
	s.stats.UploadsCreated.Add(1)
	s.log.Info("upload_created", "upload_id", t.ID, "app", t.App, "size", t.Size)
	return handler.HTTPResponse{Header: handler.HTTPHeader{TokenHeader: tokens.SessionToken(s.cfg.SessionSecret, t.ID)}},
		handler.FileInfoChanges{ID: t.ID, MetaData: handler.MetaData{}, Storage: map[string]string{
			"user": t.User, "device": t.Device, "app": t.App, "sha256": strings.ToLower(t.SHA256), "reservation": t.Reservation,
		}}, nil
}

func (s *Service) preTerminate(ev handler.HookEvent) (handler.HTTPResponse, error) {
	if err := s.core.Call(ev.Context, "internal/transfer/cancel", map[string]any{"upload_id": ev.Upload.ID}, nil); err != nil && !core.IsDenied(err) {
		return handler.HTTPResponse{}, s.authProblem(err)
	}
	s.authz.Forget(ev.Upload.ID)
	s.log.Info("upload_cancelled", "upload_id", ev.Upload.ID)
	return handler.HTTPResponse{}, nil
}

func (s *Service) preFinish(ev handler.HookEvent) (handler.HTTPResponse, error) {
	fin, terr := s.finalize(ev.Context, ev.Upload.ID)
	if terr != nil {
		return handler.HTTPResponse{}, *terr
	}
	return handler.HTTPResponse{StatusCode: http.StatusCreated, Header: handler.HTTPHeader{
		"Cloudy-Ref-Id": fin.Ref, "Cloudy-Blob-Sha256": fin.SHA256}}, nil
}

// authorize asks Cloudy Core whether the upload may continue (device, account, session state);
// successful answers are cached for RevocationTTL.
// committedError reports that Cloudy Core has already committed the upload (never cached).
type committedError struct {
	RefID  string `json:"ref_id"`
	BlobID string `json:"blob_id"`
	SHA256 string `json:"sha256"`
}

func (e *committedError) Error() string { return "upload committed" }

func (s *Service) authorize(ctx context.Context, id string) error {
	return s.authz.Check(id, func() error {
		var out struct {
			Committed *committedError `json:"committed"`
		}
		if err := s.core.Call(ctx, "internal/transfer/check", map[string]any{"upload_id": id}, &out); err != nil {
			return err
		}
		if out.Committed != nil {
			return out.Committed
		}
		return nil
	})
}

// recordCommitted marks staging as finalised for an upload Cloudy Core has committed; the object was
// placed before the commit, so the staged copy can go.
func (s *Service) recordCommitted(ctx context.Context, id string, c *committedError) store.Finalized {
	fin := store.Finalized{Ref: c.RefID, Blob: c.BlobID, SHA256: c.SHA256, At: time.Now().UTC()}
	if lock, err := s.lock(ctx, id); err == nil {
		if err := s.store.MarkFinalized(id, fin); err != nil {
			s.log.Warn("mark_finalized_failed", "upload_id", id, "error", err.Error())
		}
		lock.Unlock()
	}
	s.authz.Forget(id)
	s.log.Info("commit_recovered", "upload_id", id, "ref_id", c.RefID)
	return fin
}

// checkUpload runs before and during every write (every 8 MiB or 2 s).
func (s *Service) checkUpload(ctx context.Context, id string, remaining int64) error {
	if err := s.guard.RequireWritable(remaining); err != nil {
		return store.StorageProblem(err)
	}
	if err := s.authorize(ctx, id); err != nil {
		return s.authProblem(err)
	}
	return nil
}

func (s *Service) authProblem(err error) handler.Error {
	var ce *core.Error
	if errors.As(err, &ce) && ce.Status >= 400 && ce.Status < 500 {
		code := ce.Code
		if code == "" {
			code = "upload_refused"
		}
		status := ce.Status
		if status == 401 {
			status = 403 // the client authenticated with a valid token; Core refused the upload itself
		}
		return store.Problem(status, code, "Upload refused")
	}
	s.log.Warn("core_unavailable", "error", err.Error())
	return store.Problem(503, "core_unavailable", "Service temporarily unavailable")
}

// ---- diagnostics ----

func (s *Service) Diagnostics() map[string]any {
	var mem runtimeMem
	mem.read()
	staged, _ := s.store.List()
	s.stats.mu.Lock()
	defer s.stats.mu.Unlock()
	return map[string]any{
		"service": "cloudy-transfer", "version": Version, "tusd": TusdVersion, "go": goVersion(),
		"uptime_seconds": int64(time.Since(s.started).Seconds()),
		"storage":        s.guard.Check(),
		"uploads": map[string]any{
			"created": s.stats.UploadsCreated.Load(), "finalized": s.stats.UploadsFinalized.Load(),
			"failed": s.stats.UploadsFailed.Load(), "deduplicated": s.stats.Deduplicated.Load(),
			"rereads": s.stats.Rereads.Load(), "active_streams": s.stats.ActiveStreams.Load(),
			"staged": len(staged), "bytes_received": s.stats.BytesReceived.Load(), "refused": s.stats.Refused.Load(),
		},
		"downloads": map[string]any{"active": s.stats.ActiveDownloads.Load(), "bytes_served": s.stats.BytesServed.Load()},
		"memory":    mem,
		"last":      map[string]any{"reconcile": s.stats.LastReconcile, "orphan_scan": s.stats.LastOrphan, "gc": s.stats.LastGC, "sweep": s.stats.LastSweep, "relocate": s.stats.LastRelocate, "quarantine": s.stats.LastQuarantine},
	}
}

// InternalHandler serves health, diagnostics and (development only) fault injection on the
// internal listener, which is reachable only from the backend network.
func (s *Service) InternalHandler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /internal/health", func(w http.ResponseWriter, r *http.Request) {
		st := s.guard.Check()
		status := http.StatusOK
		if !st.Ready {
			status = http.StatusServiceUnavailable
		}
		writeJSON(w, status, map[string]any{"status": map[bool]string{true: "ok", false: "unavailable"}[st.Ready], "storage": st})
	})
	mux.HandleFunc("GET /internal/status", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, http.StatusOK, s.Diagnostics())
	})
	mux.HandleFunc("POST /internal/scrub", func(w http.ResponseWriter, r *http.Request) {
		var expected []objects.Expected
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 64<<20)).Decode(&expected); err != nil {
			problem(w, 400, "invalid_json", "Invalid JSON")
			return
		}
		if err := s.guard.RequireReadable(); err != nil {
			writeTusError(w, store.StorageProblem(err))
			return
		}
		writeJSON(w, http.StatusOK, s.objects.Scrub(expected))
	})
	mux.HandleFunc("POST /internal/reconcile", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, http.StatusOK, map[string]any{"pending": s.Reconcile(r.Context()), "orphans": s.OrphanScan(r.Context()), "gc": s.CollectGarbage(r.Context()), "sweep": s.Sweep(r.Context()), "relocate": s.Relocate(r.Context()), "quarantine": s.ExpireQuarantine(r.Context())})
	})
	if s.cfg.Environment == "development" {
		mux.HandleFunc("POST /internal/faults", func(w http.ResponseWriter, r *http.Request) {
			var f struct {
				Point    string `json:"point"`
				UploadID string `json:"upload_id"`
			}
			if json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096)).Decode(&f) != nil {
				problem(w, 400, "invalid_json", "Invalid JSON")
				return
			}
			switch f.Point {
			case "kill_now", "stop_now":
				// Crash (SIGKILL) or graceful stop (SIGTERM) shortly after answering: restart drills.
				sig := map[string]syscall.Signal{"kill_now": syscall.SIGKILL, "stop_now": syscall.SIGTERM}[f.Point]
				s.log.Warn("fault_triggered", "point", f.Point)
				w.WriteHeader(http.StatusNoContent)
				go func() { time.Sleep(200 * time.Millisecond); _ = syscall.Kill(os.Getpid(), sig) }()
			case "after_verify", "after_intent", "after_place", "after_commit":
				s.faults.Store(f.Point, f.UploadID)
				s.log.Warn("fault_armed", "point", f.Point, "upload_id", f.UploadID)
				w.WriteHeader(http.StatusNoContent)
			default:
				problem(w, 400, "unknown_fault", "Unknown fault point")
			}
		})
	}
	return mux
}

// fault kills the process at an armed point (development only; tests crash recovery).
func (s *Service) fault(point, id string) {
	if v, ok := s.faults.Load(point); ok && (v == "*" || v == id) {
		s.log.Warn("fault_triggered", "point", point, "upload_id", id)
		_ = syscall.Kill(os.Getpid(), syscall.SIGKILL)
		time.Sleep(time.Minute)
	}
}

// ---- helpers ----

func problem(w http.ResponseWriter, status int, code, title string) {
	writeTusError(w, store.Problem(status, code, title))
}

func writeTusError(w http.ResponseWriter, e handler.Error) {
	for k, v := range e.HTTPResponse.Header {
		w.Header().Set(k, v)
	}
	w.WriteHeader(e.HTTPResponse.StatusCode)
	_, _ = w.Write([]byte(e.HTTPResponse.Body))
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

type statusWriter struct {
	http.ResponseWriter
	status int
	bytes  int64
}

func (w *statusWriter) WriteHeader(code int) {
	if w.status == 0 || w.status < 200 {
		w.status = code
	}
	w.ResponseWriter.WriteHeader(code)
}

func (w *statusWriter) Write(b []byte) (int, error) {
	if w.status == 0 {
		w.status = 200
	}
	n, err := w.ResponseWriter.Write(b)
	w.bytes += int64(n)
	return n, err
}

func (w *statusWriter) Unwrap() http.ResponseWriter { return w.ResponseWriter }

// logRequests writes one structured line per request. Paths that carry tokens are redacted and
// no header is ever logged.
func (s *Service) logRequests(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		sw := &statusWriter{ResponseWriter: w}
		next.ServeHTTP(sw, r)
		path := r.URL.Path
		for _, prefix := range []string{DownloadsPath, DerivedPath, ArchivesPath} {
			if strings.HasPrefix(path, prefix) {
				path = prefix + "[redacted]"
			}
		}
		in := r.ContentLength
		if r.Method == http.MethodPatch && sw.status < 300 {
			if off := sw.Header().Get("Upload-Offset"); off != "" {
				in = -1
			}
		}
		s.log.Info("request", "method", r.Method, "path", path, "status", sw.status,
			"bytes_out", sw.bytes, "content_length", in, "ms", time.Since(start).Milliseconds(),
			"request_id", r.Header.Get("X-Request-Id"))
	})
}
