package media

import (
	"context"
	"errors"
	"fmt"
	"image"
	"image/color"
	"math"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestParseTags(t *testing.T) {
	res := &Result{}
	ParseTags(map[string]any{
		"ImageWidth": 4032.0, "ImageHeight": 3024.0, "Orientation": 6.0, "DateTimeOriginal": "2024:06:01 12:34:56",
		"OffsetTimeOriginal": "+02:00", "Make": "Synthetic", "Model": "Cam 1", "GPSLatitude": 46.2044, "GPSLongitude": 6.1432,
	}, "image", res)
	if res.Width != 3024 || res.Height != 4032 {
		t.Fatalf("orientation 6 should swap: %dx%d", res.Width, res.Height)
	}
	if res.TakenAt == nil || *res.TakenAt != "2024-06-01T12:34:56+02:00" || *res.TakenOffset != "+02:00" {
		t.Fatalf("taken at: %v", res.TakenAt)
	}
	if res.Latitude == nil || *res.Latitude != 46.2044 || *res.CameraModel != "Cam 1" {
		t.Fatal("camera or location missing")
	}

	video := &Result{}
	ParseTags(map[string]any{"ImageWidth": 1920.0, "ImageHeight": 1080.0, "Rotation": 90.0, "Duration": 2.5,
		"CreateDate": "2023:12:31 23:00:00", "GPSLatitude": 0.0, "GPSLongitude": 0.0}, "video", video)
	if video.Width != 1080 || video.Height != 1920 || video.Duration != 2.5 {
		t.Fatalf("video: %+v", video)
	}
	if video.TakenAt == nil || *video.TakenAt != "2023-12-31T23:00:00Z" || video.Latitude != nil {
		t.Fatalf("QuickTime dates are UTC; 0,0 is no location: %v %v", video.TakenAt, video.Latitude)
	}

	// ASF (WMV): exiftool's Duration is the play duration, preroll included (exiftool 13.30 on a 2 s clip).
	wmv := &Result{}
	ParseTags(map[string]any{"Duration": 5.146, "SendDuration": 2.046, "Preroll": 3100.0}, "video", wmv)
	if math.Abs(wmv.Duration-2.046) > 1e-9 {
		t.Fatalf("ASF duration without preroll: %v", wmv.Duration)
	}

	empty := &Result{}
	ParseTags(map[string]any{"DateTimeOriginal": "0000:00:00 00:00:00", "GPSLatitude": 123.0, "GPSLongitude": 5.0,
		"OffsetTimeOriginal": "bogus"}, "image", empty)
	if empty.TakenAt != nil || empty.Latitude != nil {
		t.Fatalf("invalid values must be dropped: %+v", empty)
	}
}

func TestDHash(t *testing.T) {
	img := image.NewGray(image.Rect(0, 0, 9, 8))
	for y := 0; y < 8; y++ {
		for x := 0; x < 9; x++ {
			img.SetGray(x, y, color.Gray{Y: uint8(x * 20)}) // brighter to the right: every bit set
		}
	}
	h, err := DHash(img)
	if err != nil || h != "ffffffffffffffff" {
		t.Fatalf("dhash %q %v", h, err)
	}
	if _, err := DHash(image.NewGray(image.Rect(0, 0, 8, 8))); err == nil {
		t.Fatal("wrong size accepted")
	}
}

func TestSniff(t *testing.T) {
	dir := t.TempDir()
	ftyp := func(major string, compat ...string) string {
		body := major + "\x00\x00\x00\x00"
		for _, c := range compat {
			body += c
		}
		n := 8 + len(body)
		return string([]byte{0, 0, 0, byte(n)}) + "ftyp" + body
	}
	ts := make([]byte, 400)
	ts[0], ts[188], ts[376] = 0x47, 0x47, 0x47
	cases := map[string]string{
		"\xff\xd8\xff\xe0JFIF":                      "image",
		"\x89PNG\r\n\x1a\n....":                     "image",
		"GIF89a..":                                  "image",
		"RIFF\x10\x00\x00\x00WEBPVP8 ":              "image",
		"II*\x00....":                               "image",
		ftyp("heic", "mif1", "heic"):                "image",
		ftyp("mif1", "avif"):                        "image",
		ftyp("isom", "isom", "mp42"):                "video",
		ftyp("qt  ", "qt  "):                        "video",
		"\x00\x00\x00\x08wide....":                  "video",
		"\x1a\x45\xdf\xa3....":                      "video",
		"RIFF\x10\x00\x00\x00AVI LIST":              "video",
		string(ts):                                  "video",
		"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\n":        "",
		"ffconcat version 1.0\nfile /x\n":           "",
		"<svg xmlns='http://www.w3.org/2000/svg'/>": "",
		"%PDF-1.7":                                  "",
		"BM\x00\x00\x00\x00\x00\x00\x00\x00\x36\x00\x00\x00\x28\x00\x00\x00": "image", // BITMAPINFOHEADER
		"BMP is not a bitmap header":                                         "",
		"":                                                                   "",

		// Older video containers: ASF (.wmv, .asf) and MPEG program streams (.vob, .mpg); a bare MPEG video
		// stream is not accepted.
		"\x30\x26\xb2\x75\x8e\x66\xcf\x11\xa6\xd9\x00\xaa\x00\x62\xce\x6c....": "video",
		"\x00\x00\x01\xba\x44\x00\x04\x00\x04\x01":                             "video",
		"\x00\x00\x01\xb3\x16\x01\x20\x13":                                     "",
	}
	i := 0
	for content, want := range cases {
		i++
		p := filepath.Join(dir, fmt.Sprint(i))
		if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		got, err := Sniff(p)
		if got != want || (want == "") != (err != nil) {
			t.Errorf("%q: got %q, %v; want %q", content[:min(len(content), 16)], got, err, want)
		}
	}
}

func TestPlayable(t *testing.T) {
	probe := func(format string, streams ...string) []byte {
		return []byte(`{"format":{"format_name":"` + format + `"},"streams":[` + strings.Join(streams, ",") + `]}`)
	}
	v := func(codec, pix string) string {
		return `{"codec_type":"video","codec_name":"` + codec + `","pix_fmt":"` + pix + `"}`
	}
	a := func(codec string) string { return `{"codec_type":"audio","codec_name":"` + codec + `"}` }
	const mov = "mov,mp4,m4a,3gp,3g2,mj2"
	cases := []struct {
		name string
		in   []byte
		want bool
	}{
		{"h264 aac mp4", probe(mov, v("h264", "yuv420p"), a("aac")), true},
		{"h264 silent", probe(mov, v("h264", "yuvj420p")), true},
		{"vp9 opus webm", probe("matroska,webm", v("vp9", "yuv420p"), a("opus")), true},
		{"hevc iphone", probe(mov, v("hevc", "yuv420p10le"), a("aac")), false},
		{"10-bit h264", probe(mov, v("h264", "yuv420p10le")), false},
		{"h264 in mkv", probe("matroska,webm", v("h264", "yuv420p"), a("aac")), false},
		{"pcm audio", probe(mov, v("h264", "yuv420p"), a("pcm_s16le")), false},
		{"avi", probe("avi", v("mpeg4", "yuv420p")), false},
		{"wmv", probe("asf", v("wmv2", "yuv420p"), a("wmav2")), false},
		{"vob", probe("mpeg", v("mpeg2video", "yuv420p"), a("mp2")), false},
		{"audio only", probe(mov, a("aac")), false},
		{"cover art", probe(mov, v("h264", "yuv420p"), v("mjpeg", "yuvj444p"), a("aac")), true},
		{"garbage", []byte("nope"), false},
	}
	for _, c := range cases {
		if got := Playable(c.in); got != c.want {
			t.Errorf("%s: %v", c.name, got)
		}
	}
}

// A JPEG libvips refuses is decoded by ffmpeg's JPEG demuxer only, then turned upright (D-169).
func TestConcealedDamagedJPEG(t *testing.T) {
	for _, tc := range []struct{ orientation, angle string }{{"1", ""}, {"6", "d90"}, {"3", "d180"}, {"8", "d270"}} {
		var calls [][]string
		w := &Worker{Run: func(_ context.Context, name string, args ...string) ([]byte, error) {
			calls = append(calls, append([]string{name}, args...))
			if name == "exiftool" {
				return []byte(tc.orientation + "\n"), nil
			}
			return nil, nil
		}}
		if err := w.concealed(context.Background(), "/s/photo.jpg", "/w/preview.webp", "/w"); err != nil {
			t.Fatal(err)
		}
		ff := strings.Join(calls[0], " ")
		if calls[0][0] != "ffmpeg" || !strings.Contains(ff, "-format_whitelist jpeg_pipe -f jpeg_pipe -i /s/photo.jpg") {
			t.Fatalf("ffmpeg must read the JPEG with its JPEG demuxer only: %s", ff)
		}
		rotated := false
		for _, c := range calls {
			if c[0] == "vips" && c[1] == "rot" {
				rotated = c[len(c)-1] == tc.angle
			}
		}
		if rotated != (tc.angle != "") {
			t.Fatalf("orientation %s: rotation %q expected, calls %v", tc.orientation, tc.angle, calls)
		}
		if last := calls[len(calls)-1]; last[0] != "vips" || last[1] != "copy" || last[3] != "/w/preview.webp[Q=80,strip]" {
			t.Fatalf("preview not written: %v", last)
		}
	}
	w := &Worker{Run: func(_ context.Context, name string, _ ...string) ([]byte, error) {
		if name == "ffmpeg" {
			return nil, errors.New("exit status 69")
		}
		return nil, nil
	}}
	if w.concealed(context.Background(), "/s/photo.jpg", "/w/preview.webp", "/w") == nil {
		t.Fatal("an undecodable JPEG must fail (the job is then retried and marked failed)")
	}
}

func TestColourProfilesAreKept(t *testing.T) {
	// Profiled images (iPhone Display P3) become Display P3 with only their profile; others stay sRGB, stripped.
	for _, tagged := range []bool{true, false} {
		w := &Worker{Run: func(_ context.Context, name string, args ...string) ([]byte, error) {
			if name == "vipsheader" && tagged {
				return []byte("profile"), nil
			}
			return nil, errors.New("no profile")
		}}
		got := strings.Join(w.imageArgs(context.Background(), "/in", "/out.webp", 80, "--size", "1920x1920"), " ")
		want := "/in --size 1920x1920 -o /out.webp[Q=80,strip]"
		if tagged {
			want = "/in --size 1920x1920 --export-profile p3 -o /out.webp[Q=80,keep=icc]"
		}
		if got != want {
			t.Fatalf("tagged=%v: %q, want %q", tagged, got, want)
		}
	}
}

func TestHDRPostersAreMappedToSDR(t *testing.T) {
	if !strings.Contains(posterFilter(true), hdrToSDR+",format=yuv420p") || strings.Contains(posterFilter(false), "tonemap") {
		t.Fatalf("poster filters: %q / %q", posterFilter(true), posterFilter(false))
	}
}

func TestRecolourIsForPhotosOnly(t *testing.T) {
	w := &Worker{Run: func(context.Context, string, ...string) ([]byte, error) { t.Fatal("no tool runs"); return nil, nil }}
	if _, err := w.Recolour(context.Background(), Job{Task: "recolour", Contract: 11, Kind: "video"}); !errors.Is(err, errUnsupported) {
		t.Fatalf("video: %v", err)
	}
}
