package media

// Playback copies and hover previews of videos, in software or on the Intel GPU (VAAPI, Vulkan for HDR tone
// mapping), under a progress-aware time budget (D-170). The original is only read; outputs are separate files.

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

// videoInfo is what a conversion needs to know about the first video stream (one ffprobe call).
type videoInfo struct {
	Codec      string
	Width      int
	Height     int
	SARNum     int
	SARDen     int
	Rotation   int // display matrix, degrees (90: shown turned counter-clockwise, as ffmpeg reports it)
	FPS        float64
	FieldOrder string
	Transfer   string
}

func (v videoInfo) hdr() bool { return v.Transfer == "arib-std-b67" || v.Transfer == "smpte2084" }

func (v videoInfo) interlaced() bool {
	switch v.FieldOrder {
	case "tt", "bb", "tb", "bt":
		return true
	}
	return false
}

func (v videoInfo) quarterTurn() bool {
	r := ((v.Rotation % 360) + 360) % 360
	return r == 90 || r == 270
}

func (w *Worker) probeVideo(ctx context.Context, src string) (videoInfo, error) {
	out, err := w.Run(ctx, "ffprobe", "-v", "error", ffmpegInput[0], ffmpegInput[1], ffmpegInput[2], ffmpegInput[3],
		"-select_streams", "v:0", "-show_entries",
		"stream=codec_name,width,height,sample_aspect_ratio,avg_frame_rate,r_frame_rate,field_order,color_transfer:stream_side_data=rotation",
		"-of", "json", src)
	if err != nil {
		return videoInfo{}, err
	}
	return parseVideoInfo(out)
}

func parseVideoInfo(out []byte) (videoInfo, error) {
	var doc struct {
		Streams []struct {
			Codec    string `json:"codec_name"`
			Width    int    `json:"width"`
			Height   int    `json:"height"`
			SAR      string `json:"sample_aspect_ratio"`
			AvgRate  string `json:"avg_frame_rate"`
			RealRate string `json:"r_frame_rate"`
			Field    string `json:"field_order"`
			Transfer string `json:"color_transfer"`
			Side     []struct {
				Rotation *float64 `json:"rotation"`
			} `json:"side_data_list"`
		} `json:"streams"`
	}
	if err := json.Unmarshal(out, &doc); err != nil || len(doc.Streams) == 0 {
		return videoInfo{}, errors.New("no video stream")
	}
	s := doc.Streams[0]
	if s.Width <= 0 || s.Height <= 0 || s.Width > 16384 || s.Height > 16384 {
		return videoInfo{}, fmt.Errorf("implausible video size %dx%d", s.Width, s.Height)
	}
	v := videoInfo{Codec: s.Codec, Width: s.Width, Height: s.Height, SARNum: 1, SARDen: 1, FieldOrder: s.Field, Transfer: s.Transfer}
	if n, d, ok := ratio(s.SAR, ":"); ok && n > 0 && d > 0 && n <= 1000 && d <= 1000 {
		v.SARNum, v.SARDen = n, d
	}
	for _, rate := range []string{s.AvgRate, s.RealRate} {
		if n, d, ok := ratio(rate, "/"); ok && n > 0 && d > 0 {
			if f := float64(n) / float64(d); f > 0 && f <= 1000 {
				v.FPS = f
				break
			}
		}
	}
	for _, sd := range s.Side {
		if sd.Rotation != nil {
			v.Rotation = int(math.Round(*sd.Rotation))
		}
	}
	return v, nil
}

func ratio(s, sep string) (int, int, bool) {
	a, b, ok := strings.Cut(s, sep)
	if !ok {
		return 0, 0, false
	}
	n, err1 := strconv.Atoi(a)
	d, err2 := strconv.Atoi(b)
	return n, d, err1 == nil && err2 == nil
}

