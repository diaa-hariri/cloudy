package media

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

const iphoneProbe = `{"streams":[{"codec_name":"hevc","width":3840,"height":2160,"sample_aspect_ratio":"1:1",
"avg_frame_rate":"60/1","r_frame_rate":"60/1","field_order":"progressive","color_transfer":"arib-std-b67",
"side_data_list":[{"side_data_type":"Display Matrix","rotation":-90}]}]}`

func TestParseVideoInfo(t *testing.T) {
	v, err := parseVideoInfo([]byte(iphoneProbe))
	if err != nil {
		t.Fatal(err)
	}
	if v.Codec != "hevc" || v.Width != 3840 || v.FPS != 60 || v.Rotation != -90 || !v.hdr() || v.interlaced() || !v.quarterTurn() {
		t.Fatalf("%+v", v)
	}
	dvd, err := parseVideoInfo([]byte(`{"streams":[{"codec_name":"mpeg2video","width":720,"height":576,
		"sample_aspect_ratio":"64:45","avg_frame_rate":"0/0","r_frame_rate":"25/1","field_order":"tt"}]}`))
	if err != nil || dvd.SARNum != 64 || dvd.FPS != 25 || !dvd.interlaced() || dvd.hdr() {
		t.Fatalf("%+v %v", dvd, err)
	}
	for _, bad := range []string{`{}`, `{"streams":[]}`, `{"streams":[{"width":0,"height":10}]}`, `not json`} {
		if _, err := parseVideoInfo([]byte(bad)); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
}

func TestOutputSize(t *testing.T) {
	cases := []struct {
		v              videoInfo
		cw, ch, sw, sh int
	}{
		{videoInfo{Width: 3840, Height: 2160, SARNum: 1, SARDen: 1, Rotation: -90}, 1280, 720, 720, 1280},
		{videoInfo{Width: 1920, Height: 1080, SARNum: 1, SARDen: 1}, 1280, 720, 1280, 720},
		{videoInfo{Width: 720, Height: 576, SARNum: 64, SARDen: 45}, 1024, 576, 1024, 576}, // anamorphic 16:9 DVD
		{videoInfo{Width: 640, Height: 480, SARNum: 1, SARDen: 1}, 640, 480, 640, 480},     // never enlarged
		{videoInfo{Width: 321, Height: 241, SARNum: 1, SARDen: 1, Rotation: 180}, 322, 242, 322, 242},
	}
	for _, c := range cases {
		cw, ch, sw, sh := outputSize(c.v, 1280)
		if cw != c.cw || ch != c.ch || sw != c.sw || sh != c.sh {
			t.Errorf("%+v: %dx%d shown %dx%d", c.v, cw, ch, sw, sh)
		}
	}
}

func TestVideoArgs(t *testing.T) {
	iphone, _ := parseVideoInfo([]byte(iphoneProbe))
	has := func(args []string, parts ...string) bool {
		joined := strings.Join(args, " ")
		for _, p := range parts {
			if !strings.Contains(joined, p) {
				t.Logf("missing %q in %s", p, joined)
				return false
			}
		}
		return true
	}
	common := []string{"-format_whitelist mov,matroska,avi,mpegts,asf,mpeg", "-fpsmax 30", "-movflags +faststart", "-progress pipe:1", "-map_metadata -1"}

	sw := videoArgs(iphone, "/in", "/out.mp4", playSpec, nil)
	if !has(sw, append(common, "-threads 2", "fps=30,", hdrToSDR, "libx264", "-map 0:a:0?", "-c:a aac")...) || has(sw, "vaapi") {
		t.Error("software HDR")
	}
	gpu := videoArgs(iphone, "/in", "/out.mp4", playSpec, &Accel{Device: "/dev/dri/renderD128", Vulkan: true})
	if !has(gpu, append(common, "-hwaccel vaapi", "-noautorotate", "scale_vaapi=w=1280:h=720:format=p010", "libplacebo",
		"transpose_vaapi=dir=clock", "h264_vaapi", "-filter_hw_device vk", gpuInput, "-noautorotate -display_rotation 0")...) || has(gpu, "libx264", "zscale") {
		t.Error("GPU HDR with Vulkan")
	}
	noVK := videoArgs(iphone, "/in", "/out.mp4", playSpec, &Accel{Device: "/dev/dri/renderD128"})
	if !has(noVK, "hwdownload,format=p010", "tonemap=hable", "hwupload", "h264_vaapi", "-filter_hw_device va") || has(noVK, "libplacebo") {
		t.Error("GPU HDR without Vulkan")
	}
	wmv := videoInfo{Codec: "wmv2", Width: 640, Height: 480, SARNum: 1, SARDen: 1, FPS: 30}
	enc := videoArgs(wmv, "/in", "/out.mp4", motionSpec, &Accel{Device: "/dev/dri/renderD128"})
	if !has(enc, "-threads 2", upright, "hwupload", "h264_vaapi", "-t 10", "-an") || has(enc, "-hwaccel vaapi", "-map 0:a:0?") {
		t.Error("software decoding, GPU encoding")
	}
	dvd := videoInfo{Codec: "mpeg2video", Width: 720, Height: 576, SARNum: 64, SARDen: 45, FPS: 25, FieldOrder: "tt"}
	mjpeg := videoInfo{Codec: "mjpeg", Width: 640, Height: 480, SARNum: 1, SARDen: 1, FPS: 30}
	if m := videoArgs(mjpeg, "/in", "/out.mp4", playSpec, &Accel{Device: "/dev/dri/renderD128"}); has(m, "-hwaccel vaapi") || !has(m, "h264_vaapi") {
		t.Error("MJPEG decodes in software, encodes on the GPU")
	}
	if d := videoArgs(dvd, "/in", "/out.mp4", playSpec, &Accel{Device: "/dev/dri/renderD128"}); !has(d, upright, "hwupload", "h264_vaapi") || has(d, "-hwaccel vaapi", "fps=30") {
		t.Error("interlaced DVD: deinterlaced in software, encoded on the GPU")
	}
}

func TestConversionCap(t *testing.T) {
	iphone, _ := parseVideoInfo([]byte(iphoneProbe))
	hd := videoInfo{Codec: "h264", Width: 1920, Height: 1080, FPS: 30}
	if conversionCap(iphone, 67, true) >= conversionCap(iphone, 67, false) {
		t.Error("the GPU budget must be smaller")
	}
	if conversionCap(hd, 67, false) >= conversionCap(iphone, 67, false) {
		t.Error("4K60 HDR HEVC needs more time than 1080p30 H.264")
	}
	if got := conversionCap(hd, 60, false); got != 14*time.Minute {
		t.Errorf("1080p30 minute in software: %s", got)
	}
	if conversionCap(hd, 1e7, false) != 12*time.Hour {
		t.Error("cap")
	}
	// The slowest GPU speeds measured with both thumbnail lanes decoding 4K (D-170) fit with a margin.
	hdr1080 := videoInfo{Codec: "hevc", Width: 1920, Height: 1080, FPS: 30, Transfer: "arib-std-b67"}
	sdr1080 := videoInfo{Codec: "hevc", Width: 1080, Height: 1920, FPS: 30}
	for _, c := range []struct {
		name    string
		v       videoInfo
		seconds float64
		speed   float64
	}{{"1080p30 HDR, 8 min", hdr1080, 504, 0.41}, {"1080p30, 26 s", sdr1080, 26, 0.24}, {"1080p30, 30 min", sdr1080, 1921, 0.24},
		{"4K60 HDR, 67 s", iphone, 67, 0.30}, {"4K60 HDR, 30 min", iphone, 1778, 0.30}} {
		need := time.Duration(c.seconds / c.speed * float64(time.Second))
		if got := conversionCap(c.v, c.seconds, true); float64(got) < 1.4*float64(need) {
			t.Errorf("%s on the GPU: budget %s, slowest measured %s", c.name, got, need)
		}
	}
}

func fastWatchdog(t *testing.T) {
	old := [4]time.Duration{stallLimit, warmup, heartbeatEvery, watchTick}
	stallLimit, warmup, heartbeatEvery, watchTick = 150*time.Millisecond, 50*time.Millisecond, 30*time.Millisecond, 5*time.Millisecond
	t.Cleanup(func() { stallLimit, warmup, heartbeatEvery, watchTick = old[0], old[1], old[2], old[3] })
}

func quietWorker() *Worker {
	return &Worker{Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
}

func TestWatchdogStopsStalledAndHopelessConversions(t *testing.T) {
	fastWatchdog(t)
	w := quietWorker()
	job := Job{ID: "j", Task: "play"}
	// Reports one position, then hangs until killed.
	w.Progress = func(ctx context.Context, progress func(float64), _ string, _ ...string) error {
		progress(1)
		<-ctx.Done()
		return ctx.Err()
	}
	if err := w.convert(context.Background(), job, 10, time.Hour, nil); !errors.Is(err, errStalled) {
		t.Fatalf("stall: %v", err)
	}
	// Progresses, but far too slowly for its cap.
	w.Progress = func(ctx context.Context, progress func(float64), _ string, _ ...string) error {
		for p := 0.01; ; p += 0.01 {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(10 * time.Millisecond):
				progress(p)
			}
		}
	}
	if err := w.convert(context.Background(), job, 100, 200*time.Millisecond, nil); !errors.Is(err, errTooSlow) {
		t.Fatalf("too slow: %v", err)
	}
	// Finishes: no error, the tool's own error passes through unchanged.
	w.Progress = func(ctx context.Context, progress func(float64), _ string, _ ...string) error {
		for p := 1.0; p <= 10; p++ {
			time.Sleep(10 * time.Millisecond)
			progress(p)
		}
		return nil
	}
	if err := w.convert(context.Background(), job, 10, time.Hour, nil); err != nil {
		t.Fatal(err)
	}
	boom := errors.New("ffmpeg: exit status 1")
	w.Progress = func(context.Context, func(float64), string, ...string) error { return boom }
	if err := w.convert(context.Background(), job, 10, time.Hour, nil); !errors.Is(err, boom) {
		t.Fatal(err)
	}
}

func TestGPUFailureFallsBackToSoftwareAndStopsAfterThree(t *testing.T) {
	w := quietWorker()
	w.Run = func(_ context.Context, name string, _ ...string) ([]byte, error) {
		if name != "ffprobe" {
			t.Fatalf("unexpected %s", name)
		}
		return []byte(iphoneProbe), nil
	}
	var gpuRuns, cpuRuns atomic.Int32
	w.Progress = func(_ context.Context, progress func(float64), _ string, args ...string) error {
		if strings.Contains(strings.Join(args, " "), "h264_vaapi") {
			gpuRuns.Add(1)
			return errors.New("ffmpeg: exit status 1: Failed to initialise VAAPI connection")
		}
		cpuRuns.Add(1)
		progress(10)
		return nil
	}
	w.Accel = &Accel{Device: "/dev/dri/renderD128", Vulkan: true}
	job := Job{ID: "j", Task: "play", Duration: 10}
	for i := 0; i < 4; i++ {
		if err := w.transcode(context.Background(), job, "/in", t.TempDir()+"/play.mp4", playSpec); err != nil {
			t.Fatal(err)
		}
	}
	if gpuRuns.Load() != 3 || cpuRuns.Load() != 4 || w.Accel.usable() || w.Accel.Suffix() != "" {
		t.Fatalf("gpu %d cpu %d usable %v", gpuRuns.Load(), cpuRuns.Load(), w.Accel.usable())
	}
	// After the pause the GPU is tried again.
	w.Accel.offUntil.Store(time.Now().Add(-time.Second).UnixNano())
	if !w.Accel.usable() {
		t.Fatal("GPU still paused")
	}
}

func TestHDROnTheGPUUploadsToVAAPI(t *testing.T) {
	// With HDR the filter device is Vulkan: the first upload must still name VAAPI (else every HDR video falls
	// back to software, as it did in Production on 2026-12-15).
	hdr := videoInfo{Codec: "hevc", Width: 3840, Height: 2160, FPS: 60, Transfer: "arib-std-b67"}
	args := strings.Join(videoArgs(hdr, "/in", "/out.mp4", playSpec, &Accel{Device: "/dev/dri/renderD128", Vulkan: true}), " ")
	if !strings.Contains(args, "-filter_hw_device vk") || !strings.Contains(args, "format=nv12|p010|vaapi,hwupload=derive_device=vaapi") {
		t.Fatalf("HDR GPU filters: %s", args)
	}
	if strings.Contains(args, "hwupload=extra_hw_frames") {
		t.Error("an upload without a device would go to Vulkan")
	}
}

func TestToolErrorSkipsDriverWarnings(t *testing.T) {
	got := toolError("MESA-INTEL: warning: ../src/intel/vulkan/anv_formats.c:976: FINISHME: support more multi-planar formats\nImpossible to convert between the formats\nError reinitializing filters!\n")
	if got != "Impossible to convert between the formats" {
		t.Errorf("toolError = %q", got)
	}
}

func TestOneConversionUsesTheGPUAtATime(t *testing.T) {
	a := &Accel{Device: "/dev/dri/renderD128"}
	ctx := context.Background()
	if !a.take(ctx, true) {
		t.Fatal("a free GPU is taken")
	}
	if a.take(ctx, false) {
		t.Fatal("a hover preview does not share the busy GPU")
	}
	got := make(chan bool)
	go func() { got <- a.take(ctx, true) }() // a playback copy waits
	select {
	case <-got:
		t.Fatal("the waiting conversion ran while the GPU was busy")
	case <-time.After(50 * time.Millisecond):
	}
	a.give()
	if !<-got {
		t.Fatal("the waiting conversion gets the GPU next")
	}
	if a.take(ctx, false) {
		t.Fatal("the GPU went to the waiting conversion, not to one that only tries")
	}
	a.give()
	cancelled, cancel := context.WithCancel(ctx)
	a.take(ctx, true)
	cancel()
	if a.take(cancelled, true) {
		t.Error("a cancelled wait does not take the GPU")
	}
	a.give()
}

func TestBusyGPUSendsHoverPreviewsToSoftwareAndPlaybackWaits(t *testing.T) {
	var mu sync.Mutex
	var gpuRuns, swRuns int
	w := &Worker{Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Accel: &Accel{Device: "/dev/dri/renderD128"},
		Run: func(ctx context.Context, name string, args ...string) ([]byte, error) {
			return []byte(`{"streams":[{"codec_name":"hevc","width":3840,"height":2160,"avg_frame_rate":"30/1"}]}`), nil
		},
		Progress: func(ctx context.Context, progress func(float64), name string, args ...string) error {
			mu.Lock()
			if strings.Contains(strings.Join(args, " "), "h264_vaapi") && strings.Contains(strings.Join(args, " "), "-hwaccel vaapi") {
				gpuRuns++
			} else {
				swRuns++
			}
			mu.Unlock()
			return nil
		}}
	ctx := context.Background()
	w.Accel.take(ctx, true) // another lane converts on the GPU
	if err := w.transcode(ctx, Job{ID: "m", Task: "motion", Duration: 30}, "/in", t.TempDir()+"/m.mp4", motionSpec); err != nil {
		t.Fatal(err)
	}
	done := make(chan error)
	go func() {
		done <- w.transcode(ctx, Job{ID: "p", Task: "play", Duration: 30}, "/in", t.TempDir()+"/p.mp4", playSpec)
	}()
	time.Sleep(50 * time.Millisecond)
	w.Accel.give()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if gpuRuns != 1 || swRuns != 1 {
		t.Errorf("gpu %d, software %d: want the playback copy on the GPU and the preview in software", gpuRuns, swRuns)
	}
}

func TestWithAGPUHoverPreviewsGoToThePlaybackLaneOnly(t *testing.T) {
	software := &Worker{}
	if !slices.Contains(software.laneTasks("derive"), "motion") {
		t.Error("without a GPU, idle thumbnail lanes make hover previews")
	}
	gpu := &Worker{Accel: &Accel{Device: "/dev/dri/renderD128"}}
	if slices.Contains(gpu.laneTasks("derive"), "motion") || !slices.Contains(gpu.laneTasks("derive"), "derive") {
		t.Errorf("thumbnail lane with a GPU: %v", gpu.laneTasks("derive"))
	}
	if !slices.Contains(gpu.laneTasks("play"), "motion") || !slices.Contains(gpu.laneTasks("play"), "play") {
		t.Errorf("playback lane with a GPU: %v", gpu.laneTasks("play"))
	}
	if !slices.Contains(Tasks, "motion") {
		t.Error("the shared task list is unchanged")
	}
}
