// Package media is the cloudy-media worker: it leases photo and video jobs from Cloudy Core, reads
// the stored object read-only, writes WebP derivatives (thumb: 400 px square crop, preview: fits
// 1920 px) into derived/, and reports metadata (capture time, size, camera, location, perceptual hash).
//
// Stored files are untrusted input. The external tools run one job at a time with timeouts, inside a
// container that can write only derived/ (see deploy/dev/compose.yaml); libvips blocks its untrusted
// loaders (VIPS_BLOCK_UNTRUSTED).
package media

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	_ "image/png" // dHash input written by vips
	"io"
	"log/slog"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"cloudy/transfer/internal/core"
	"cloudy/transfer/internal/guard"
	"cloudy/transfer/internal/objects"
)

// Contract is the version of the job contract between Core and this worker (Core's
// storage/workers.py). Core hands out only the Tasks a worker declares under a compatible contract, and
// the worker gives back, untouched, any job whose task or contract it does not know.
const Contract = 5

// Tasks this worker implements: thumbnails and metadata, playback copies, hover previews, PDF renditions,
// the full metadata shown when comparing copies (contract 3), gallery tiles (contract 4) and their ThumbHash
// placeholders (contract 5).
var Tasks = []string{"derive", "play", "motion", "doc", "meta", "tile"}

type Job struct {
	ID          string  `json:"job"`
	Task        string  `json:"task"`     // one of Tasks
	Contract    int     `json:"contract"` // the contract version the task needs
	Duration    float64 `json:"duration"`
	Key         string  `json:"object_key"`
	Kind        string  `json:"kind"`
	ContentType string  `json:"content_type"`
	Size        int64   `json:"size"`
}

type Result struct {
	Width       int      `json:"width"`
	Height      int      `json:"height"`
	Duration    float64  `json:"duration"`
	TakenAt     *string  `json:"taken_at"`
	TakenOffset *string  `json:"taken_offset"`
	CameraMake  *string  `json:"camera_make"`
	CameraModel *string  `json:"camera_model"`
	LensModel   *string  `json:"lens_model"`
	Latitude    *float64 `json:"latitude"`
	Longitude   *float64 `json:"longitude"`
	PHash       *string  `json:"phash"`
	Variants    []string `json:"variants"`
	Playable    *bool    `json:"playable,omitempty"` // videos: browsers play the original as stored
}

// Runner executes a tool and returns its standard output (replaced in tests).
type Runner func(ctx context.Context, name string, args ...string) ([]byte, error)

func ExecRunner(ctx context.Context, name string, args ...string) ([]byte, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	// Own process group: a timeout kills the tool and everything it started (LibreOffice forks).
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error { return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) }
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	cmd.WaitDelay = 5 * time.Second
	if err := cmd.Run(); err != nil {
		msg := strings.TrimSpace(errb.String())
		if len(msg) > 160 {
			msg = msg[:160]
		}
		return nil, fmt.Errorf("%s: %w: %s", filepath.Base(name), err, msg)
	}
	return out.Bytes(), nil
}

type Worker struct {
	Core    *core.Client
	Guard   *guard.Guard
	Objects *objects.Store
	Root    string
	Name    string
	Log     *slog.Logger
	Run     Runner
	Poll    time.Duration
	Lanes   []string // derive, play, doc (default: derive and play)
	Version string
}

// Loop claims and processes jobs until ctx ends, in two lanes: thumbnails and previews, and playback
// conversions, so a conversion lasting minutes never delays the thumbnails of new uploads. It claims
// nothing while storage is unavailable, so an outage does not use up the jobs' attempts.
func (w *Worker) Loop(ctx context.Context) {
	var wg sync.WaitGroup
	lanes := w.Lanes
	if len(lanes) == 0 {
		lanes = []string{"derive", "play"}
	}
	for _, lane := range lanes {
		wg.Add(1)
		go func() {
			defer wg.Done()
			w.lane(ctx, lane)
		}()
	}
	wg.Wait()
}