// outputSize is the size of a copy whose longest side is at most `side`: square pixels, never enlarged, even.
// coded is the size before the rotation (what the GPU scales to), shown the size after it.
func outputSize(v videoInfo, side int) (codedW, codedH, shownW, shownH int) {
	dw := float64(v.Width) * float64(v.SARNum) / float64(v.SARDen)
	dh := float64(v.Height)
	s := math.Min(1, float64(side)/math.Max(dw, dh))
	even := func(x float64) int { return max(2, 2*int(math.Round(x/2))) }
	codedW, codedH = even(dw*s), even(dh*s)
	if v.quarterTurn() {
		return codedW, codedH, codedH, codedW
	}
	return codedW, codedH, codedW, codedH
}

// gpuDecoders are the codecs this server's GPU decodes (vainfo, iHD driver on UHD Graphics 620: HEVC Main and
// Main10, H.264, MPEG-2, VC-1, VP9). Others decode in software and the GPU still encodes them: MJPEG too
// (cheap in software; the driver refused some camera files). A profile the GPU lacks (H.264 4:2:2) makes
// ffmpeg decode in software by itself; gpuInput then uploads those frames.
var gpuDecoders = map[string]bool{"hevc": true, "h264": true, "mpeg2video": true, "vc1": true, "wmv3": true, "vp9": true}

// gpuInput passes GPU frames through and uploads frames ffmpeg had to decode in software.
// The upload names VAAPI: with HDR the filter device is Vulkan, and an upload to it refuses VAAPI frames.
const gpuInput = "format=nv12|p010|vaapi,hwupload=derive_device=vaapi:extra_hw_frames=16,"

// convSpec describes one kind of output.
type convSpec struct {
	Side    int     // longest side, pixels
	Seconds float64 // 0: the whole video
	CRF     string  // libx264 quality
	Quality string  // h264_vaapi QVBR quality
	Bitrate string  // h264_vaapi target
	Maxrate string
	Bufsize string
	Audio   bool
	// WaitGPU: wait for the GPU when another conversion holds it (playback copies); otherwise convert in
	// software at once (hover previews, taken by thumbnail lanes that must not stall).
	WaitGPU bool
}

var (
	playSpec   = convSpec{Side: 1280, CRF: "23", Quality: "25", Bitrate: "3M", Maxrate: "5M", Bufsize: "10M", Audio: true, WaitGPU: true}
	motionSpec = convSpec{Side: MotionSide, Seconds: MotionSeconds, CRF: "28", Quality: "30", Bitrate: "1M", Maxrate: "1500k", Bufsize: "3M"}
)

// hdrToSDR maps HLG or PQ video to BT.709 SDR (Hable curve) in software, at the output size.
const hdrToSDR = ",zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv"

// gpuToneMap does the same on the GPU through Vulkan (libplacebo, BT.2390); NV12 is not a render target of
// this GPU's Vulkan driver, so it renders planar YUV and the frames return to VAAPI for the encoder.
const gpuToneMap = ",hwmap=derive_device=vulkan,libplacebo=tonemapping=auto:colorspace=bt709:color_primaries=bt709:color_trc=bt709:format=yuv420p" +
	",hwdownload,format=yuv420p,format=nv12,hwupload=derive_device=vaapi:extra_hw_frames=16"

