package service

import (
	"context"
	"errors"
	"io/fs"
	"os"
	"runtime"
	"runtime/debug"
	"time"

	"cloudy/transfer/internal/core"
	"cloudy/transfer/internal/objects"
	"cloudy/transfer/internal/store"
)

const Version = "0.1.0-dev"

// TusdVersion is the tusd module version compiled in (read from the build information).
var TusdVersion = func() string {
	if info, ok := debug.ReadBuildInfo(); ok {
		for _, m := range info.Deps {
			if m.Path == "github.com/tus/tusd/v2" {
				return m.Version
			}
		}
	}
	return "unknown"
}()

func goVersion() string { return runtime.Version() }

type runtimeMem struct {
	HeapAllocBytes uint64 `json:"heap_alloc_bytes"`
	SysBytes       uint64 `json:"sys_bytes"`
	Goroutines     int    `json:"goroutines"`
}

func (m *runtimeMem) read() {
	var ms runtime.MemStats
	runtime.ReadMemStats(&ms)
	m.HeapAllocBytes, m.SysBytes, m.Goroutines = ms.HeapAlloc, ms.Sys, runtime.NumGoroutine()
}

// Run starts the background jobs and blocks until ctx is cancelled. Reconciliation runs first, so
// pending finalisations interrupted by a crash are resolved right after a restart.
func (s *Service) Run(ctx context.Context) {
	s.ReportVolume(ctx)
	s.Reconcile(ctx)
	s.OrphanScan(ctx)
	every := func(d time.Duration, f func(context.Context)) {
		t := time.NewTicker(d)
		defer t.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-t.C:
				f(ctx)
			}
		}
	}
	go every(s.cfg.VolumeInterval, s.ReportVolume)
	go every(s.cfg.ReconcileEvery, func(c context.Context) { s.Reconcile(c) })
	go every(s.cfg.OrphanScanEvery, func(c context.Context) { s.OrphanScan(c) })
	go every(s.cfg.GCInterval, func(c context.Context) { s.CollectGarbage(c) })
	every(s.cfg.SweepInterval, func(c context.Context) { s.Sweep(c) })
}

// ReportVolume sends the guard's view (identity, writability, statfs free space) to Cloudy Core,
// which refuses new reservations when the report is stale or the volume is not writable.
func (s *Service) ReportVolume(ctx context.Context) {
	st := s.guard.Check()
	if !st.Writable {
		s.log.Warn("storage_not_writable", "reason", st.Reason, "detail", st.Detail)
	}
	if err := s.core.Call(ctx, "internal/storage/volume", st, nil); err != nil {
		s.log.Warn("volume_report_failed", "error", err.Error())
	}
}

type pendingBlob struct {
	BlobID     string `json:"blob_id"`
	UploadID   string `json:"upload_id"`
	ObjectKey  string `json:"object_key"`
	Size       int64  `json:"size"`
	SHA256     string `json:"sha256"`
	AgeSeconds int64  `json:"age_seconds"`
}

// Reconcile resolves Blobs left pending by an interrupted finalisation (03 §10 crash matrix):
// placed and intact -> commit; staged and intact -> place and commit; otherwise fail after the
// timeout. Bytes that cannot be committed are quarantined, never deleted.
func (s *Service) Reconcile(ctx context.Context) map[string]any {
	res := map[string]any{"at": time.Now().UTC(), "committed": 0, "failed": 0, "waiting": 0}
	defer s.record(&s.stats.LastReconcile, res)
	if err := s.guard.RequireWritable(0); err != nil {
		res["error"] = err.Error()
		return res
	}
	var out struct {
		Blobs []pendingBlob `json:"blobs"`
	}
	if err := s.core.Call(ctx, "internal/transfer/pending", map[string]any{}, &out); err != nil {
		res["error"] = err.Error()
		return res
	}
	for _, b := range out.Blobs {
		if !objects.ValidKey(b.ObjectKey) {
			continue
		}
		lock, err := s.lock(ctx, b.UploadID)
		if err != nil {
			continue
		}
		outcome := s.reconcileOne(ctx, b)
		lock.Unlock()
		res[outcome] = res[outcome].(int) + 1
	}
	return res
}

