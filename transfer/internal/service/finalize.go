package service

import (
	"context"
	"errors"
	"io/fs"
	"time"

	"cloudy/transfer/internal/core"
	"cloudy/transfer/internal/objects"
	"cloudy/transfer/internal/store"

	"github.com/tus/tusd/v2/pkg/handler"
)

type intentResult struct {
	BlobID     string `json:"blob_id"`
	ObjectKey  string `json:"object_key"`
	ObjectPath string `json:"object_path"`
	Dedup      bool   `json:"dedup"`
}

type commitResult struct {
	RefID  string `json:"ref_id"`
	BlobID string `json:"blob_id"`
	SHA256 string `json:"sha256"`
}

// finalize runs the crash-consistent sequence of Revision 1, 03 §10, holding the upload lock:
// verify -> intent (Blob pending) -> place (rename + fsync) -> commit (re-authorised) -> acknowledge.
// Every step is idempotent, so a retried request (or the reconciler) can resume after a crash at
// any point without double-committing or losing acknowledged data.
func (s *Service) finalize(ctx context.Context, id string) (store.Finalized, *handler.Error) {
	fail := func(e handler.Error) (store.Finalized, *handler.Error) { return store.Finalized{}, &e }
	started := time.Now()

	if err := s.guard.RequireWritable(0); err != nil {
		return fail(store.StorageProblem(err))
	}
	prog, err := s.store.Progress(id)
	if err != nil {
		return fail(store.StorageProblem(err))
	}
	if prog.Info.Finalized != nil {
		return *prog.Info.Finalized, nil
	}
	if prog.Offset != prog.Info.Size {
		return fail(store.Problem(409, "upload_incomplete", "Upload is incomplete"))
	}

	// Verify: the incremental hash, and a bounded-memory re-read of the staged bytes when the
	// session crossed a restart, for large files and on a periodic sample.
	sum := prog.SHA256
	n := s.stats.rereadCounter.Add(1)
	if prog.Restarted || prog.Info.Size >= s.cfg.RereadMinBytes || (s.cfg.RereadEvery > 0 && n%s.cfg.RereadEvery == 0) {
		s.stats.Rereads.Add(1)
		disk, size, err := objects.HashFile(s.store.DataPath(id))
		if err != nil {
			return fail(store.StorageProblem(err))
		}
		if size != prog.Info.Size || disk != sum {
			s.log.Error("staging_corrupt", "upload_id", id)
			return fail(s.rejectUpload(ctx, id, "integrity_error", store.Problem(500, "integrity_error", "Stored bytes failed verification; upload again")))
		}
	}
	if declared := prog.Info.Storage["sha256"]; declared != "" && declared != sum {
		return fail(s.rejectUpload(ctx, id, "checksum_mismatch", store.Problem(422, "checksum_mismatch", "SHA-256 does not match the declared value")))
	}
	s.fault("after_verify", id)

	var intent intentResult
	if err := s.core.Call(ctx, "internal/transfer/intent", map[string]any{
		"upload_id": id, "size": prog.Info.Size, "sha256": sum,
		"server_hashed": prog.Info.Storage["sha256"] == "",
	}, &intent); err != nil {
		if core.IsDenied(err) {
			return fail(s.rejectUpload(ctx, id, "refused", s.authProblem(err)))
		}
		return fail(s.authProblem(err))
	}
	s.fault("after_intent", id)

	staged := s.store.DataPath(id)
	if intent.Dedup {
		s.stats.Deduplicated.Add(1)
	} else if err := s.objects.Place(staged, intent.ObjectKey, intent.ObjectPath); err != nil {
		if !s.objectIntact(intent.ObjectKey, intent.ObjectPath, prog.Info.Size, sum) { // not a resumed, already placed object
			return fail(store.StorageProblem(err))
		}
	}
	s.fault("after_place", id)

	var commit commitResult
	if err := s.core.Call(ctx, "internal/transfer/commit", map[string]any{"upload_id": id, "blob_id": intent.BlobID}, &commit); err != nil {
		if core.IsDenied(err) {
			// Authorisation was lost (device or account revoked) between upload and commit: nothing
			// is committed; the bytes go to quarantine, never to an object that could be served.
			if !intent.Dedup {
				_ = s.objects.Quarantine(intent.ObjectKey, intent.ObjectPath, "refused")
			}
			return fail(s.rejectUpload(ctx, id, "refused", s.authProblem(err)))
		}
		return fail(s.authProblem(err))
	}
	s.fault("after_commit", id)

	fin := store.Finalized{Ref: commit.RefID, Blob: commit.BlobID, SHA256: sum, At: time.Now().UTC()}
	if err := s.store.MarkFinalized(id, fin); err != nil {
		s.log.Warn("mark_finalized_failed", "upload_id", id, "error", err.Error())
	}
	s.stats.UploadsFinalized.Add(1)
	s.authz.Forget(id)
	elapsed := time.Since(started)
	s.log.Info("upload_finalized", "upload_id", id, "ref_id", commit.RefID, "size", prog.Info.Size,
		"dedup", intent.Dedup, "reread", prog.Restarted, "finalize_ms", elapsed.Milliseconds())
	return fin, nil
}

// objectIntact reports whether a placed object already holds exactly the expected bytes.
func (s *Service) objectIntact(key, rel string, size int64, sum string) bool {
	p, err := s.objects.Resolve(key, rel)
	if err != nil {
		return false
	}
	got, n, err := objects.HashFile(p)
	return err == nil && n == size && got == sum
}

// rejectUpload reports a final failure to Cloudy Core (which releases the reservation) and removes
// the staging data. Data that failed verification is quarantined for inspection, never deleted.
func (s *Service) rejectUpload(ctx context.Context, id, reason string, e handler.Error) handler.Error {
	s.stats.UploadsFailed.Add(1)
	if err := s.core.Call(ctx, "internal/transfer/fail", map[string]any{"upload_id": id, "reason": reason}, nil); err != nil {
		s.log.Warn("core_fail_report_failed", "upload_id", id, "error", err.Error())
	}
	if reason == "integrity_error" {
		_ = s.objects.QuarantineFile(s.store.DataPath(id), "integrity", id)
	}
	if err := s.store.Remove(id); err != nil && !errors.Is(err, fs.ErrNotExist) {
		s.log.Warn("staging_remove_failed", "upload_id", id, "error", err.Error())
	}
	s.authz.Forget(id)
	s.log.Warn("upload_rejected", "upload_id", id, "reason", reason)
	return e
}