// videoArgs builds the ffmpeg arguments of a conversion: in software when a is nil, otherwise on the GPU.
func videoArgs(v videoInfo, src, out string, s convSpec, a *Accel) []string {
	side := strconv.Itoa(s.Side)
	scale := "scale='min(" + side + ",iw)':'min(" + side + ",ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"
	fps := ""
	if v.FPS > 31 { // every later filter sees at most 30 frames a second
		fps = "fps=30,"
	}
	tone := ""
	if v.hdr() {
		tone = hdrToSDR
	}
	args := []string{"-nostdin", "-v", "error"}
	var vf string
	var enc []string
	if a == nil {
		// "-threads 2" before the input bounds the decoder (D-169).
		args = append(args, "-threads", "2")
		vf = fps + upright + scale + tone + ",format=yuv420p"
		enc = []string{"-c:v", "libx264", "-preset", "veryfast", "-crf", s.CRF, "-maxrate", s.Maxrate, "-bufsize", s.Bufsize,
			"-profile:v", "high", "-threads", "2"}
	} else {
		// Interlaced video (DV, DVD) is deinterlaced in software: bwdif keeps clearly more detail than the GPU's
		// deinterlacer (SSIM 0.990 against 0.914, D-170), and these SD sources are cheap to decode.
		gpuDecode := gpuDecoders[v.Codec] && !v.interlaced()
		vulkan := gpuDecode && v.hdr() && a.Vulkan
		args = append(args, "-init_hw_device", "vaapi=va:"+a.Device)
		if vulkan {
			args = append(args, "-init_hw_device", "vulkan=vk@va", "-filter_hw_device", "vk")
		} else {
			args = append(args, "-filter_hw_device", "va")
		}
		if gpuDecode {
			// Frames stay in GPU memory; the rotation is applied below (transpose_vaapi), not by ffmpeg, and the
			// source's rotation flag is cleared: players would otherwise turn the upright copy once more.
			args = append(args, "-hwaccel", "vaapi", "-hwaccel_device", "va", "-hwaccel_output_format", "vaapi",
				"-noautorotate", "-display_rotation", "0")
			cw, ch, _, _ := outputSize(v, s.Side)
			// The GPU filters' frame pools must outlast the encoder's frames in flight (else "Out of memory").
			vf = fps + gpuInput
			format := "nv12"
			if v.hdr() {
				format = "p010"
			}
			vf += fmt.Sprintf("scale_vaapi=w=%d:h=%d:format=%s:extra_hw_frames=16", cw, ch, format)
			switch {
			case vulkan:
				vf += gpuToneMap
			case v.hdr():
				vf += ",hwdownload,format=p010" + tone + ",format=nv12,hwupload=extra_hw_frames=16"
			}
			vf += transposeVAAPI(v.Rotation) + ",setsar=1"
		} else {
			args = append(args, "-threads", "2")
			vf = fps + upright + scale + tone + ",format=nv12,hwupload=extra_hw_frames=16"
		}
		enc = []string{"-c:v", "h264_vaapi", "-profile:v", "high", "-rc_mode", "QVBR", "-global_quality", s.Quality,
			"-b:v", s.Bitrate, "-maxrate", s.Maxrate, "-bufsize", s.Bufsize}
	}
	args = append(args, ffmpegInput[0], ffmpegInput[1], ffmpegInput[2], ffmpegInput[3], "-i", src)
	if s.Seconds > 0 {
		args = append(args, "-t", strconv.FormatFloat(s.Seconds, 'f', -1, 64))
	}
	args = append(args, "-map", "0:v:0")
	if s.Audio {
		args = append(args, "-map", "0:a:0?")
	} else {
		args = append(args, "-an")
	}
	args = append(args, "-sn", "-dn", "-map_metadata", "-1", "-fpsmax", "30", "-vf", vf)
	args = append(args, enc...)
	if s.Audio {
		args = append(args, "-c:a", "aac", "-b:a", "128k", "-ac", "2")
	}
	return append(args, "-movflags", "+faststart", "-progress", "pipe:1", "-stats_period", "5", "-nostats", "-y", out)
}

func transposeVAAPI(rotation int) string {
	switch ((rotation % 360) + 360) % 360 {
	case 90:
		return ",transpose_vaapi=dir=cclock:extra_hw_frames=16"
	case 270:
		return ",transpose_vaapi=dir=clock:extra_hw_frames=16"
	case 180:
		return ",transpose_vaapi=dir=reversal:extra_hw_frames=16"
	}
	return ""
}

