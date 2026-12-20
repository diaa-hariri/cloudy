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
	go every(s.cfg.GCInterval, func(c context.Context) { s.Relocate(c) })
	go every(s.cfg.OrphanScanEvery, func(c context.Context) { s.ExpireQuarantine(c) })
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
	ObjectPath string `json:"object_path"`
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
		if !objects.ValidRel(b.ObjectKey, b.ObjectPath) {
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
	placed := s.objectIntact(b.ObjectKey, b.ObjectPath, b.Size, b.SHA256)
	if !placed {
		staged := s.store.DataPath(b.UploadID)
		sum, n, err := objects.HashFile(staged)
		if err == nil && n == b.Size && sum == b.SHA256 {
			placed = s.objects.Place(staged, b.ObjectKey, b.ObjectPath) == nil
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
			_ = s.objects.Quarantine(b.ObjectKey, b.ObjectPath, "refused")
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
	if p, err := s.objects.Resolve(b.ObjectKey, b.ObjectPath); err == nil && fileExistsAt(p) {
		_ = s.objects.Quarantine(b.ObjectKey, b.ObjectPath, "integrity")
	}
	_ = s.core.Call(ctx, "internal/transfer/fail", map[string]any{"upload_id": b.UploadID, "reason": "unrecoverable"}, nil)
	if fileExistsAt(s.store.DataPath(b.UploadID)) {
		_ = s.objects.QuarantineFile(s.store.DataPath(b.UploadID), "integrity", b.UploadID)
	}
	_ = s.store.Remove(b.UploadID)
	s.log.Warn("reconciled_failed", "upload_id", b.UploadID, "blob_id", b.BlobID)
	return "failed"
}

// ScanPage is the number of files or records per Core call of a scan (Core's limit is 1000).
const ScanPage = 1000

// OrphanScan compares the object area with Cloudy Core in bounded pages (memory stays flat however
// large the library): files are walked and judged a page at a time, then the live records are paged
// through to find files that are absent. Unknown files are quarantined, never deleted; a second name
// of an object that no record points to is removed when it is the same file as the recorded name,
// otherwise quarantined. Core skips files younger than an hour and stops the scan when a storage hold
// is taken while it runs (files may have moved).
func (s *Service) OrphanScan(ctx context.Context) map[string]any {
	res := map[string]any{"at": time.Now().UTC()}
	defer s.record(&s.stats.LastOrphan, res)
	if err := s.guard.RequireWritable(0); err != nil {
		res["error"] = err.Error()
		return res
	}
	started := time.Now().UTC()
	stamp := started.Format(time.RFC3339)
	var found, quarantined, removed int
	var orphans []string
	held := false
	page := make([]map[string]any, 0, ScanPage)
	judge := func() error {
		if len(page) == 0 {
			return nil
		}
		var out struct {
			Held    bool `json:"held"`
			Unknown []struct {
				Key  string `json:"key"`
				Path string `json:"path"`
			} `json:"unknown"`
			Stray []struct {
				Key      string `json:"key"`
				Path     string `json:"path"`
				Recorded string `json:"recorded"`
			} `json:"stray"`
		}
		err := s.core.Call(ctx, "internal/storage/reconcile/check", map[string]any{"objects": page, "started_at": stamp}, &out)
		page = page[:0]
		if err != nil {
			return err
		}
		if out.Held {
			held = true
			return errScanHeld
		}
		for _, u := range out.Unknown {
			if s.objects.Quarantine(u.Key, u.Path, "orphans") == nil {
				quarantined++
				orphans = append(orphans, u.Key)
			}
		}
		for _, st := range out.Stray {
			if st.Recorded != "" && s.objects.Unlink(st.Key, st.Path, st.Recorded) == nil {
				removed++ // a second name of the same file
				continue
			}
			if st.Recorded != "" {
				// Never move a name away while the recorded one is absent: it may hold the only bytes.
				if p, err := s.objects.Resolve(st.Key, st.Recorded); err != nil || !fileExistsAt(p) {
					s.log.Warn("stray_kept_recorded_missing", "object_key", st.Key)
					continue
				}
			}
			if s.objects.Quarantine(st.Key, st.Path, "orphans") == nil {
				quarantined++
				orphans = append(orphans, st.Key)
			}
		}
		return nil
	}
	err := s.objects.Walk(func(o objects.Object) error {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		found++
		page = append(page, map[string]any{"key": o.Key, "path": o.Rel, "age": int64(time.Since(o.ModTime).Seconds())})
		if len(page) == ScanPage {
			return judge()
		}
		return nil
	})
	if err == nil {
		err = judge()
	}
	if len(orphans) > 0 {
		for i := 0; i < len(orphans); i += ScanPage {
			_ = s.core.Call(ctx, "internal/storage/orphans", map[string]any{"keys": orphans[i:min(i+ScanPage, len(orphans))]}, nil)
		}
		s.log.Warn("orphans_quarantined", "count", len(orphans))
	}
	res["objects"], res["quarantined"], res["removed_names"] = found, quarantined, removed
	if held {
		res["held"] = true
		return res
	}
	if err != nil {
		res["error"] = err.Error()
		return res
	}
	missing, err := s.findMissing(ctx, stamp)
	if errors.Is(err, errScanHeld) {
		res["held"] = true
	} else if err != nil {
		res["error"] = err.Error()
	}
	res["missing"] = missing
	return res
}

// quarantineNow is the clock of quarantine expiry (tests move it forward: inode change times cannot
// be set back).
var quarantineNow = time.Now

var errScanHeld = errors.New("storage hold: scan stood down")

// findMissing pages through the live records and reports those whose recorded file is absent.
func (s *Service) findMissing(ctx context.Context, stamp string) (int, error) {
	after, total := "", 0
	var absent []string
	report := func() error {
		if len(absent) == 0 {
			return nil
		}
		var out struct {
			Held    bool     `json:"held"`
			Missing []string `json:"missing"`
		}
		err := s.core.Call(ctx, "internal/storage/reconcile/missing", map[string]any{"keys": absent, "started_at": stamp}, &out)
		absent = absent[:0]
		if err != nil {
			return err
		}
		if out.Held {
			return errScanHeld
		}
		total += len(out.Missing)
		return nil
	}
	for {
		if ctx.Err() != nil {
			return total, ctx.Err()
		}
		var page struct {
			Held  bool `json:"held"`
			Items []struct {
				Key  string `json:"key"`
				Path string `json:"path"`
			} `json:"items"`
			Next string `json:"next"`
		}
		if err := s.core.Call(ctx, "internal/storage/reconcile/live", map[string]any{"after": after, "limit": ScanPage, "started_at": stamp}, &page); err != nil {
			return total, err
		}
		if page.Held {
			return total, errScanHeld
		}
		for _, it := range page.Items {
			p, err := s.objects.Resolve(it.Key, it.Path)
			if err == nil && fileExistsAt(p) {
				continue
			}
			absent = append(absent, it.Key)
			if len(absent) == ScanPage {
				if err := report(); err != nil {
					return total, err
				}
			}
		}
		if page.Next == "" {
			break
		}
		after = page.Next
	}
	return total, report()
}

// ExpireQuarantine deletes quarantined files that no record governs once the quarantine retention
// period has passed since they were quarantined (their inode change time: the move into quarantine).
// Files whose key belongs to a live object are kept and reported: they may be the only bytes.
func (s *Service) ExpireQuarantine(ctx context.Context) map[string]any {
	res := map[string]any{"at": time.Now().UTC()}
	defer s.record(&s.stats.LastQuarantine, res)
	if err := s.guard.RequireWritable(0); err != nil {
		res["error"] = err.Error()
		return res
	}
	type entry struct {
		kind, name, key string
		changed         time.Time
	}
	purged, kept := 0, 0
	var reported []string
	var batch []entry
	flush := func() error {
		if len(batch) == 0 {
			return nil
		}
		items := make([]map[string]string, len(batch))
		for i, e := range batch {
			items[i] = map[string]string{"key": e.key, "kind": e.kind}
		}
		var out struct {
			RetentionDays int      `json:"retention_days"`
			Actions       []string `json:"actions"`
		}
		err := s.core.Call(ctx, "internal/storage/quarantine/check", map[string]any{"items": items}, &out)
		defer func() { batch = batch[:0] }()
		if err != nil {
			return err
		}
		if len(out.Actions) != len(batch) || out.RetentionDays < 1 {
			return errors.New("bad quarantine answer")
		}
		cutoff := quarantineNow().Add(-time.Duration(out.RetentionDays) * 24 * time.Hour)
		for i, e := range batch {
			switch {
			case out.Actions[i] == "report":
				reported = append(reported, e.key)
			case out.Actions[i] == "purge" && e.changed.Before(cutoff):
				if s.objects.PurgeQuarantinedName(e.kind, e.name) == nil {
					purged++
				}
			default:
				kept++
			}
		}
		return nil
	}
	err := s.objects.WalkQuarantine(func(kind, name, key string, changed time.Time) error {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		batch = append(batch, entry{kind, name, key, changed})
		if len(batch) == ScanPage {
			return flush()
		}
		return nil
	})
	if err == nil {
		err = flush()
	}
	if purged > 0 || len(reported) > 0 {
		r := reported
		if len(r) > ScanPage {
			r = r[:ScanPage]
		}
		_ = s.core.Call(ctx, "internal/storage/quarantine/report", map[string]any{"purged": purged, "reported": r}, nil)
	}
	res["purged"], res["kept"], res["reported"] = purged, kept, len(reported)
	if err != nil {
		res["error"] = err.Error()
	}
	return res
}

type moveItem struct {
	BlobID    string `json:"blob_id"`
	ObjectKey string `json:"object_key"`
	From      string `json:"from"`
	To        string `json:"to"`
	Path      string `json:"path"`
	Keep      string `json:"keep"`
}

// Relocate executes the moves Cloudy Core decided (storage/relocate.py): a second name at the
// target (hard link, never a copy, never over an existing file), then, once Core has switched the
// recorded name and a grace period has passed, removal of the old name if it is the same file.
func (s *Service) Relocate(ctx context.Context) map[string]any {
	res := map[string]any{"at": time.Now().UTC()}
	defer s.record(&s.stats.LastRelocate, res)
	if err := s.guard.RequireWritable(0); err != nil {
		res["error"] = err.Error()
		return res
	}
	var claim struct {
		Link   []moveItem `json:"link"`
		Unlink []moveItem `json:"unlink"`
		Paused bool       `json:"paused"`
	}
	if err := s.core.Call(ctx, "internal/storage/relocate/claim", map[string]any{"limit": 200}, &claim); err != nil {
		res["error"] = err.Error()
		return res
	}
	linked, unlinked := []map[string]string{}, []map[string]string{}
	failed := []map[string]string{}
	for _, it := range claim.Link {
		if err := s.objects.Link(it.ObjectKey, it.From, it.To); err != nil {
			failed = append(failed, map[string]string{"blob_id": it.BlobID, "error": err.Error()})
			continue
		}
		linked = append(linked, map[string]string{"blob_id": it.BlobID, "from": it.From, "to": it.To})
	}
	for _, it := range claim.Unlink {
		if err := s.objects.Unlink(it.ObjectKey, it.Path, it.Keep); err != nil {
			failed = append(failed, map[string]string{"blob_id": it.BlobID, "error": "unlink: " + err.Error()})
			continue
		}
		unlinked = append(unlinked, map[string]string{"blob_id": it.BlobID, "path": it.Path})
	}
	if len(linked)+len(unlinked)+len(failed) > 0 {
		if err := s.core.Call(ctx, "internal/storage/relocate/report", map[string]any{"linked": linked, "unlinked": unlinked, "failed": failed}, nil); err != nil {
			res["error"] = err.Error()
		}
	}
	res["paused"], res["linked"], res["unlinked"], res["failed"] = claim.Paused, len(linked), len(unlinked), len(failed)
	return res
}

type gcItem struct {
	BlobID     string `json:"blob_id"`
	ObjectKey  string `json:"object_key"`
	ObjectPath string `json:"object_path"`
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
		err := s.objects.Quarantine(it.ObjectKey, it.ObjectPath, "gc")
		if errors.Is(err, fs.ErrNotExist) && (s.objects.Quarantined("gc", it.ObjectKey) || s.objects.Quarantined("orphans", it.ObjectKey)) {
			err = nil // a claim handed out again: the file was moved before its result was lost
		}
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
			err = s.objects.Delete(it.ObjectKey, it.ObjectPath)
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
	removed, failed := 0, 0
	// Core accepts at most 1000 ids per call (internal/transfer/states); asking for all of them at
	// once stopped the sweep for good once more than 1000 records had accumulated (2026-12-12).
	for start := 0; start < len(ids); start += SweepBatch {
		if ctx.Err() != nil {
			break
		}
		batch := ids[start:min(start+SweepBatch, len(ids))]
		var out struct {
			States map[string]string `json:"states"`
		}
		if err := s.core.Call(ctx, "internal/transfer/states", map[string]any{"upload_ids": batch}, &out); err != nil {
			failed++
			res["error"] = err.Error()
			continue // the next batches are independent; this one is asked again at the next sweep
		}
		removed += s.sweepBatch(ctx, batch, out.States)
	}
	res["removed"], res["batches"], res["failed_batches"] = removed, (len(ids)+SweepBatch-1)/SweepBatch, failed
	return res
}

// SweepBatch is the number of staged uploads asked about per Core call (Core's limit is 1000).
const SweepBatch = 500

// sweepBatch decides, from Core's states, which staged uploads of one batch to remove. Each removal
// takes the upload's lock, so an upload that is being written (or resumed) is never touched.
func (s *Service) sweepBatch(ctx context.Context, ids []string, states map[string]string) int {
	removed := 0
	for _, id := range ids {
		info, err := s.store.ReadInfo(id)
		if err != nil {
			continue
		}
		age := time.Since(info.Created)
		state, known := states[id]
		if !known {
			continue // not answered (never expected): decide at the next sweep, never by default
		}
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
	return removed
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