func (w *Worker) lane(ctx context.Context, lane string) {
	for ctx.Err() == nil {
		if err := w.Guard.RequireWritableArea("derived", 256<<20); err != nil {
			w.Log.Warn("storage_unavailable", "error", err.Error())
			sleep(ctx, 30*time.Second)
			continue
		}
		var claim struct {
			Jobs []Job `json:"jobs"`
		}
		if err := w.Core.Call(ctx, "internal/media/claim", map[string]any{
			"limit": 1, "worker": w.Name, "lane": lane, "contract": Contract, "tasks": Tasks, "version": w.Version,
		}, &claim); err != nil {
			w.Log.Warn("claim_failed", "lane", lane, "error", err.Error())
			sleep(ctx, 10*time.Second)
			continue
		}
		if len(claim.Jobs) == 0 {
			sleep(ctx, w.Poll)
			continue
		}
		for _, job := range claim.Jobs {
			w.handle(ctx, job, lane)
		}
	}
}

// Supports reports whether this worker implements the job: a known task under a contract it meets.
func Supports(job Job) bool {
	return job.Contract >= 1 && job.Contract <= Contract && slices.Contains(Tasks, job.Task)
}

func (w *Worker) handle(ctx context.Context, job Job, lane string) {
	started := time.Now()
	task := job.Task
	if !Supports(job) {
		// Never guess: a job this worker does not understand goes back to Core untouched, so an
		// outdated image cannot damage derivatives made by a newer one (D-080).
		w.Log.Warn("media_unsupported", "job", job.ID, "task", task, "contract", job.Contract, "worker_contract", Contract)
		_ = w.Core.Call(ctx, "internal/media/release", map[string]any{"job": job.ID, "task": task, "worker": w.Name, "lane": lane}, nil)
		return
	}
	var res *Result
	var meta map[string]any
	var hash string
	var err error
	switch task {
	case "meta":
		meta, err = w.Meta(ctx, job)
	case "tile":
		hash, err = w.Tile(ctx, job)
	case "play":
		err = w.Play(ctx, job)
	case "motion":
		err = w.Motion(ctx, job)
	case "doc":
		err = w.Document(ctx, job)
	case "derive":
		res, err = w.Process(ctx, job)
	}
	if err != nil {
		permanent := errors.Is(err, errUnsupported)
		w.Log.Warn("media_failed", "job", job.ID, "task", task, "kind", job.Kind, "error", err.Error(), "permanent", permanent)
		_ = w.Core.Call(ctx, "internal/media/failed", map[string]any{"job": job.ID, "task": task, "error": err.Error(), "permanent": permanent}, nil)
		return
	}
	body := map[string]any{"job": job.ID, "task": task}
	if res != nil {
		body["result"] = res
	}
	if meta != nil {
		body["meta"] = meta
	}
	if hash != "" {
		body["placeholder"] = hash
	}
	if err := w.Core.Call(ctx, "internal/media/done", body, nil); err != nil {
		w.Log.Warn("report_failed", "job", job.ID, "error", err.Error()) // the lease expires; the job runs again
		return
	}
	w.Log.Info("media_done", "job", job.ID, "task", task, "kind", job.Kind, "ms", time.Since(started).Milliseconds())
}

var errUnsupported = errors.New("unsupported media")

// imageLoaders are the libvips loaders accepted for originals.
var imageLoaders = map[string]bool{
	"jpegload": true, "pngload": true, "gifload": true, "webpload": true, "tiffload": true, "heifload": true,
}

// ffmpegInput limits ffmpeg to local files and real video containers (demuxer names as ffmpeg lists
// them), so a playlist or concat script cannot make it read other files.
var ffmpegInput = [4]string{"-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,avi,mpegts"}