// Accel is the GPU this worker may use, found by DetectAccel. Every failed GPU conversion is done again in
// software; after three failures in a row the GPU rests for gpuPause, then is tried again.
//
// One conversion uses the GPU at a time: it is busy at 70-90 % with one, and each 4K HEVC decode keeps about
// 0.5 GB of frames in GPU memory, which the kernel charges to the container (two at once were killed for
// memory in Production, D-170).
type Accel struct {
	Device   string
	Vulkan   bool
	offUntil atomic.Int64 // unix nanoseconds
	failures atomic.Int32
	once     sync.Once
	slot     chan struct{}
}

func (a *Accel) gpuSlot() chan struct{} {
	a.once.Do(func() { a.slot = make(chan struct{}, 1) })
	return a.slot
}

// take reserves the GPU: waiting for it when wait is set (a waiting conversion gets it next, before any
// conversion that only tries), otherwise only when it is free.
func (a *Accel) take(ctx context.Context, wait bool) bool {
	slot := a.gpuSlot()
	if !wait {
		select {
		case slot <- struct{}{}:
			return true
		default:
			return false
		}
	}
	select {
	case slot <- struct{}{}:
		return true
	case <-ctx.Done():
		return false
	}
}

func (a *Accel) give() { <-a.gpuSlot() }

var gpuPause = 30 * time.Minute

func (a *Accel) usable() bool { return a != nil && time.Now().UnixNano() >= a.offUntil.Load() }

// record notes a GPU conversion's outcome; true when this failure starts a pause.
func (a *Accel) record(ok bool) bool {
	if ok {
		a.failures.Store(0)
		return false
	}
	if a.failures.Add(1) >= 3 {
		a.failures.Store(0)
		a.offUntil.Store(time.Now().Add(gpuPause).UnixNano())
		return true
	}
	return false
}

// Suffix marks the worker version with what the GPU does (Administration, workers-check).
func (a *Accel) Suffix() string {
	switch {
	case !a.usable():
		return ""
	case a.Vulkan:
		return "+vaapi+vk"
	}
	return "+vaapi"
}

// DetectAccel tries the render node with a real (tiny, synthetic) GPU encode; nil when it is missing,
// not permitted, or the driver does not work. Vulkan is probed the same way (HDR tone mapping).
func DetectAccel(ctx context.Context, run Runner, device string, log *slog.Logger) *Accel {
	if device == "" {
		return nil
	}
	if fi, err := os.Stat(device); err != nil || fi.Mode()&os.ModeCharDevice == 0 {
		log.Info("gpu_absent", "device", device)
		return nil
	}
	ctx, cancel := context.WithTimeout(ctx, time.Minute)
	defer cancel()
	probe := []string{"-nostdin", "-v", "error", "-init_hw_device", "vaapi=va:" + device}
	if _, err := run(ctx, "ffmpeg", append(probe, "-filter_hw_device", "va", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30:d=0.3",
		"-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-f", "null", "-")...); err != nil {
		log.Warn("gpu_unusable", "device", device, "error", err.Error())
		return nil
	}
	a := &Accel{Device: device}
	if _, err := run(ctx, "ffmpeg", append(probe, "-init_hw_device", "vulkan=vk@va", "-filter_hw_device", "vk", "-f", "lavfi",
		"-i", "testsrc2=s=320x240:r=30:d=0.3", "-vf", "format=yuv420p,hwupload,libplacebo=format=yuv420p,hwdownload,format=yuv420p",
		"-f", "null", "-")...); err == nil {
		a.Vulkan = true
	} else {
		log.Info("gpu_vulkan_unusable", "error", err.Error()) // HDR video is then tone-mapped in software
	}
	log.Info("gpu_ready", "device", device, "vulkan", a.Vulkan)
	return a
}

// ProgressRunner runs a tool that writes ffmpeg's "-progress" report to its standard output and calls
// progress with each new output position in seconds (replaced in tests).
type ProgressRunner func(ctx context.Context, progress func(seconds float64), name string, args ...string) error

