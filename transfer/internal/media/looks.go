package media

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"cloudy/transfer/internal/objects"
)

// Where a video comes from (task "looks", contract 14): how its file was written, and a few of its frames for the OCR
// worker. Applications leave a recognisable way of writing a file (container brands, track handlers, encoder, codec
// profile, audio) even when they remove every tag; Core compares it with what it knows. Only these technical values
// and coarse marks are reported, never the value of a comment, a title or a place. The frames go where Smart Scan's
// pages go (derived/.scanpages/<job>/) and are removed like them within the hour. The original is only read, and only
// around the frames that are taken.

const (
	lookFrames = 3
	lookPixels = 960 // long side: small text stays readable, and the OCR worker reads it in one piece
)

// Look is how a video file was written.
type Look struct {
	Brands   string  `json:"brands"`  // major brand, minor version and compatible brands
	Handler  string  `json:"handler"` // name of the video track's handler, digits removed
	Encoder  string  `json:"encoder"` // application or library, digits removed
	Video    string  `json:"video"`   // codec and profile
	Audio    string  `json:"audio"`   // codec, profile, sample rate and channels
	Dated    bool    `json:"dated"`   // the container says when it was made
	Width    int     `json:"width"`
	Height   int     `json:"height"`
	Rate     float64 `json:"rate"`
	VideoBit float64 `json:"video_bit_rate"`
	AudioBit float64 `json:"audio_bit_rate"`
	Marks    string  `json:"marks"`
}

var (
	lookDigits = regexp.MustCompile(`[0-9][0-9.]*`)
	lookPlain  = regexp.MustCompile(`[^A-Za-z0-9 ._-]`)
)

func plain(s string, digits bool) string {
	s = lookPlain.ReplaceAllString(s, "")
	if !digits {
		s = lookDigits.ReplaceAllString(s, "")
	}
	if s = strings.Join(strings.Fields(s), " "); len(s) > 40 {
		s = s[:40]
	}
	return s
}

// Looks reads the headers of a stored video and publishes up to lookFrames pictures of it.
func (w *Worker) Looks(ctx context.Context, job Job) (*Look, int, error) {
	if !jobID.MatchString(job.ID) {
		return nil, 0, errUnsupported
	}
	src, err := w.Objects.Resolve(job.Key, job.Path)
	if err != nil {
		return nil, 0, err
	}
	if _, err := os.Stat(src); err != nil {
		return nil, 0, fmt.Errorf("object missing: %w", err)
	}
	if kind, err := Sniff(src); err != nil || kind != "video" {
		return nil, 0, errUnsupported
	}
	ctx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()
	raw, err := w.Run(ctx, "ffprobe", "-v", "error", ffmpegInput[0], ffmpegInput[1], ffmpegInput[2], ffmpegInput[3],
		"-show_entries", "format=duration:format_tags:stream=codec_type,codec_name,profile,width,height,avg_frame_rate,bit_rate,sample_rate,channels:stream_tags=handler_name",
		"-of", "json", src)
	if err != nil {
		return nil, 0, errUnsupported
	}
	look, duration := ParseLook(raw)
	if look == nil {
		return nil, 0, errUnsupported
	}
	rendered, err := w.lookFrames(ctx, job, src, duration)
	if err != nil {
		return nil, 0, err
	}
	return look, rendered, nil
}

// LookTimes are the moments looked at: early, late in the video, and just before its end, where applications add their
// logo and the author's name.
func LookTimes(duration float64) []float64 {
	switch {
	case duration <= 0:
		return []float64{0}
	case duration < 2:
		return []float64{duration * 0.4}
	}
	return []float64{duration * 0.12, duration * 0.6, duration - 0.6}
}

