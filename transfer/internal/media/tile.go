package media

import (
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"go.n16f.net/thumbhash"
	"golang.org/x/image/webp"

	"cloudy/transfer/internal/objects"
)

// TileHeight is the height of a gallery tile; panoramas are limited to TileMaxWidth. A justified gallery
// row is at most a few hundred CSS pixels high, so 480 px stays sharp on a 2x screen at common sizes;
// larger rows use the preview (the browser picks with srcset).
const (
	TileHeight   = 480
	TileMaxWidth = 1440
)

// Tile writes tile.webp, the gallery thumbnail in the picture's own proportions (thumb.webp is a square
// crop), from the upright preview this worker already made, and returns the tile's ThumbHash (contract 5):
// the ~25-byte placeholder galleries paint before the tile arrives (as Immich does). A tile newer than its
// preview is reused, so filling in placeholders for an existing library reads only the small tile. The
// original is never read.
func (w *Worker) Tile(ctx context.Context, job Job) (string, error) {
	final, err := w.Objects.DerivedDir(job.Key)
	if err != nil {
		return "", err
	}
	preview := filepath.Join(final, "preview.webp")
	tile := filepath.Join(final, "tile.webp")
	pi, err := os.Stat(preview)
	if err != nil {
		return "", fmt.Errorf("no preview yet: %w", err)
	}
	if ti, err := os.Stat(tile); err != nil || ti.ModTime().Before(pi.ModTime()) || !w.ownWebP(ctx, tile) {
		if err := w.makeTile(ctx, job, final, preview); err != nil {
			return "", err
		}
	}
	if job.Contract < 5 {
		return "", nil
	}
	hash, err := placeholder(tile)
	if err != nil { // the tile is good: galleries fall back to a plain placeholder
		w.Log.Warn("placeholder_failed", "job", job.ID, "error", err.Error())
		return "", nil
	}
	return hash, nil
}

// ownWebP reports whether a derivative is a WebP image as this worker writes them.
func (w *Worker) ownWebP(ctx context.Context, path string) bool {
	out, err := w.Run(ctx, "vipsheader", "-f", "vips-loader", path)
	return err == nil && strings.TrimSpace(string(out)) == "webpload"
}

func (w *Worker) makeTile(ctx context.Context, job Job, final, preview string) error {
	if !w.ownWebP(ctx, preview) {
		return errUnsupported // only the worker's own WebP previews are read
	}
	ctx, cancel := context.WithTimeout(ctx, time.Minute)
	defer cancel()
	work := filepath.Join(w.Root, "derived", ".work", job.ID+"-tile")
	_ = os.RemoveAll(work)
	if err := os.MkdirAll(work, 0o700); err != nil {
		return err
	}
	defer os.RemoveAll(work)
	out := filepath.Join(work, "tile.webp")
	size := fmt.Sprintf("%dx%d", TileMaxWidth, TileHeight)
	if _, err := w.Run(ctx, "vipsthumbnail", w.imageArgs(ctx, preview, out, 74, "--size", size)...); err != nil {
		return err
	}
	if fi, err := os.Stat(out); err != nil || fi.Size() == 0 {
		return errors.New("no output")
	}
	if _, err := os.Stat(final); err != nil { // the Blob was collected meanwhile: publish nothing
		return fmt.Errorf("object missing: %w", err)
	}
	if err := os.Rename(out, filepath.Join(final, "tile.webp")); err != nil {
		return err
	}
	_ = objects.SyncDir(final)
	return nil
}

// MaxPlaceholder bounds a placeholder's encoded length (ThumbHash is at most 25 bytes: 36 in base64).
const MaxPlaceholder = 48

// placeholder decodes the tile (the worker's own WebP, at most TileMaxWidth x TileHeight; Go's decoder is
// memory-safe) and returns its ThumbHash in standard base64, the encoding Immich and the thumbhash
// JavaScript and Swift libraries read.
func placeholder(tile string) (string, error) {
	f, err := os.Open(tile)
	if err != nil {
		return "", err
	}
	defer f.Close()
	cfg, err := webp.DecodeConfig(f)
	if err != nil || cfg.Width <= 0 || cfg.Height <= 0 || cfg.Width > TileMaxWidth*2 || cfg.Height > TileHeight*2 {
		return "", errUnsupported
	}
	if _, err := f.Seek(0, 0); err != nil {
		return "", err
	}
	img, err := webp.Decode(f)
	if err != nil {
		return "", errUnsupported
	}
	hash := base64.StdEncoding.EncodeToString(thumbhash.EncodeImage(img))
	if len(hash) > MaxPlaceholder {
		return "", errors.New("placeholder too long")
	}
	return hash, nil
}

// Recolour makes the preview, square thumbnail and tile of a photo again from its original, as derive does
// from contract 10 (colour profile kept), and returns the new tile's ThumbHash. Used once for photos
// processed before contract 10 (D-181); the photo's metadata, faces and other analyses are not touched, and
// each file is replaced atomically, so the gallery shows the earlier images until the new ones are in place.
func (w *Worker) Recolour(ctx context.Context, job Job) (string, error) {
	if job.Kind != "image" {
		return "", errUnsupported
	}
	if _, err := w.Process(ctx, job); err != nil {
		return "", err
	}
	final, err := w.Objects.DerivedDir(job.Key)
	if err != nil {
		return "", err
	}
	if err := w.makeTile(ctx, job, final, filepath.Join(final, "preview.webp")); err != nil {
		return "", err
	}
	hash, err := placeholder(filepath.Join(final, "tile.webp"))
	if err != nil {
		w.Log.Warn("placeholder_failed", "job", job.ID, "error", err.Error())
		return "", nil
	}
	return hash, nil
}