func ExecProgress(ctx context.Context, progress func(seconds float64), name string, args ...string) error {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error { return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) }
	cmd.WaitDelay = 5 * time.Second
	var errb bytes.Buffer
	cmd.Stderr = &capped{buf: &errb, max: 4096}
	out, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	if err := cmd.Start(); err != nil {
		return err
	}
	sc := bufio.NewScanner(out)
	for sc.Scan() {
		if v, ok := strings.CutPrefix(sc.Text(), "out_time_us="); ok {
			if us, err := strconv.ParseInt(v, 10, 64); err == nil && us >= 0 {
				progress(float64(us) / 1e6)
			}
		}
	}
	if err := cmd.Wait(); err != nil {
		return fmt.Errorf("%s: %w: %s", filepath.Base(name), err, toolError(errb.String()))
	}
	return nil
}

// toolError is the first line of a tool's error output that is not a driver warning (Mesa prints its own
// warnings to the same stream), cut to 200 bytes.
func toolError(stderr string) string {
	for _, line := range strings.Split(stderr, "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.Contains(line, "MESA") || strings.Contains(line, "FINISHME") {
			continue
		}
		if len(line) > 200 {
			line = line[:200]
		}
		return line
	}
	return ""
}

// capped keeps the first max bytes of a stream (an ffmpeg error loop cannot fill the worker's memory).
type capped struct {
	buf *bytes.Buffer
	max int
}

