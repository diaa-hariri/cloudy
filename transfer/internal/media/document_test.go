package media

import (
	"archive/zip"
	"os"
	"path/filepath"
	"testing"
)

func writeZip(t *testing.T, path string, entries map[string]string) {
	t.Helper()
	f, err := os.Create(path)
	if err != nil {
		t.Fatal(err)
	}
	z := zip.NewWriter(f)
	for name, body := range entries {
		w, _ := z.Create(name)
		_, _ = w.Write([]byte(body))
	}
	_ = z.Close()
	_ = f.Close()
}

func TestSniffDocument(t *testing.T) {
	dir := t.TempDir()
	docx := filepath.Join(dir, "a")
	writeZip(t, docx, map[string]string{"[Content_Types].xml": "<Types/>", "word/document.xml": "<w/>"})
	fakeDocx := filepath.Join(dir, "b")
	writeZip(t, fakeDocx, map[string]string{"evil.sh": "x"})
	odt := filepath.Join(dir, "c")
	writeZip(t, odt, map[string]string{"mimetype": "application/vnd.oasis.opendocument.text"})
	ole := filepath.Join(dir, "d")
	_ = os.WriteFile(ole, []byte("\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest"), 0o600)
	rtf := filepath.Join(dir, "e")
	_ = os.WriteFile(rtf, []byte("{\\rtf1 hello}"), 0o600)
	html := filepath.Join(dir, "f")
	_ = os.WriteFile(html, []byte("<html><img src=http://x></html>"), 0o600)
	cases := []struct {
		path, ct, want string
	}{
		{docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"},
		{fakeDocx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ""},
		{odt, "application/vnd.oasis.opendocument.text", "odt"},
		{docx, "application/vnd.oasis.opendocument.text", ""}, // OOXML declared as ODF
		{ole, "application/msword", "doc"},
		{rtf, "application/rtf", "rtf"},
		{html, "application/msword", ""},
		{docx, "text/html", ""}, // not an office type at all
	}
	for _, c := range cases {
		got, err := SniffDocument(c.path, c.ct)
		if got != c.want || (c.want == "") != (err != nil) {
			t.Errorf("%s as %s: got %q, %v; want %q", filepath.Base(c.path), c.ct, got, err, c.want)
		}
	}
}