func (w *Worker) lookFrames(ctx context.Context, job Job, src string, duration float64) (int, error) {
	area := filepath.Join(w.Root, "derived", ".scanpages")
	sweepPages(area, time.Now().Add(-pagesKeep))
	work := filepath.Join(w.Root, "derived", ".work", job.ID+"-looks")
	_ = os.RemoveAll(work)
	if err := os.MkdirAll(work, 0o700); err != nil {
		return 0, err
	}
	defer os.RemoveAll(work)
	info, _ := w.probeVideo(ctx, src)
	filter := upright + fmt.Sprintf("scale='min(%d,iw)':'min(%d,ih)':force_original_aspect_ratio=decrease", lookPixels, lookPixels)
	if info.hdr() {
		filter += hdrToSDR + ",format=yuv420p"
	}
	n := 0
	for _, at := range LookTimes(duration) {
		out := filepath.Join(work, fmt.Sprintf("page-%d.png", n+1))
		_, err := w.Run(ctx, "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", ffmpegInput[0], ffmpegInput[1],
			ffmpegInput[2], ffmpegInput[3], "-ss", fmt.Sprintf("%.2f", at), "-i", src, "-frames:v", "1", "-an", "-sn", "-dn",
			"-vf", filter, "-y", out)
		if ctx.Err() != nil {
			return 0, ctx.Err()
		}
		if fi, statErr := os.Stat(out); err != nil || statErr != nil || fi.Size() == 0 {
			_ = os.Remove(out) // a track that ends early, a damaged part: the other frames are enough
			continue
		}
		n++
	}
	if n == 0 {
		return 0, nil // the headers alone are still worth reporting
	}
	final := filepath.Join(w.Root, "derived", PagesDir(job.ID))
	_ = os.RemoveAll(final)
	if err := os.MkdirAll(final, 0o750); err != nil {
		return 0, err
	}
	for i := 1; i <= n; i++ {
		name := fmt.Sprintf("page-%d.png", i)
		if err := os.Rename(filepath.Join(work, name), filepath.Join(final, name)); err != nil {
			_ = os.RemoveAll(final)
			return 0, err
		}
	}
	_ = objects.SyncDir(final)
	return n, nil
}

// ParseLook reads ffprobe's JSON.
func ParseLook(raw []byte) (*Look, float64) {
	var p struct {
		Format struct {
			Duration string            `json:"duration"`
			Tags     map[string]string `json:"tags"`
		} `json:"format"`
		Streams []struct {
			Type     string            `json:"codec_type"`
			Codec    string            `json:"codec_name"`
			Profile  string            `json:"profile"`
			Width    int               `json:"width"`
			Height   int               `json:"height"`
			Rate     string            `json:"avg_frame_rate"`
			BitRate  string            `json:"bit_rate"`
			Sample   string            `json:"sample_rate"`
			Channels int               `json:"channels"`
			Tags     map[string]string `json:"tags"`
		} `json:"streams"`
	}
	if json.Unmarshal(raw, &p) != nil {
		return nil, 0
	}
	tags := make(map[string]string, len(p.Format.Tags))
	said := ""
	for k, v := range p.Format.Tags {
		tags[strings.ToLower(k)] = v
		said += " " + strings.ToLower(k+" "+v)
	}
	number := func(s string) float64 {
		v, err := strconv.ParseFloat(s, 64)
		if err != nil || math.IsNaN(v) || math.IsInf(v, 0) || v < 0 {
			return 0
		}
		return v
	}
	l := &Look{
		Brands:  plain(tags["major_brand"]+"."+tags["minor_version"]+"."+tags["compatible_brands"], true),
		Encoder: plain(tags["encoder"], false),
		Dated:   tags["creation_time"] != "",
	}
	marks := videoMarks(tags)
	for _, app := range []string{"instagram", "whatsapp"} {
		if strings.Contains(said, app) {
			marks = append(marks, app)
		}
	}
	l.Marks = strings.Join(marks, ",")
	video, audio := false, false
	for _, st := range p.Streams {
		switch {
		case st.Type == "video" && !video && st.Codec != "png":
			video = true
			l.Handler, l.Video = plain(st.Tags["handler_name"], false), plain(st.Codec+" "+st.Profile, true)
			l.Width, l.Height, l.VideoBit = st.Width, st.Height, number(st.BitRate)
			if n, d, ok := strings.Cut(st.Rate, "/"); ok && number(d) > 0 {
				l.Rate = math.Round(number(n)/number(d)*100) / 100
			}
		case st.Type == "audio" && !audio:
			audio = true
			l.Audio = plain(fmt.Sprintf("%s %s %s %d", st.Codec, st.Profile, st.Sample, st.Channels), true)
			l.AudioBit = number(st.BitRate)
		}
	}
	if !video {
		return nil, 0
	}
	return l, number(p.Format.Duration)
}
