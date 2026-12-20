package media

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

// TestGPUSmoke converts real files with the worker's own code (probe, arguments, watchdog, GPU detection) and
// fails when a conversion is not done on the GPU (D-170). It runs only inside the media image with the
// render node: CLOUDY_GPU_SMOKE names a file of "label path" lines, CLOUDY_GPU_SMOKE_OUT a scratch directory.
// The sources are only read; the copies are removed after their check.
func TestGPUSmoke(t *testing.T) {
	list, scratch := os.Getenv("CLOUDY_GPU_SMOKE"), os.Getenv("CLOUDY_GPU_SMOKE_OUT")
	if list == "" || scratch == "" {
		t.Skip("CLOUDY_GPU_SMOKE and CLOUDY_GPU_SMOKE_OUT not set")
	}
	var logs bytes.Buffer
	log := slog.New(slog.NewJSONHandler(io.MultiWriter(&logs, os.Stderr), nil))
	ctx := context.Background()
	accel := DetectAccel(ctx, ExecRunner, "/dev/dri/renderD128", log)
	if accel == nil || !accel.Vulkan {
		t.Fatal("the GPU with Vulkan is required")
	}
	w := &Worker{Log: log, Run: ExecRunner, Accel: accel}
	type item struct{ label, src string }
	var items []item
	f, err := os.Open(list)
	if err != nil {
		t.Fatal(err)
	}
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		if label, src, ok := strings.Cut(strings.TrimSpace(sc.Text()), " "); ok {
			items = append(items, item{label, src})
		}
	}
	f.Close()
	// CLOUDY_GPU_SMOKE_LANES=3 runs as Production does: the playback lane makes copies and hover previews on the
	// GPU while the two thumbnail lanes decode the same videos on the CPU (video thumbnails) the whole time.
	lanes, _ := strconv.Atoi(os.Getenv("CLOUDY_GPU_SMOKE_LANES"))
	lanes = max(lanes, 1)
	var mu sync.Mutex
	convert := func(lane int, it item, task string, spec convSpec) {
		seconds := mediaSeconds(t, it.src)
		out := filepath.Join(scratch, fmt.Sprintf("%s.%s.%d.mp4", it.label, task, lane))
		busy0, cpu0, t0 := rc6(), childCPU(), time.Now()
		err := w.transcode(ctx, Job{ID: it.label, Task: task, Duration: seconds}, it.src, out, spec)
		wall := time.Since(t0).Seconds()
		busy := 0.0
		if r := rc6(); r >= 0 && busy0 >= 0 {
			busy = max(0, 100-100*float64(r-busy0)/(wall*1000))
		}
		converted := seconds
		if spec.Seconds > 0 {
			converted = min(seconds, spec.Seconds)
		}
		defer os.Remove(out)
		if err != nil {
			t.Errorf("%s %s: %v", it.label, task, err)
			return
		}
		facts := outputFacts(t, out)
		onGPU := facts["encoder_x264"] == "false"
		if !onGPU {
			t.Errorf("%s %s: not encoded on the GPU", it.label, task)
		}
		if facts["color_transfer"] == "arib-std-b67" || facts["color_transfer"] == "smpte2084" || facts["rotation"] != "" {
			t.Errorf("%s %s: %v", it.label, task, facts)
		}
		mu.Lock()
		defer mu.Unlock()
		where := "gpu"
		if !onGPU {
			where = "software"
		}
		t.Logf("lane%d %-14s %-6s %-8s wall=%6.1fs speed=%5.2fx cpu=%6.1fs gpu_busy=%3.0f%% size=%.1fMiB %sx%s %s fps=%s",
			lane, it.label, task, where, wall, converted/wall, childCPU()-cpu0, busy, float64(fileSize(out))/(1<<20),
			facts["width"], facts["height"], facts["color_transfer"], facts["avg_frame_rate"])
	}
	done := make(chan struct{})
	var wg sync.WaitGroup
	// Unreclaimable memory: processes plus GPU frames (shmem), sampled; the cgroup's peak also counts cache.
	var hard, hardShmem int64
	sampled := make(chan struct{})
	go func() {
		defer close(sampled)
		tick := time.NewTicker(200 * time.Millisecond)
		defer tick.Stop()
		for {
			if anon, shmem := cgroupMemory(); anon+shmem > hard {
				hard, hardShmem = anon+shmem, shmem
			}
			select {
			case <-done:
				return
			case <-tick.C:
			}
		}
	}()
	posters := make([]int, lanes)
	for lane := 1; lane < lanes; lane++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for n := 0; ; n++ {
				select {
				case <-done:
					return
				default:
				}
				it := items[(n+lane)%len(items)]
				dst := filepath.Join(scratch, fmt.Sprintf("poster.%d.webp", lane))
				if err := w.poster(ctx, it.src, dst, 1, false); err != nil {
					t.Errorf("thumbnail lane %d, %s: %v", lane, it.label, err)
				}
				_ = os.Remove(dst)
				posters[lane]++
			}
		}()
	}
	for _, it := range items {
		convert(0, it, "play", playSpec)
		convert(0, it, "motion", motionSpec)
	}
	close(done)
	wg.Wait()
	<-sampled
	t.Logf("processes and GPU frames at most %d MiB (GPU frames %d MiB then)", hard>>20, hardShmem>>20)
	if lanes > 1 {
		t.Logf("thumbnail lanes made %v video thumbnails meanwhile", posters[1:])
	}
	if n := strings.Count(logs.String(), `"msg":"gpu_fallback"`); n > 0 {
		t.Errorf("%d conversions fell back to software after a GPU failure", n)
	}
	// The container's memory, GPU frames included (cgroup v2 inside the container).
	if b, err := os.ReadFile("/sys/fs/cgroup/memory.peak"); err == nil {
		peak, _ := strconv.ParseInt(strings.TrimSpace(string(b)), 10, 64)
		t.Logf("container memory peak %d MiB", peak>>20)
	}
	if b, err := os.ReadFile("/sys/fs/cgroup/memory.events"); err == nil {
		for _, line := range strings.Split(string(b), "\n") {
			if v, ok := strings.CutPrefix(line, "oom_kill "); ok && v != "0" {
				t.Errorf("processes killed for memory: %s", v)
			}
		}
	}
}