// Sniff identifies an original by its first bytes: "image", "video", or an error for anything else.
func Sniff(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	b := make([]byte, 512)
	n, _ := io.ReadFull(f, b)
	b = b[:n]
	has := func(off int, sig string) bool { return len(b) >= off+len(sig) && string(b[off:off+len(sig)]) == sig }
	switch {
	case has(0, "\xff\xd8\xff"), has(0, "\x89PNG\r\n\x1a\n"), has(0, "GIF87a"), has(0, "GIF89a"),
		has(0, "RIFF") && has(8, "WEBP"), has(0, "II*\x00"), has(0, "MM\x00*"), isBMP(b):
		return "image", nil
	case has(4, "ftyp") && len(b) >= 12:
		size := int(b[0])<<24 | int(b[1])<<16 | int(b[2])<<8 | int(b[3])
		brands := []string{string(b[8:12])}
		for off := 16; off+4 <= min(size, len(b)); off += 4 {
			brands = append(brands, string(b[off:off+4]))
		}
		for _, br := range brands {
			switch br {
			case "heic", "heix", "heim", "heis", "mif1", "msf1", "avif", "avis":
				return "image", nil
			}
		}
		return "video", nil
	case has(4, "moov"), has(4, "mdat"), has(4, "wide"), has(4, "free"), has(4, "skip"): // QuickTime without ftyp
		return "video", nil
	case has(0, "\x1a\x45\xdf\xa3"), has(0, "RIFF") && has(8, "AVI "):
		return "video", nil
	case len(b) > 188 && b[0] == 0x47 && b[188] == 0x47: // MPEG transport stream (camera .mts)
		return "video", nil
	}
	return "", errUnsupported
}

// isBMP: "BM", then a DIB header of one of the sizes Windows and OS/2 bitmaps use.
func fileIsBMP(path string) bool {
	f, err := os.Open(path)
	if err != nil {
		return false
	}
	defer f.Close()
	b := make([]byte, 18)
	n, _ := io.ReadFull(f, b)
	return isBMP(b[:n])
}

func isBMP(b []byte) bool {
	if len(b) < 18 || b[0] != 'B' || b[1] != 'M' {
		return false
	}
	switch int(b[14]) | int(b[15])<<8 | int(b[16])<<16 | int(b[17])<<24 {
	case 12, 40, 52, 56, 64, 108, 124:
		return true
	}
	return false
}

// bmpToPNG decodes a bitmap with ffmpeg's BMP decoder only (libvips has no native BMP loader and its
// generic loader stays disabled); the PNG then takes the normal image path.
func (w *Worker) bmpToPNG(ctx context.Context, src, dst string) error {
	_, err := w.Run(ctx, "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
		"-format_whitelist", "bmp_pipe", "-f", "bmp_pipe", "-i", src, "-frames:v", "1", "-y", dst)
	return err
}