func (c *capped) Write(p []byte) (int, error) {
	if room := c.max - c.buf.Len(); room > 0 {
		c.buf.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}

var (
	errStalled = errors.New("conversion stalled")
	errTooSlow = errors.New("conversion too slow")
)

// Watchdog timings (variables for tests).
var (
	stallLimit     = 5 * time.Minute  // no progress for this long: the tool hangs
	warmup         = 3 * time.Minute  // before this, no projection (start-up, first GOPs)
	heartbeatEvery = 2 * time.Minute  // lease extension while progressing (Core lease: 15 min)
	watchTick      = 10 * time.Second // how often the watchdog looks
)

// conversionCap is the longest a conversion may take: 10 minutes plus a time per second of output that grows
// with the pixels decoded per second (resolution x frame rate, relative to 1080p30) and with HDR tone mapping,
// in software also with HEVC/VP9/AV1 decoding. Measured on the i5-8365U (D-170) with both thumbnail lanes
// decoding 4K the whole time: in software 1080p30 H.264 0.58x real time, 4K60 HDR HEVC 0.07x; on the GPU, whose
// tone-mapping hand-off, audio and muxing still need the CPU, 1080p30 0.24x, 1080p30 HDR 0.41x, 4K60 HDR 0.30x.
// The GPU gets at least 6 s per second of video (small videos are bound by those CPU steps). The caps leave a
// margin of 1.4x or more over the slowest measured speed; a conversion projected beyond its cap stops early.
func conversionCap(v videoInfo, seconds float64, gpu bool) time.Duration {
	fps := v.FPS
	if fps <= 0 {
		fps = 30
	}
	pixels := float64(v.Width*v.Height) * math.Min(fps, 60) / (1920 * 1080 * 30)
	pixels = math.Max(pixels, 0.25)
	perSecond := math.Max(6, 1.5*pixels)
	if !gpu {
		perSecond = 4 * pixels
		switch v.Codec {
		case "hevc", "vp9", "av1":
			perSecond *= 1.5
		}
	}
	if v.hdr() {
		perSecond *= 1.5
	}
	limit := 10*time.Minute + time.Duration(seconds*perSecond*float64(time.Second))
	return min(limit, 12*time.Hour)
}

// convert runs one ffmpeg conversion under the watchdog: it stops a conversion that makes no progress for
// stallLimit, one projected to need more than its cap, and one past its cap; while the conversion
// progresses it keeps the job's lease in Core.
func (w *Worker) convert(ctx context.Context, job Job, seconds float64, limit time.Duration, args []string) error {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	start := time.Now()
	var mu sync.Mutex
	pos, last := 0.0, start
	progress := func(s float64) {
		mu.Lock()
		if s > pos {
			pos, last = s, time.Now()
		}
		mu.Unlock()
	}
	done := make(chan struct{})
	watched := make(chan struct{})
	go func() {
		defer close(watched)
		t := time.NewTicker(watchTick)
		defer t.Stop()
		beat := start
		for {
			select {
			case <-done:
				return
			case <-t.C:
			}
			mu.Lock()
			p, l := pos, last
			mu.Unlock()
			now := time.Now()
			elapsed := now.Sub(start)
			switch {
			case now.Sub(l) > stallLimit:
				cancel(fmt.Errorf("%w: no progress for %s at %.0f s", errStalled, now.Sub(l).Round(time.Second), p))
				return
			case elapsed > limit:
				cancel(fmt.Errorf("%w: %.0f of %.0f s after %s", errTooSlow, p, seconds, limit.Round(time.Second)))
				return
			case elapsed > warmup && p > 0 && seconds > 0:
				if projected := time.Duration(float64(elapsed) * seconds / p); projected > limit {
					cancel(fmt.Errorf("%w: %.0f of %.0f s in %s, projected %s over %s", errTooSlow, p, seconds,
						elapsed.Round(time.Second), projected.Round(time.Minute), limit.Round(time.Minute)))
					return
				}
			}
			if l.After(beat) && now.Sub(beat) >= heartbeatEvery {
				beat = now
				w.extend(ctx, job)
			}
		}
	}()
	runner := w.Progress
	if runner == nil {
		runner = ExecProgress
	}
	err := runner(ctx, progress, "ffmpeg", args...)
	close(done)
	<-watched
	if cause := context.Cause(ctx); cause != nil && (errors.Is(cause, errStalled) || errors.Is(cause, errTooSlow)) {
		return cause
	}
	return err
}

// extend keeps a running conversion's lease in Core (contract 8); a failed call only shortens the lease.
func (w *Worker) extend(ctx context.Context, job Job) {
	if w.Core == nil {
		return
	}
	if err := w.Core.Call(ctx, "internal/media/extend", map[string]any{"job": job.ID, "task": job.Task}, nil); err != nil {
		w.Log.Warn("extend_failed", "job", job.ID, "error", err.Error())
	}
}

// transcode writes out from src as spec describes: on the GPU when it is usable, and in software when it
// is not or the GPU conversion fails (same attempt). A conversion too slow on the GPU is not retried in
// software, which would be slower still.
func (w *Worker) transcode(ctx context.Context, job Job, src, out string, spec convSpec) error {
	v, err := w.probeVideo(ctx, src)
	if err != nil {
		return err
	}
	seconds := job.Duration
	if spec.Seconds > 0 && (seconds <= 0 || seconds > spec.Seconds) {
		seconds = spec.Seconds
	}
	run := func(a *Accel) error {
		_ = os.Remove(out)
		return w.convert(ctx, job, seconds, conversionCap(v, seconds, a != nil), videoArgs(v, src, out, spec, a))
	}
	a := w.Accel
	if !a.usable() {
		return run(nil)
	}
	if !a.take(ctx, spec.WaitGPU) {
		if err := ctx.Err(); err != nil {
			return err
		}
		return run(nil) // the GPU is busy: this short conversion is not worth waiting for
	}
	err = run(a)
	a.give() // the software retry below does not hold the GPU
	if err == nil {
		a.record(true)
		return nil
	}
	if ctx.Err() != nil || errors.Is(err, errTooSlow) {
		return err
	}
	if a.record(false) {
		w.Log.Error("gpu_paused", "after", "3 failed conversions in a row", "for", gpuPause.String())
	}
	w.Log.Warn("gpu_fallback", "job", job.ID, "task", job.Task, "codec", v.Codec, "error", err.Error())
	return run(nil)
}
