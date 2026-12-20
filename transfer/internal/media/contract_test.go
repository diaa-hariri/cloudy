package media

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"go.n16f.net/thumbhash"

	"cloudy/transfer/internal/core"
	"cloudy/transfer/internal/objects"
)

const testKey = "01a24459-4b15-7073-827b-ade322246415"

// fakeCore records the routes the worker calls and their bodies.
type fakeCore struct {
	mu    sync.Mutex
	calls map[string][]map[string]any
}

func newFakeCore(t *testing.T) (*fakeCore, *core.Client) {
	f := &fakeCore{calls: map[string][]map[string]any{}}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		data, _ := io.ReadAll(r.Body)
		_ = json.Unmarshal(data, &body)
		f.mu.Lock()
		route := r.Header.Get("X-Cloudy-Api-Route")
		f.calls[route] = append(f.calls[route], body)
		f.mu.Unlock()
		_, _ = w.Write([]byte("{}"))
	}))
	t.Cleanup(srv.Close)
	return f, core.New(srv.URL, "cloudy.test", []byte(strings.Repeat("k", 32)))
}

// derivedFixture writes an original and every kind of derivative another task may have made.
func derivedFixture(t *testing.T, store *objects.Store) (string, map[string]string) {
	src, err := store.Path(testKey)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Dir(src), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(src, []byte("\xff\xd8\xff\xe0JFIF synthetic"), 0o600); err != nil {
		t.Fatal(err)
	}
	dir, _ := store.DerivedDir(testKey)
	files := map[string]string{
		"thumb.webp": "old thumb", "preview.webp": "old preview", "play.mp4": "playback copy",
		"motion.mp4": "hover preview", "faces/0123456789abcdef.webp": "face",
	}
	for name, content := range files {
		p := filepath.Join(dir, name)
		if err := os.MkdirAll(filepath.Dir(p), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return dir, files
}

func TestSupports(t *testing.T) {
	for _, c := range []struct {
		job  Job
		want bool
	}{
		{Job{Task: "derive", Contract: 1}, true},
		{Job{Task: "motion", Contract: 2}, true},
		{Job{Task: "meta", Contract: 3}, true},
		{Job{Task: "tile", Contract: 4}, true},
		{Job{Task: "tile", Contract: 5}, true},
		{Job{Task: "recolour", Contract: 11}, true},
		{Job{Task: "motion", Contract: Contract + 1}, false}, // a newer contract than this worker knows
		{Job{Task: "reindex", Contract: 1}, false},           // a task this worker does not implement
		{Job{Task: "derive", Contract: 0}, false},            // no contract: never guess "derive"
		{Job{Task: "", Contract: 1}, false},
	} {
		if got := Supports(c.job); got != c.want {
			t.Errorf("%+v: got %v, want %v", c.job, got, c.want)
		}
	}
}

// An unknown job goes back to Core untouched: no tool runs and no derivative changes (D-080).
func TestUnsupportedJobIsReleasedUntouched(t *testing.T) {
	root := t.TempDir()
	store := objects.New(root)
	dir, files := derivedFixture(t, store)
	fc, client := newFakeCore(t)
	ran := false
	w := &Worker{Core: client, Objects: store, Root: root, Name: "test", Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		Run: func(context.Context, string, ...string) ([]byte, error) { ran = true; return nil, nil }}
	for _, job := range []Job{
		{ID: "11111111-1111-4111-8111-111111111111", Task: "reindex", Contract: 3, Key: testKey, Kind: "image"},
		{ID: "22222222-2222-4222-8222-222222222222", Task: "derive", Contract: Contract + 1, Key: testKey, Kind: "image"},
	} {
		w.handle(context.Background(), job, "derive")
	}
	if ran {
		t.Fatal("a tool ran for an unsupported job")
	}
	if n := len(fc.calls["internal/media/release"]); n != 2 {
		t.Fatalf("expected 2 releases, got %d (%v)", n, fc.calls)
	}
	if len(fc.calls["internal/media/done"])+len(fc.calls["internal/media/failed"]) != 0 {
		t.Fatal("an unsupported job must not be reported done or failed")
	}
	for name, content := range files {
		if b, err := os.ReadFile(filepath.Join(dir, name)); err != nil || string(b) != content {
			t.Fatalf("%s changed: %q %v", name, b, err)
		}
	}
}

// A re-run of "derive" replaces thumb and preview only; other tasks' results stay.
func TestDeriveKeepsOtherDerivatives(t *testing.T) {
	root := t.TempDir()
	store := objects.New(root)
	dir, files := derivedFixture(t, store)
	run := func(_ context.Context, name string, args ...string) ([]byte, error) {
		switch name {
		case "vipsheader":
			return []byte("jpegload\n"), nil
		case "vipsthumbnail":
			for i, a := range args {
				if a == "-o" {
					out := strings.SplitN(args[i+1], "[", 2)[0]
					return nil, os.WriteFile(out, []byte("new "+filepath.Base(out)), 0o600)
				}
			}
		}
		return nil, os.ErrNotExist // exiftool, dhash: optional
	}
	w := &Worker{Objects: store, Root: root, Run: run, Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	res, err := w.Process(context.Background(), Job{ID: "33333333-3333-4333-8333-333333333333", Task: "derive", Contract: 1, Key: testKey, Kind: "image"})
	if err != nil {
		t.Fatal(err)
	}
	if strings.Join(res.Variants, ",") != "thumb,preview" {
		t.Fatalf("variants %v", res.Variants)
	}
	for name, content := range files {
		b, err := os.ReadFile(filepath.Join(dir, name))
		want := content
		if name == "thumb.webp" || name == "preview.webp" {
			want = "new " + name
		}
		if err != nil || string(b) != want {
			t.Fatalf("%s: got %q %v, want %q", name, b, err, want)
		}
	}
}

// "meta" reads the original and reports the tags it knows; it writes no file.
func TestMetaReportsTagsAndWritesNothing(t *testing.T) {
	root := t.TempDir()
	store := objects.New(root)
	dir, files := derivedFixture(t, store)
	fc, client := newFakeCore(t)
	run := func(_ context.Context, name string, args ...string) ([]byte, error) {
		if name == "exiftool" {
			return []byte(`[{"SourceFile":"x","Make":"Synthetic","Model":"Cam 1","FNumber":1.8,"ISO":100,` +
				`"JPEGQualityEstimate":92,"Software":"Editor 2","Unknown":"dropped","FileType":"JPEG"}]`), nil
		}
		return nil, os.ErrNotExist
	}
	w := &Worker{Core: client, Objects: store, Root: root, Name: "test", Run: run, Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	w.handle(context.Background(), Job{ID: "44444444-4444-4444-8444-444444444444", Task: "meta", Contract: 3, Key: testKey, Kind: "image"}, "derive")
	done := fc.calls["internal/media/done"]
	if len(done) != 1 || done[0]["task"] != "meta" {
		t.Fatalf("expected one meta report, got %v", fc.calls)
	}
	meta, _ := done[0]["meta"].(map[string]any)
	if meta["make"] != "Synthetic" || meta["f_number"] != 1.8 || meta["jpeg_quality"] != 92.0 || meta["software"] != "Editor 2" {
		t.Fatalf("meta %v", meta)
	}
	if _, ok := meta["Unknown"]; ok {
		t.Fatal("unknown tags must not be reported")
	}
	for name, content := range files {
		if b, err := os.ReadFile(filepath.Join(dir, name)); err != nil || string(b) != content {
			t.Fatalf("%s changed", name)
		}
	}
}

func TestParseProbe(t *testing.T) {
	out := map[string]any{}
	ParseProbe([]byte(`{"format":{"format_name":"mov,mp4","bit_rate":"13181786"},"streams":[`+
		`{"codec_type":"video","codec_name":"hevc","profile":"Main","width":1920,"height":1080,"avg_frame_rate":"6200/301","pix_fmt":"yuv420p10le"},`+
		`{"codec_type":"audio","codec_name":"aac","channels":2}]}`), out)
	if out["video_codec"] != "hevc" || out["audio_codec"] != "aac" || out["frame_rate"] != 20.6 || out["bit_rate"] != 13181786.0 {
		t.Fatalf("%v", out)
	}
}

// Source marks come from container tags; their values (comments, coordinates, models) are never reported.
func TestProbeVideoMarks(t *testing.T) {
	out := map[string]any{}
	ParseProbe([]byte(`{"format":{"format_name":"mov,mp4","tags":{"major_brand":"qt  ",`+
		`"com.apple.quicktime.make":"Apple","com.apple.quicktime.model":"iPhone 15","com.apple.quicktime.location.ISO6709":"+46.2+006.1/"}},"streams":[]}`), out)
	if out["video_marks"] != "apple_cam,gps" || out["signals"] != SignalsVersion || out["encoder"] != nil {
		t.Fatalf("camera: %v", out)
	}
	out = map[string]any{}
	ParseProbe([]byte(`{"format":{"format_name":"mov,mp4","tags":{"major_brand":"isom","compatible_brands":"isomiso2avc1mp41",`+
		`"encoder":"Lavf58.76.100","comment":"vid:v0d044g40000abcdef"}},"streams":[]}`), out)
	if out["video_marks"] != "tiktok_id,lavf" || out["encoder"] != "Lavf58.76.100" {
		t.Fatalf("download: %v", out)
	}
	for _, v := range out {
		if s, ok := v.(string); ok && strings.Contains(s, "abcdef") {
			t.Fatalf("a tag value leaked: %v", out)
		}
	}
	out = map[string]any{}
	ParseProbe([]byte(`{"format":{"format_name":"mov,mp4","tags":{"major_brand":"iso5","compatible_brands":"iso5dash"}},"streams":[]}`), out)
	if out["video_marks"] != "streaming" {
		t.Fatalf("streaming: %v", out)
	}
}

// "tile" adds tile.webp, made from the preview; every other derivative stays.
func TestTileAddsOnlyTheTile(t *testing.T) {
	root := t.TempDir()
	store := objects.New(root)
	dir, files := derivedFixture(t, store)
	var inputs []string
	run := func(_ context.Context, name string, args ...string) ([]byte, error) {
		switch name {
		case "vipsheader":
			return []byte("webpload\n"), nil
		case "vipsthumbnail":
			inputs = append(inputs, args[0])
			for i, a := range args {
				if a == "-o" {
					out := strings.SplitN(args[i+1], "[", 2)[0]
					return nil, os.WriteFile(out, []byte("tile"), 0o600)
				}
			}
		}
		return nil, os.ErrNotExist
	}
	w := &Worker{Objects: store, Root: root, Run: run, Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	if hash, err := w.Tile(context.Background(), Job{ID: "55555555-5555-4555-8555-555555555555", Task: "tile", Contract: 4, Key: testKey, Kind: "image"}); err != nil || hash != "" {
		t.Fatal(hash, err) // contract 4: a tile, no placeholder
	}
	if len(inputs) != 1 || filepath.Base(inputs[0]) != "preview.webp" {
		t.Fatalf("the tile must come from the preview, got %v", inputs)
	}
	if b, err := os.ReadFile(filepath.Join(dir, "tile.webp")); err != nil || string(b) != "tile" {
		t.Fatalf("tile: %q %v", b, err)
	}
	for name, content := range files {
		if b, err := os.ReadFile(filepath.Join(dir, name)); err != nil || string(b) != content {
			t.Fatalf("%s changed", name)
		}
	}
}

// A 24x16 orange WebP made by libvips (the media image's own tools), standing for a real tile.
const tinyWebP = "UklGRhgBAABXRUJQVlA4WAoAAAAIAAAAFwAADwAAVlA4IDgAAAAQAwCdASoYABAAPpE6mEeloyKhMAgAsBIJQBdl0AAYJgAA/ccf/FodaHWho6//BBXMy9misAAAAEVYSUa6AAAARXhpZgAASUkqAAgAAAAGABIBAwABAAAAAQAAABoBBQABAAAAVgAAABsBBQABAAAAXgAAACgBAwABAAAAAgAAABMCAwABAAAAAQAAAGmHBAABAAAAZgAAAAAAAAA4YwAA6AMAADhjAADoAwAABgAAkAcABAAAADAyMTABkQcABAAAAAECAwAAoAcABAAAADAxMDABoAMAAQAAAP//AAACoAQAAQAAABgAAAADoAQAAQAAABAAAAAAAAAA"

// Contract 5: a tile newer than its preview is reused (no tool rewrites it) and its ThumbHash comes back;
// a tile older than a new preview is made again first.
func TestTilePlaceholder(t *testing.T) {
	root := t.TempDir()
	store := objects.New(root)
	dir, _ := derivedFixture(t, store)
	webp, _ := base64.StdEncoding.DecodeString(tinyWebP)
	tile := filepath.Join(dir, "tile.webp")
	if err := os.WriteFile(tile, webp, 0o600); err != nil {
		t.Fatal(err)
	}
	var made int
	run := func(_ context.Context, name string, args ...string) ([]byte, error) {
		switch name {
		case "vipsheader":
			return []byte("webpload\n"), nil
		case "vipsthumbnail":
			made++
			for i, a := range args {
				if a == "-o" {
					return nil, os.WriteFile(strings.SplitN(args[i+1], "[", 2)[0], webp, 0o600)
				}
			}
		}
		return nil, os.ErrNotExist
	}
	w := &Worker{Objects: store, Root: root, Run: run, Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	job := Job{ID: "66666666-6666-4666-8666-666666666666", Task: "tile", Contract: 5, Key: testKey, Kind: "image"}
	hash, err := w.Tile(context.Background(), job)
	if err != nil || made != 0 {
		t.Fatalf("reuse: made %d, %v", made, err)
	}
	raw, err := base64.StdEncoding.DecodeString(hash)
	if err != nil || len(hash) > MaxPlaceholder {
		t.Fatalf("hash %q: %v", hash, err)
	}
	img, err := thumbhash.DecodeImage(raw)
	if err != nil {
		t.Fatal(err)
	}
	if r, g, b, _ := img.At(img.Bounds().Dx()/2, img.Bounds().Dy()/2).RGBA(); r>>8 < 150 || b>>8 > 110 || g>>8 > r>>8 {
		t.Fatalf("placeholder colour %d %d %d, want orange", r>>8, g>>8, b>>8)
	}
	// A newer preview: the tile is made again before hashing.
	old := time.Now().Add(-time.Hour)
	if err := os.Chtimes(tile, old, old); err != nil {
		t.Fatal(err)
	}
	if _, err := w.Tile(context.Background(), job); err != nil || made != 1 {
		t.Fatalf("stale tile: made %d, %v", made, err)
	}
}