// Process makes the derivatives in a private work directory and moves it into place in one rename.
func (w *Worker) Process(ctx context.Context, job Job) (*Result, error) {
	src, err := w.Objects.Path(job.Key)
	if err != nil {
		return nil, err
	}
	final, err := w.Objects.DerivedDir(job.Key)
	if err != nil {
		return nil, err
	}
	if _, err := os.Stat(src); err != nil {
		return nil, fmt.Errorf("object missing: %w", err)
	}
	timeout := 2 * time.Minute
	if job.Kind == "video" {
		timeout = 5 * time.Minute
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	work := filepath.Join(w.Root, "derived", ".work", job.ID)
	_ = os.RemoveAll(work)
	if err := os.MkdirAll(work, 0o700); err != nil {
		return nil, err
	}
	defer os.RemoveAll(work)

	// Stored files are untrusted: only known containers reach the tools, and each tool is held to the
	// loaders or demuxers the sniffed type needs (no playlists, SVG, PDF or other formats that can
	// pull in further files).
	if kind, err := Sniff(src); err != nil || kind != job.Kind {
		return nil, errUnsupported
	}
	original := src
	if job.Kind == "image" && fileIsBMP(src) {
		decoded := filepath.Join(work, "decoded.png")
		if err := w.bmpToPNG(ctx, src, decoded); err != nil {
			return nil, err
		}
		src = decoded
	}
	if job.Kind == "image" {
		out, err := w.Run(ctx, "vipsheader", "-f", "vips-loader", src)
		if err != nil {
			return nil, err
		}
		if !imageLoaders[strings.TrimSpace(string(out))] {
			return nil, errUnsupported
		}
	}
	res, err := w.metadata(ctx, original, job.Kind)
	if err != nil {
		return nil, err
	}
	preview := filepath.Join(work, "preview.webp")
	switch job.Kind {
	case "image":
		if _, err := w.Run(ctx, "vipsthumbnail", src, "--size", "1920x1920", "-o", preview+"[Q=80,strip]"); err != nil {
			return nil, err // retried, then marked failed after the last attempt (Core counts them)
		}
	case "video":
		at := math.Min(1, res.Duration/3)
		err := w.poster(ctx, src, preview, at)
		if err != nil && at > 0 { // very short or oddly cut videos: take the first frame
			err = w.poster(ctx, src, preview, 0)
		}
		if err != nil {
			return nil, err
		}
		playable := w.playable(ctx, src)
		res.Playable = &playable
	default:
		return nil, errUnsupported
	}
	thumb := filepath.Join(work, "thumb.webp")
	if _, err := w.Run(ctx, "vipsthumbnail", preview, "--size", "400x400", "--smartcrop", "attention", "-o", thumb+"[Q=72,strip]"); err != nil {
		return nil, err
	}
	if res.Width == 0 || res.Height == 0 { // no usable header: use the upright preview's proportions
		if out, err := w.Run(ctx, "vipsheader", "-f", "width", preview); err == nil {
			fmt.Sscan(string(out), &res.Width)
		}
		if out, err := w.Run(ctx, "vipsheader", "-f", "height", preview); err == nil {
			fmt.Sscan(string(out), &res.Height)
		}
	}
	if h, err := w.dhash(ctx, preview, work); err == nil {
		res.PHash = &h
	}
	if err := os.MkdirAll(filepath.Dir(final), 0o700); err != nil {
		return nil, err
	}
	if _, err := os.Stat(src); err != nil { // garbage-collected while processing: publish nothing
		return nil, fmt.Errorf("object missing: %w", err)
	}
	// Replace only this task's files, each atomically: playback copies, hover previews and face
	// thumbnails in the same directory are other tasks' results and stay.
	if err := os.MkdirAll(final, 0o700); err != nil {
		return nil, err
	}
	for _, name := range []string{"thumb.webp", "preview.webp"} {
		if err := os.Rename(filepath.Join(work, name), filepath.Join(final, name)); err != nil {
			return nil, err
		}
	}
	_ = objects.SyncDir(final)
	_ = objects.SyncDir(filepath.Dir(final))
	res.Variants = []string{"thumb", "preview"}
	return res, nil
}

// playable reports whether browsers play the original as stored: H.264 (8-bit 4:2:0) with AAC or MP3
// in MP4/QuickTime, or VP8/VP9/AV1 with Opus or Vorbis in WebM. Anything else gets a converted copy.
func (w *Worker) playable(ctx context.Context, src string) bool {
	out, err := w.Run(ctx, "ffprobe", "-v", "error", ffmpegInput[0], ffmpegInput[1], ffmpegInput[2], ffmpegInput[3],
		"-show_entries", "format=format_name:stream=codec_type,codec_name,pix_fmt", "-of", "json", src)
	if err != nil {
		return false
	}
	return Playable(out)
}

// Playable decides from ffprobe's JSON (see playable).
func Playable(probe []byte) bool {
	var p struct {
		Format struct {
			Name string `json:"format_name"`
		} `json:"format"`
		Streams []struct {
			Type   string `json:"codec_type"`
			Codec  string `json:"codec_name"`
			PixFmt string `json:"pix_fmt"`
		} `json:"streams"`
	}
	if json.Unmarshal(probe, &p) != nil {
		return false
	}
	mp4 := strings.HasPrefix(p.Format.Name, "mov,")
	webm := strings.HasPrefix(p.Format.Name, "matroska")
	videos := 0
	for _, st := range p.Streams {
		switch st.Type {
		case "video":
			if st.Codec == "mjpeg" || st.Codec == "png" { // embedded cover art
				continue
			}
			videos++
			eightBit := st.PixFmt == "yuv420p" || st.PixFmt == "yuvj420p"
			ok := (mp4 && st.Codec == "h264" && eightBit) || (webm && (st.Codec == "vp8" || st.Codec == "vp9" || st.Codec == "av1"))
			if !ok {
				return false
			}
		case "audio":
			ok := (mp4 && (st.Codec == "aac" || st.Codec == "mp3")) || (webm && (st.Codec == "opus" || st.Codec == "vorbis"))
			if !ok {
				return false
			}
		}
	}
	return videos == 1
}

// Play writes play.mp4, a browser-playable copy of a video (H.264/AAC, at most 1280 px, fast start)
// next to its images. The original is never changed.
func (w *Worker) Play(ctx context.Context, job Job) error {
	src, err := w.Objects.Path(job.Key)
	if err != nil {
		return err
	}
	final, err := w.Objects.DerivedDir(job.Key)
	if err != nil {
		return err
	}
	if kind, err := Sniff(src); err != nil || kind != "video" {
		return errUnsupported
	}
	if err := w.Guard.RequireWritableArea("derived", max(256<<20, job.Size)); err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Minute+time.Duration(4*job.Duration*float64(time.Second)))
	defer cancel()
	work := filepath.Join(w.Root, "derived", ".work", job.ID+"-play")
	_ = os.RemoveAll(work)
	if err := os.MkdirAll(work, 0o700); err != nil {
		return err
	}
	defer os.RemoveAll(work)
	out := filepath.Join(work, "play.mp4")
	if _, err := w.Run(ctx, "ffmpeg", "-nostdin", "-v", "error", ffmpegInput[0], ffmpegInput[1], ffmpegInput[2],
		ffmpegInput[3], "-i", src, "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn", "-map_metadata", "-1",
		"-vf", "scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p",
		"-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-maxrate", "5M", "-bufsize", "10M",
		"-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart", "-threads", "2", "-y", out); err != nil {
		return err
	}
	if fi, err := os.Stat(out); err != nil || fi.Size() == 0 {
		return errors.New("no output")
	}
	if _, err := os.Stat(src); err != nil { // garbage-collected meanwhile: publish nothing
		return fmt.Errorf("object missing: %w", err)
	}
	if err := os.Rename(out, filepath.Join(final, "play.mp4")); err != nil {
		return err
	}
	_ = objects.SyncDir(final)
	return nil
}

