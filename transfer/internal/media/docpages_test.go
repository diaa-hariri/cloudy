package media

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"cloudy/transfer/internal/objects"
)

// pdftoppm pads page numbers to the document's page count; pages come back in order, at most textPages.
func TestRenderedPagesInOrder(t *testing.T) {
	dir := t.TempDir()
	for _, name := range []string{"page-10.png", "page-02.png", "page-01.png", "page-x.png", "notes.txt"} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("x"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	got, err := renderedPages(dir)
	if err != nil {
		t.Fatal(err)
	}
	if want := []string{"page-01.png", "page-02.png", "page-10.png"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("pages: %v", got)
	}
}

// Folders of earlier jobs go once they are older than the cut-off; recent ones stay.
func TestSweepPagesKeepsRecentFolders(t *testing.T) {
	area := t.TempDir()
	old, recent := filepath.Join(area, "old"), filepath.Join(area, "recent")
	for _, d := range []string{old, recent} {
		if err := os.MkdirAll(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	past := time.Now().Add(-2 * time.Hour)
	if err := os.Chtimes(old, past, past); err != nil {
		t.Fatal(err)
	}
	sweepPages(area, time.Now().Add(-pagesKeep))
	if _, err := os.Stat(old); !os.IsNotExist(err) {
		t.Fatal("old folder kept")
	}
	if _, err := os.Stat(recent); err != nil {
		t.Fatal("recent folder removed")
	}
}

// The published folder is named by Core's job id, never by anything that could be a path.
func TestPagesDirNeedsAJobID(t *testing.T) {
	if !jobID.MatchString("0f8fad5b-d9cb-469f-a165-70867728950e") || jobID.MatchString("../x") {
		t.Fatal("job id check")
	}
	if PagesDir("0f8fad5b-d9cb-469f-a165-70867728950e") != ".scanpages/0f8fad5b-d9cb-469f-a165-70867728950e" {
		t.Fatal("pages dir")
	}
}

// A docpages job: the PDF's pages rendered by pdftoppm are published under .scanpages/<job>/ in page order,
// the count is reported to Core, and the working folder is gone.
func TestDocPagesPublishesThePagesAndReportsTheCount(t *testing.T) {
	root := t.TempDir()
	store := objects.New(root)
	src, err := store.Path(testKey)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Dir(src), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(src, []byte("%PDF-1.7 synthetic"), 0o600); err != nil {
		t.Fatal(err)
	}
	var called []string
	run := func(_ context.Context, name string, args ...string) ([]byte, error) {
		called = append(called, name)
		prefix := args[len(args)-1]
		for _, n := range []string{"02", "01"} { // a document of ten or more pages: numbers are padded
			if err := os.WriteFile(prefix+"-"+n+".png", []byte("page "+n), 0o600); err != nil {
				return nil, err
			}
		}
		return nil, nil
	}
	fc, client := newFakeCore(t)
	w := &Worker{Core: client, Objects: store, Root: root, Name: "test", Run: run, Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	job := Job{ID: "44444444-4444-4444-8444-444444444444", Task: "docpages", Contract: 13, Key: testKey, Kind: "document"}
	w.handle(context.Background(), job, "doc")
	if strings.Join(called, ",") != "pdftoppm" {
		t.Fatalf("tools: %v", called)
	}
	done := fc.calls["internal/media/done"]
	if len(done) != 1 || done[0]["rendered"] != float64(2) {
		t.Fatalf("done: %v", fc.calls)
	}
	dir := filepath.Join(root, "derived", PagesDir(job.ID))
	for i, want := range []string{"page 01", "page 02"} {
		b, err := os.ReadFile(filepath.Join(dir, fmt.Sprintf("page-%d.png", i+1)))
		if err != nil || string(b) != want {
			t.Fatalf("page %d: %q %v", i+1, b, err)
		}
	}
	if _, err := os.Stat(filepath.Join(root, "derived", ".work", job.ID+"-pages")); !os.IsNotExist(err) {
		t.Fatal("working folder kept")
	}
	// Not a PDF: refused for good, nothing published.
	if err := os.WriteFile(src, []byte("\xff\xd8\xff"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := w.DocPages(context.Background(), Job{ID: "55555555-5555-4555-8555-555555555555", Key: testKey}); !errors.Is(err, errUnsupported) {
		t.Fatalf("not a PDF: %v", err)
	}
}

// How a file was written: technical values and coarse marks, never the text of a tag.
func TestParseLookKeepsNoTagText(t *testing.T) {
	look, duration := ParseLook([]byte(`{"format":{"duration":"12.5","tags":{"major_brand":"mp42","minor_version":"1","compatible_brands":"isommp41mp42",` +
		`"creation_time":"2026-01-01T00:00:00Z","title":"Saved from Instagram by Somebody"}},"streams":[` +
		`{"codec_type":"audio","codec_name":"aac","profile":"LC","sample_rate":"44100","channels":2,"bit_rate":"128000"},` +
		`{"codec_type":"video","codec_name":"h264","profile":"High","width":720,"height":1280,"avg_frame_rate":"30/1","bit_rate":"5750000","tags":{"handler_name":"Core Media Video"}}]}`))
	want := Look{Brands: "mp42.1.isommp41mp42", Handler: "Core Media Video", Video: "h264 High", Audio: "aac LC 44100 2", Dated: true,
		Width: 720, Height: 1280, Rate: 30, VideoBit: 5750000, AudioBit: 128000, Marks: "instagram"}
	if look == nil || *look != want || duration != 12.5 {
		t.Fatalf("look: %+v, %v", look, duration)
	}
	if look, _ := ParseLook([]byte(`{"streams":[{"codec_type":"audio"}]}`)); look != nil {
		t.Fatal("no video track")
	}
	if got := LookTimes(10); len(got) != lookFrames || got[2] < 9 || got[2] >= 10 || len(LookTimes(1)) != 1 || len(LookTimes(0)) != 1 {
		t.Fatalf("times: %v", got)
	}
}