func (s *Service) reconcileOne(ctx context.Context, b pendingBlob) string {
	placed := s.objectIntact(b.ObjectKey, b.Size, b.SHA256)
	if !placed {
		staged := s.store.DataPath(b.UploadID)
		sum, n, err := objects.HashFile(staged)
		if err == nil && n == b.Size && sum == b.SHA256 {
			placed = s.objects.Place(staged, b.ObjectKey) == nil
		}
	}
	if placed {
		var commit commitResult
		err := s.core.Call(ctx, "internal/transfer/commit", map[string]any{
			"upload_id": b.UploadID, "blob_id": b.BlobID, "reconciled": true}, &commit)
		switch {
		case err == nil:
			_ = s.store.MarkFinalized(b.UploadID, store.Finalized{Ref: commit.RefID, Blob: commit.BlobID, SHA256: b.SHA256, At: time.Now().UTC()})
			s.log.Info("reconciled_commit", "upload_id", b.UploadID, "blob_id", b.BlobID)
			return "committed"
		case core.IsDenied(err):
			_ = s.objects.Quarantine(b.ObjectKey, "refused")
			_ = s.core.Call(ctx, "internal/transfer/fail", map[string]any{"upload_id": b.UploadID, "reason": "refused"}, nil)
			_ = s.store.Remove(b.UploadID)
			return "failed"
		default:
			return "waiting"
		}
	}
	if time.Duration(b.AgeSeconds)*time.Second < s.cfg.PendingTimeout {
		return "waiting" // the client may still retry the final request
	}
	if p, err := s.objects.Path(b.ObjectKey); err == nil && fileExistsAt(p) {
		_ = s.objects.Quarantine(b.ObjectKey, "integrity")
	}
	_ = s.core.Call(ctx, "internal/transfer/fail", map[string]any{"upload_id": b.UploadID, "reason": "unrecoverable"}, nil)
	if fileExistsAt(s.store.DataPath(b.UploadID)) {
		_ = s.objects.QuarantineFile(s.store.DataPath(b.UploadID), "integrity", b.UploadID)
	}
	_ = s.store.Remove(b.UploadID)
	s.log.Warn("reconciled_failed", "upload_id", b.UploadID, "blob_id", b.BlobID)
	return "failed"
}

// OrphanScan compares the object area with Cloudy Core: objects without a Blob are quarantined
// (never deleted) and Blobs whose object is missing are reported by Core.
func (s *Service) OrphanScan(ctx context.Context) map[string]any {
	res := map[string]any{"at": time.Now().UTC()}
	defer s.record(&s.stats.LastOrphan, res)
	if err := s.guard.RequireWritable(0); err != nil {
		res["error"] = err.Error()
		return res
	}
	started := time.Now().UTC()
	keys, err := s.objects.Keys()
	if err != nil {
		res["error"] = err.Error()
		return res
	}
	var out struct {
		Unknown []string `json:"unknown"`
		Missing []string `json:"missing"`
	}
	if err := s.core.Call(ctx, "internal/storage/reconcile", map[string]any{
		"keys": keys, "started_at": started.Format(time.RFC3339)}, &out); err != nil {
		res["error"] = err.Error()
		return res
	}
	var quarantined []string
	for _, key := range out.Unknown {
		if err := s.objects.Quarantine(key, "orphans"); err == nil {
			quarantined = append(quarantined, key)
		}
	}
	if len(quarantined) > 0 {
		_ = s.core.Call(ctx, "internal/storage/orphans", map[string]any{"keys": quarantined}, nil)
		s.log.Warn("orphans_quarantined", "count", len(quarantined))
	}
	res["objects"], res["quarantined"], res["missing"] = len(keys), len(quarantined), len(out.Missing)
	return res
}

type gcItem struct {
	BlobID    string `json:"blob_id"`
	ObjectKey string `json:"object_key"`
}