// MotionSeconds is the length of a hover preview; MotionSide its longest side in pixels (sharp on a
// HiDPI grid tile while staying a few hundred kilobytes).
const (
	MotionSeconds = 10
	MotionSide    = 720
)

// Motion writes motion.mp4, the muted hover preview of a video or Live Photo motion part: its first
// seconds, upright (ffmpeg applies the rotation), H.264 at most 720 px and 30 fps, fast start, so a
// browser starts it after a few kilobytes instead of fetching the original.
func (w *Worker) Motion(ctx context.Context, job Job) error {
	src, err := w.Objects.Path(job.Key)
	if err != nil {
		return err
	}
	final, err := w.Objects.DerivedDir(job.Key)
	if err != nil {
		return err
	}
	if kind, err := Sniff(src); err != nil || kind != "video" {
		return errUnsupported
	}
	if _, err := os.Stat(final); err != nil {
		return fmt.Errorf("no derived images yet: %w", err)
	}
	if err := w.Guard.RequireWritableArea("derived", 256<<20); err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(ctx, 5*time.Minute)
	defer cancel()
	work := filepath.Join(w.Root, "derived", ".work", job.ID+"-motion")
	_ = os.RemoveAll(work)
	if err := os.MkdirAll(work, 0o700); err != nil {
		return err
	}
	defer os.RemoveAll(work)
	out := filepath.Join(work, "motion.mp4")
	side := strconv.Itoa(MotionSide)
	if _, err := w.Run(ctx, "ffmpeg", "-nostdin", "-v", "error", ffmpegInput[0], ffmpegInput[1], ffmpegInput[2],
		ffmpegInput[3], "-i", src, "-t", strconv.Itoa(MotionSeconds), "-map", "0:v:0", "-an", "-sn", "-dn",
		"-map_metadata", "-1", "-fpsmax", "30",
		"-vf", "scale='min("+side+",iw)':'min("+side+",ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p",
		"-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-maxrate", "1500k", "-bufsize", "3M",
		"-profile:v", "high", "-movflags", "+faststart", "-threads", "2", "-y", out); err != nil {
		return err
	}
	if fi, err := os.Stat(out); err != nil || fi.Size() == 0 {
		return errors.New("no output")
	}
	if _, err := os.Stat(src); err != nil { // garbage-collected meanwhile: publish nothing
		return fmt.Errorf("object missing: %w", err)
	}
	if err := os.Rename(out, filepath.Join(final, "motion.mp4")); err != nil {
		return err
	}
	_ = objects.SyncDir(final)
	return nil
}