// cgroupMemory reads the container's anonymous and shared (GPU frame) memory in bytes.
func cgroupMemory() (anon, shmem int64) {
	b, err := os.ReadFile("/sys/fs/cgroup/memory.stat")
	if err != nil {
		return 0, 0
	}
	for _, line := range strings.Split(string(b), "\n") {
		k, v, _ := strings.Cut(line, " ")
		n, _ := strconv.ParseInt(v, 10, 64)
		switch k {
		case "anon":
			anon = n
		case "shmem":
			shmem = n
		}
	}
	return anon, shmem
}

func mediaSeconds(t *testing.T, src string) float64 {
	out, err := ExecRunner(context.Background(), "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", src)
	if err != nil {
		t.Fatal(err)
	}
	s, _ := strconv.ParseFloat(strings.TrimSpace(string(out)), 64)
	return s
}

func outputFacts(t *testing.T, path string) map[string]string {
	out, err := ExecRunner(context.Background(), "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
		"stream=width,height,profile,pix_fmt,color_transfer,avg_frame_rate:stream_side_data=rotation", "-of", "json", path)
	if err != nil {
		t.Fatal(err)
	}
	var probe struct {
		Streams []map[string]any `json:"streams"`
	}
	_ = json.Unmarshal(out, &probe)
	facts := map[string]string{}
	if len(probe.Streams) > 0 {
		for k, v := range probe.Streams[0] {
			if k == "side_data_list" {
				for _, sd := range v.([]any) {
					if r, ok := sd.(map[string]any)["rotation"]; ok && r.(float64) != 0 {
						facts["rotation"] = strconv.FormatFloat(r.(float64), 'f', 0, 64)
					}
				}
				continue
			}
			switch x := v.(type) {
			case string:
				facts[k] = x
			case float64:
				facts[k] = strconv.FormatFloat(x, 'f', -1, 64)
			}
		}
	}
	data, _ := os.ReadFile(path)
	facts["encoder_x264"] = strconv.FormatBool(bytes.Contains(data, []byte("x264 - core")))
	return facts
}

// rc6 is the GPU's idle time in milliseconds (-1 when the host does not show it).
func rc6() int64 {
	for _, p := range []string{"/sys/class/drm/card1/gt/gt0/rc6_residency_ms", "/sys/class/drm/card0/gt/gt0/rc6_residency_ms"} {
		if b, err := os.ReadFile(p); err == nil {
			v, _ := strconv.ParseInt(strings.TrimSpace(string(b)), 10, 64)
			return v
		}
	}
	return -1
}

func childCPU() float64 {
	var ru syscall.Rusage
	_ = syscall.Getrusage(syscall.RUSAGE_CHILDREN, &ru)
	return float64(ru.Utime.Sec+ru.Stime.Sec) + float64(ru.Utime.Usec+ru.Stime.Usec)/1e6
}

func fileSize(p string) int64 {
	if fi, err := os.Stat(p); err == nil {
		return fi.Size()
	}
	return 0
}