// CollectGarbage executes what Cloudy Core decided under row locks: unreferenced Blobs past their
// grace period are moved to quarantine/gc, quarantined Blobs past retention are deleted, and Blobs
// their owner deleted for good are deleted at once with their derived files (D-150). A deletion that
// fails is reported with its error and claimed again at the next pass.
func (s *Service) CollectGarbage(ctx context.Context) map[string]any {
	res := map[string]any{"at": time.Now().UTC()}
	defer s.record(&s.stats.LastGC, res)
	if err := s.guard.RequireWritable(0); err != nil {
		res["error"] = err.Error()
		return res
	}
	var claim struct {
		Quarantine []gcItem `json:"quarantine"`
		Purge      []gcItem `json:"purge"`
		Delete     []gcItem `json:"delete"`
		Paused     bool     `json:"paused"`
	}
	if err := s.core.Call(ctx, "internal/storage/gc/claim", map[string]any{"limit": 200}, &claim); err != nil {
		res["error"] = err.Error()
		return res
	}
	done := map[string]any{}
	quarantined, purged, missing, deleted := []string{}, []string{}, []string{}, []string{}
	failed := []map[string]string{}
	for _, it := range claim.Quarantine {
		err := s.objects.Quarantine(it.ObjectKey, "gc")
		if err == nil || errors.Is(err, fs.ErrNotExist) {
			_ = s.objects.RemoveDerived(it.ObjectKey) // regenerable; never served for an unreferenced object
		}
		switch {
		case err == nil:
			quarantined = append(quarantined, it.BlobID)
		case errors.Is(err, fs.ErrNotExist):
			missing = append(missing, it.BlobID)
		}
	}
	for _, it := range claim.Purge {
		_ = s.objects.RemoveDerived(it.ObjectKey) // again: a job may have finished after the quarantine
		if err := s.objects.PurgeQuarantined("gc", it.ObjectKey); err == nil {
			purged = append(purged, it.BlobID)
		}
	}
	for _, it := range claim.Delete {
		err := s.objects.RemoveDerived(it.ObjectKey)
		if err == nil {
			err = s.objects.Delete(it.ObjectKey)
		}
		if err != nil {
			s.log.Warn("gc_delete_failed", "blob", it.BlobID, "error", err.Error())
			failed = append(failed, map[string]string{"blob_id": it.BlobID, "error": err.Error()})
			continue
		}
		deleted = append(deleted, it.BlobID)
	}
	done["quarantined"], done["purged"], done["missing"] = quarantined, purged, missing
	done["deleted"], done["failed"] = deleted, failed
	if len(claim.Quarantine)+len(claim.Purge)+len(claim.Delete) > 0 {
		if err := s.core.Call(ctx, "internal/storage/gc/done", done, nil); err != nil {
			res["error"] = err.Error()
		}
	}
	res["paused"], res["quarantined"], res["purged"] = claim.Paused, len(quarantined), len(purged)
	res["deleted"], res["delete_failed"] = len(deleted), len(failed)
	return res
}

// Sweep removes staging files of uploads that Cloudy Core no longer considers active (cancelled,
// expired, failed or unknown), and acknowledgement records of committed uploads after a while.
// This is Cloudy's upload expiration, which tusd does not provide.
func (s *Service) Sweep(ctx context.Context) map[string]any {
	res := map[string]any{"at": time.Now().UTC(), "removed": 0}
	defer s.record(&s.stats.LastSweep, res)
	ids, err := s.store.List()
	if err != nil || len(ids) == 0 {
		return res
	}
	var out struct {
		States map[string]string `json:"states"`
	}
	if err := s.core.Call(ctx, "internal/transfer/states", map[string]any{"upload_ids": ids}, &out); err != nil {
		res["error"] = err.Error()
		return res
	}
	removed := 0
	for _, id := range ids {
		info, err := s.store.ReadInfo(id)
		if err != nil {
			continue
		}
		age := time.Since(info.Created)
		state := out.States[id]
		remove := false
		switch {
		case info.Finalized != nil:
			remove = time.Since(info.Finalized.At) > s.cfg.FinalizedKeep
		case state == "cancelled" || state == "expired" || state == "failed" || state == "revoked":
			remove = true
		case state == "committed":
			// Committed by Core but not recorded here (crash after commit): record it, so the
			// client can still fetch its acknowledgement and the staged copy is released.
			var done *committedError
			if err := s.authorize(ctx, id); errors.As(err, &done) {
				s.recordCommitted(ctx, id, done)
			}
			continue
		case state == "unknown" || state == "":
			remove = age > s.cfg.AbandonedAfter
		}
		if !remove {
			continue
		}
		lock, err := s.lock(ctx, id)
		if err != nil {
			continue
		}
		if err := s.store.Remove(id); err == nil {
			removed++
			s.log.Info("staging_removed", "upload_id", id, "state", state)
		}
		lock.Unlock()
	}
	res["removed"] = removed
	return res
}

func (s *Service) record(slot *map[string]any, v map[string]any) {
	s.stats.mu.Lock()
	*slot = v
	s.stats.mu.Unlock()
}

func fileExistsAt(p string) bool {
	_, err := os.Lstat(p)
	return err == nil
}