func (w *Worker) poster(ctx context.Context, src, dst string, at float64) error {
	_, err := w.Run(ctx, "ffmpeg", "-nostdin", "-v", "error", "-threads", "2", ffmpegInput[0], ffmpegInput[1],
		ffmpegInput[2], ffmpegInput[3], "-ss", fmt.Sprintf("%.2f", at), "-i", src,
		"-frames:v", "1", "-an", "-sn", "-dn",
		"-vf", "scale='min(1920,iw)':'min(1920,ih)':force_original_aspect_ratio=decrease",
		"-c:v", "libwebp", "-quality", "80", "-y", dst)
	if err != nil {
		return err
	}
	// Seeking past a video track that ends before the container (one frame plus longer audio) still
	// exits 0, with an empty image: only a file libvips can read counts.
	if _, err := w.Run(ctx, "vipsheader", dst); err != nil {
		return errors.New("no frame")
	}
	return nil
}

// dhash is a 64-bit difference hash of the upright image (9x8 grey): similar pictures differ in few bits.
func (w *Worker) dhash(ctx context.Context, preview, work string) (string, error) {
	out := filepath.Join(work, "hash.png")
	if _, err := w.Run(ctx, "vips", "thumbnail", preview, out, "9", "--height", "8", "--size", "force"); err != nil {
		return "", err
	}
	f, err := os.Open(out)
	if err != nil {
		return "", err
	}
	defer f.Close()
	img, _, err := image.Decode(f)
	if err != nil {
		return "", err
	}
	return DHash(img)
}

func DHash(img image.Image) (string, error) {
	b := img.Bounds()
	if b.Dx() != 9 || b.Dy() != 8 {
		return "", fmt.Errorf("unexpected hash image %dx%d", b.Dx(), b.Dy())
	}
	luma := func(x, y int) float64 {
		r, g, bl, _ := img.At(b.Min.X+x, b.Min.Y+y).RGBA()
		return 0.299*float64(r) + 0.587*float64(g) + 0.114*float64(bl)
	}
	var bits uint64
	for y := 0; y < 8; y++ {
		for x := 0; x < 8; x++ {
			bits <<= 1
			if luma(x, y) < luma(x+1, y) {
				bits |= 1
			}
		}
	}
	buf := make([]byte, 8)
	for i := 7; i >= 0; i-- {
		buf[i] = byte(bits)
		bits >>= 8
	}
	return hex.EncodeToString(buf), nil
}

