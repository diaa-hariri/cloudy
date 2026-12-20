package media

import (
	"archive/zip"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"

	"cloudy/transfer/internal/objects"
)

// Office documents (Word, Excel, PowerPoint, OpenDocument, RTF) get a PDF rendition (doc.pdf) made by
// headless LibreOffice in the office container: no network beyond Core, a throw-away profile per job,
// macros never run (LibreOffice's default for conversions), killed with its children after the timeout.

const maxDocumentBytes = 100 << 20

// officeTypes maps accepted content types to the extension LibreOffice needs to pick its import filter.
var officeTypes = map[string]string{
	"application/vnd.openxmlformats-officedocument.wordprocessingml.document":   "docx",
	"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":         "xlsx",
	"application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
	"application/vnd.oasis.opendocument.text":                                   "odt",
	"application/vnd.oasis.opendocument.spreadsheet":                            "ods",
	"application/vnd.oasis.opendocument.presentation":                           "odp",
	"application/msword":            "doc",
	"application/vnd.ms-excel":      "xls",
	"application/vnd.ms-powerpoint": "ppt",
	"application/rtf":               "rtf",
	"text/rtf":                      "rtf",
}

// SniffDocument checks that the bytes really are the declared office format and returns the extension.
func SniffDocument(path, contentType string) (string, error) {
	ext, ok := officeTypes[strings.ToLower(contentType)]
	if !ok {
		return "", errUnsupported
	}
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	head := make([]byte, 8)
	n, _ := io.ReadFull(f, head)
	f.Close()
	head = head[:n]
	switch ext {
	case "doc", "xls", "ppt": // OLE2 compound file
		if string(head) == "\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" {
			return ext, nil
		}
	case "rtf":
		if strings.HasPrefix(string(head), "{\\rtf") {
			return ext, nil
		}
	default: // ZIP packages: OOXML has [Content_Types].xml, OpenDocument a stored "mimetype" entry
		if !strings.HasPrefix(string(head), "PK\x03\x04") {
			return "", errUnsupported
		}
		z, err := zip.OpenReader(path)
		if err != nil {
			return "", errUnsupported
		}
		defer z.Close()
		for _, e := range z.File {
			if strings.HasPrefix(ext, "o") && e.Name == "mimetype" {
				r, err := e.Open()
				if err != nil {
					return "", errUnsupported
				}
				b, _ := io.ReadAll(io.LimitReader(r, 100))
				r.Close()
				if strings.HasPrefix(string(b), "application/vnd.oasis.opendocument.") {
					return ext, nil
				}
			}
			if !strings.HasPrefix(ext, "o") && e.Name == "[Content_Types].xml" {
				return ext, nil
			}
		}
	}
	return "", errUnsupported
}

// Document converts one office file to PDF and publishes it as the doc variant.
func (w *Worker) Document(ctx context.Context, job Job) error {
	src, err := w.Objects.Resolve(job.Key, job.Path)
	if err != nil {
		return err
	}
	final, err := w.Objects.DerivedDir(job.Key)
	if err != nil {
		return err
	}
	if job.Size > maxDocumentBytes {
		return errUnsupported
	}
	ext, err := SniffDocument(src, job.ContentType)
	if err != nil {
		return err
	}
	if err := w.Guard.RequireWritableArea("derived", 256<<20); err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()
	work := filepath.Join(w.Root, "derived", ".work", job.ID+"-doc")
	_ = os.RemoveAll(work)
	if err := os.MkdirAll(work, 0o700); err != nil {
		return err
	}
	defer os.RemoveAll(work)
	in := filepath.Join(work, "document."+ext)
	if err := os.Symlink(src, in); err != nil {
		return err
	}
	if _, err := w.Run(ctx, "soffice", "--headless", "--norestore", "--nologo", "--nodefault", "--nolockcheck",
		"-env:UserInstallation=file://"+filepath.Join(work, "profile"),
		"--convert-to", "pdf", "--outdir", work, in); err != nil {
		return err
	}
	out := filepath.Join(work, "document.pdf")
	fi, err := os.Stat(out)
	if err != nil || fi.Size() < 5 {
		return errors.New("no output")
	}
	if b, _ := readHead(out, 5); string(b) != "%PDF-" {
		return errors.New("output is not a PDF")
	}
	if err := os.MkdirAll(final, 0o700); err != nil {
		return err
	}
	if _, err := os.Stat(src); err != nil { // garbage-collected meanwhile: publish nothing
		return fmt.Errorf("object missing: %w", err)
	}
	if err := os.Rename(out, filepath.Join(final, "doc.pdf")); err != nil {
		return err
	}
	_ = objects.SyncDir(final)
	return nil
}

func readHead(path string, n int) ([]byte, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	b := make([]byte, n)
	m, err := io.ReadFull(f, b)
	return b[:m], err
}
