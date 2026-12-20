package media

import (
	"context"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"cloudy/transfer/internal/objects"
)

// The pages of a PDF as pictures for the OCR worker (task "docpages", contract 13, D-194): Smart Scan reads a
// PDF without a text layer (a scan saved as pictures) the way it reads photos. poppler's pdftoppm renders at
// most textPages pages, in grey, the long side at pagePixels (as a preview), in the office worker's sandbox,
// so the OCR worker never opens an untrusted PDF. The pictures are temporary: they go to derived/.scanpages/<job>/,
// which the OCR worker can read, and every run removes folders older than pagesKeep. No text is logged.

const (
	pagePixels = 1920 // the preview bound the OCR worker's memory was measured with
	pagesKeep  = time.Hour
)

// jobID is Core's job id for a docpages job (a UUID): it names the published folder, so never a path.
var jobID = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)

// PagesDir is where the pictures of one docpages job are published, relative to the derived area.
func PagesDir(job string) string { return filepath.Join(".scanpages", job) }

// DocPages renders the first pages of a stored PDF and returns how many were published.
func (w *Worker) DocPages(ctx context.Context, job Job) (int, error) {
	if !jobID.MatchString(job.ID) {
		return 0, errUnsupported
	}
	src, err := w.Objects.Resolve(job.Key, job.Path)
	if err != nil {
		return 0, err
	}
	f, err := os.Open(src)
	if err != nil {
		return 0, fmt.Errorf("object missing: %w", err)
	}
	head := make([]byte, 5)
	n, _ := io.ReadFull(f, head)
	info, statErr := f.Stat()
	f.Close()
	if string(head[:n]) != "%PDF-" || statErr != nil || info.Size() > maxDocumentBytes {
		return 0, errUnsupported
	}
	area := filepath.Join(w.Root, "derived", ".scanpages")
	sweepPages(area, time.Now().Add(-pagesKeep))
	// Space: the lane checked 256 MB before claiming; eight grey pages take a few MB.
	ctx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()
	work := filepath.Join(w.Root, "derived", ".work", job.ID+"-pages")
	_ = os.RemoveAll(work)
	if err := os.MkdirAll(work, 0o700); err != nil {
		return 0, err
	}
	defer os.RemoveAll(work)
	if _, err := w.Run(ctx, "pdftoppm", "-q", "-png", "-gray", "-scale-to", strconv.Itoa(pagePixels),
		"-f", "1", "-l", strconv.Itoa(textPages), src, filepath.Join(work, "page")); err != nil {
		return 0, errUnsupported // damaged or encrypted: the person fills in the fields
	}
	rendered, err := renderedPages(work)
	if err != nil || len(rendered) == 0 {
		return 0, err
	}
	// Published under their page number (pdftoppm pads it to the document's page count).
	final := filepath.Join(w.Root, "derived", PagesDir(job.ID))
	_ = os.RemoveAll(final)
	if err := os.MkdirAll(final, 0o750); err != nil {
		return 0, err
	}
	for i, name := range rendered {
		if err := os.Rename(filepath.Join(work, name), filepath.Join(final, fmt.Sprintf("page-%d.png", i+1))); err != nil {
			_ = os.RemoveAll(final)
			return 0, err
		}
	}
	_ = objects.SyncDir(final)
	return len(rendered), nil
}

// renderedPages lists pdftoppm's output in page order ("page-1.png", or "page-01.png" for longer documents).
func renderedPages(dir string) ([]string, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, err
	}
	type page struct {
		n    int
		name string
	}
	var pages []page
	for _, e := range entries {
		name := e.Name()
		if !e.Type().IsRegular() || !strings.HasPrefix(name, "page-") || !strings.HasSuffix(name, ".png") {
			continue
		}
		n, err := strconv.Atoi(strings.TrimSuffix(strings.TrimPrefix(name, "page-"), ".png"))
		if err != nil || n < 1 {
			continue
		}
		pages = append(pages, page{n, name})
	}
	sort.Slice(pages, func(i, j int) bool { return pages[i].n < pages[j].n })
	out := make([]string, 0, len(pages))
	for _, p := range pages {
		if len(out) == textPages {
			break
		}
		out = append(out, p.name)
	}
	return out, nil
}

// sweepPages removes the page folders of earlier jobs once they are older than `before` (their analysis has
// ended or given up by then).
func sweepPages(area string, before time.Time) {
	entries, err := os.ReadDir(area)
	if err != nil {
		return
	}
	for _, e := range entries {
		if !e.IsDir() || e.Type()&os.ModeSymlink != 0 {
			continue
		}
		if info, err := e.Info(); err == nil && info.ModTime().Before(before) {
			_ = os.RemoveAll(filepath.Join(area, e.Name()))
		}
	}
}