// --- metadata ---------------------------------------------------------------------------------------

var (
	exifDate = regexp.MustCompile(`^(\d{4}):(\d{2}):(\d{2}) (\d{2}):(\d{2}):(\d{2})`)
	offsetRE = regexp.MustCompile(`^[+-]\d{2}:\d{2}$`)
)

func (w *Worker) metadata(ctx context.Context, src, kind string) (*Result, error) {
	out, err := w.Run(ctx, "exiftool", "-json", "-n", "-q", "-q", "-fast", "-api", "largefilesupport=1",
		"-DateTimeOriginal", "-OffsetTimeOriginal", "-CreateDate", "-Make", "-Model", "-LensModel",
		"-GPSLatitude", "-GPSLongitude", "-ImageWidth", "-ImageHeight", "-Orientation", "-Rotation", "-Duration", src)
	res := &Result{Variants: []string{}}
	if err != nil {
		return res, nil // metadata is optional; the derivatives decide whether the file is usable
	}
	var tags []map[string]any
	if json.Unmarshal(out, &tags) != nil || len(tags) == 0 {
		return res, nil
	}
	ParseTags(tags[0], kind, res)
	return res, nil
}

// ParseTags fills res from exiftool's numeric JSON output.
func ParseTags(t map[string]any, kind string, res *Result) {
	str := func(k string) string {
		if v, ok := t[k]; ok {
			s := strings.TrimSpace(fmt.Sprint(v))
			if len(s) > 120 {
				s = s[:120]
			}
			return s
		}
		return ""
	}
	num := func(k string) (float64, bool) {
		if v, ok := t[k].(float64); ok && !math.IsNaN(v) && !math.IsInf(v, 0) {
			return v, true
		}
		return 0, false
	}
	opt := func(s string) *string {
		if s == "" {
			return nil
		}
		return &s
	}
	if v, ok := num("ImageWidth"); ok && v > 0 && v < 1e6 {
		res.Width = int(v)
	}
	if v, ok := num("ImageHeight"); ok && v > 0 && v < 1e6 {
		res.Height = int(v)
	}
	// Orientations 5-8 and video rotations of 90/270 degrees display the picture turned on its side.
	o, _ := num("Orientation")
	rot, _ := num("Rotation")
	if (o >= 5 && o <= 8) || int(rot)%180 == 90 {
		res.Width, res.Height = res.Height, res.Width
	}
	if v, ok := num("Duration"); ok && v > 0 && v < 1e7 {
		res.Duration = v
	}
	if kind == "video" {
		// QuickTime CreateDate is UTC by specification.
		if m := exifDate.FindStringSubmatch(str("CreateDate")); m != nil && m[1] != "0000" {
			s := fmt.Sprintf("%s-%s-%sT%s:%s:%sZ", m[1], m[2], m[3], m[4], m[5], m[6])
			res.TakenAt = &s
		}
	}
	if m := exifDate.FindStringSubmatch(str("DateTimeOriginal")); m != nil && m[1] != "0000" {
		s := fmt.Sprintf("%s-%s-%sT%s:%s:%s", m[1], m[2], m[3], m[4], m[5], m[6])
		if off := str("OffsetTimeOriginal"); offsetRE.MatchString(off) {
			res.TakenOffset = &off
			s += off
		}
		res.TakenAt = &s
	}
	res.CameraMake, res.CameraModel, res.LensModel = opt(str("Make")), opt(str("Model")), opt(str("LensModel"))
	lat, okLat := num("GPSLatitude")
	lon, okLon := num("GPSLongitude")
	if okLat && okLon && math.Abs(lat) <= 90 && math.Abs(lon) <= 180 && (lat != 0 || lon != 0) {
		res.Latitude, res.Longitude = &lat, &lon
	}
}

func sleep(ctx context.Context, d time.Duration) {
	select {
	case <-ctx.Done():
	case <-time.After(d):
	}
}
