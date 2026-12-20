package media

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"os"
	"strconv"
	"strings"
	"time"
)

// metaTags are the embedded tags read for comparing copies of a picture (capture settings, software,
// encoding). Location and capture time come from the derive task; nothing here identifies the server.
var metaTags = []string{
	"-Make", "-Model", "-LensModel", "-FNumber", "-ExposureTime", "-ISO", "-FocalLength",
	"-FocalLengthIn35mmFormat", "-Flash", "-Software", "-HistorySoftwareAgent", "-CreatorTool",
	"-CreateDate", "-ModifyDate", "-DateTimeOriginal", "-OffsetTimeOriginal", "-ColorSpace",
	"-ProfileDescription", "-BitsPerSample", "-JPEGQualityEstimate", "-Rating", "-ImageDescription",
	"-Orientation", "-FileType", "-MIMEType", "-GPSAltitude", "-Compression", "-ContentIdentifier",
}

// metaKeys maps exiftool's tag names to the keys Core stores (Core keeps only these).
var metaKeys = map[string]string{
	"Make": "make", "Model": "model", "LensModel": "lens", "FNumber": "f_number", "ExposureTime": "exposure",
	"ISO": "iso", "FocalLength": "focal_length", "FocalLengthIn35mmFormat": "focal_length_35mm",
	"Flash": "flash", "Software": "software", "HistorySoftwareAgent": "history_software", "CreatorTool": "creator_tool",
	"CreateDate": "create_date", "ModifyDate": "modify_date", "DateTimeOriginal": "date_original",
	"OffsetTimeOriginal": "offset", "ColorSpace": "color_space", "ProfileDescription": "color_profile",
	"BitsPerSample": "bit_depth", "JPEGQualityEstimate": "jpeg_quality", "Rating": "rating",
	"ImageDescription": "description", "Orientation": "orientation", "FileType": "file_type",
	"MIMEType": "mime_type", "GPSAltitude": "altitude", "Compression": "compression",
	"ContentIdentifier": "live_id",
}

// Meta reads the full metadata of an original (exiftool for every file, ffprobe for the streams of a
// video). It writes nothing: the result goes to Core with the report.
func (w *Worker) Meta(ctx context.Context, job Job) (map[string]any, error) {
	src, err := w.Objects.Resolve(job.Key, job.Path)
	if err != nil {
		return nil, err
	}
	if _, err := os.Stat(src); err != nil {
		return nil, fmt.Errorf("object missing: %w", err)
	}
	kind, err := Sniff(src)
	if err != nil || (kind != "image" && kind != "video") {
		return nil, errUnsupported
	}
	ctx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()
	out := map[string]any{}
	args := append([]string{"-json", "-n", "-q", "-q", "-api", "largefilesupport=1"}, metaTags...)
	if raw, err := w.Run(ctx, "exiftool", append(args, src)...); err == nil {
		var tags []map[string]any
		if json.Unmarshal(raw, &tags) == nil && len(tags) > 0 {
			ParseMeta(tags[0], out)
		}
	}
	if kind == "video" {
		raw, err := w.Run(ctx, "ffprobe", "-v", "error", ffmpegInput[0], ffmpegInput[1], ffmpegInput[2], ffmpegInput[3],
			"-show_entries", "format=format_name,bit_rate,duration:format_tags:stream=codec_type,codec_name,profile,width,height,avg_frame_rate,bit_rate,channels,pix_fmt",
			"-of", "json", src)
		if err == nil {
			ParseProbe(raw, out)
		}
	}
	return out, nil
}

// ParseMeta keeps the known tags, as short strings or finite numbers.
func ParseMeta(t map[string]any, out map[string]any) {
	for tag, key := range metaKeys {
		v, ok := t[tag]
		if !ok || v == nil {
			continue
		}
		switch x := v.(type) {
		case float64:
			if !math.IsNaN(x) && !math.IsInf(x, 0) {
				out[key] = x
			}
		case string:
			if s := strings.TrimSpace(x); s != "" && s != "0000:00:00 00:00:00" {
				if len(s) > 200 {
					s = s[:200]
				}
				out[key] = s
			}
		default:
			s := strings.TrimSpace(fmt.Sprint(x))
			if s != "" && len(s) <= 200 {
				out[key] = s
			}
		}
	}
}

// SignalsVersion is reported with every probed video (contract 9), so Core can tell a video whose container
// carries no marks from one read by an older worker.
const SignalsVersion = 1

// videoMarks derives coarse, privacy-safe source marks from a video's container tags for the Lens
// classifier: which kind of device or tool wrote the file, never the tag values themselves (comments,
// coordinates, serial numbers and titles stay out of the report).
func videoMarks(tags map[string]string) []string {
	get := func(k string) string { return strings.TrimSpace(tags[strings.ToLower(k)]) }
	marks := []string{}
	add := func(ok bool, m string) {
		if ok {
			marks = append(marks, m)
		}
	}
	enc, comment := strings.ToLower(get("encoder")), strings.ToLower(get("comment")+" "+get("description"))
	brands := strings.ToLower(get("major_brand") + " " + get("compatible_brands"))
	add(get("com.apple.quicktime.make") != "" || get("com.apple.quicktime.model") != "", "apple_cam")
	add(get("com.android.version") != "" || get("com.android.manufacturer") != "", "android_cam")
	add(get("location") != "" || get("com.apple.quicktime.location.iso6709") != "" || get("location-eng") != "", "gps")
	add(strings.Contains(enc, "dji") || strings.Contains(strings.ToLower(get("com.apple.quicktime.make")), "dji"), "dji")
	add(strings.HasPrefix(comment, "vid:") || strings.Contains(comment, " vid:"), "tiktok_id")
	add(strings.Contains(comment, "teeditor") || strings.Contains(enc, "teeditor") || get("aigc_info") != "", "bytedance")
	add(strings.Contains(enc, "google") || strings.Contains(comment, "youtube"), "youtube")
	add(strings.Contains(comment, "snapchat") || strings.Contains(enc, "snap"), "snap")
	add(strings.HasPrefix(enc, "lavf"), "lavf")
	add(strings.Contains(brands, "dash") || strings.HasPrefix(brands, "iso5") || strings.HasPrefix(brands, "iso6"), "streaming")
	return marks
}

// ParseProbe adds a video's container, codecs, frame rate and bit rates from ffprobe's JSON, and the source
// marks of its container tags (videoMarks).
func ParseProbe(raw []byte, out map[string]any) {
	var p struct {
		Format struct {
			Name    string            `json:"format_name"`
			BitRate string            `json:"bit_rate"`
			Tags    map[string]string `json:"tags"`
		} `json:"format"`
		Streams []struct {
			Type     string `json:"codec_type"`
			Codec    string `json:"codec_name"`
			Profile  string `json:"profile"`
			Width    int    `json:"width"`
			Height   int    `json:"height"`
			Rate     string `json:"avg_frame_rate"`
			BitRate  string `json:"bit_rate"`
			Channels int    `json:"channels"`
			PixFmt   string `json:"pix_fmt"`
		} `json:"streams"`
	}
	if json.Unmarshal(raw, &p) != nil {
		return
	}
	tags := make(map[string]string, len(p.Format.Tags))
	for k, v := range p.Format.Tags {
		tags[strings.ToLower(k)] = v
	}
	out["signals"] = SignalsVersion
	if marks := videoMarks(tags); len(marks) > 0 {
		out["video_marks"] = strings.Join(marks, ",")
	}
	if enc := strings.TrimSpace(tags["encoder"]); enc != "" && len(enc) <= 64 {
		out["encoder"] = enc // an application or library name (for example "Lavf60.16.100")
	}
	if p.Format.Name != "" {
		out["container"] = p.Format.Name
	}
	if br, err := strconv.ParseFloat(p.Format.BitRate, 64); err == nil && br > 0 {
		out["bit_rate"] = br
	}
	video, audio := false, false
	for _, st := range p.Streams {
		switch {
		case st.Type == "video" && !video && st.Codec != "mjpeg" && st.Codec != "png":
			video = true
			out["video_codec"] = st.Codec
			if st.Profile != "" && st.Profile != "unknown" {
				out["video_profile"] = st.Profile
			}
			if st.PixFmt != "" {
				out["pixel_format"] = st.PixFmt
			}
			if st.Width > 0 && st.Height > 0 {
				out["video_width"], out["video_height"] = st.Width, st.Height
			}
			if n, d, ok := strings.Cut(st.Rate, "/"); ok {
				num, e1 := strconv.ParseFloat(n, 64)
				den, e2 := strconv.ParseFloat(d, 64)
				if e1 == nil && e2 == nil && den > 0 && num > 0 {
					out["frame_rate"] = math.Round(num/den*100) / 100
				}
			}
			if br, err := strconv.ParseFloat(st.BitRate, 64); err == nil && br > 0 {
				out["video_bit_rate"] = br
			}
		case st.Type == "audio" && !audio:
			audio = true
			out["audio_codec"] = st.Codec
			if st.Channels > 0 {
				out["audio_channels"] = st.Channels
			}
		}
	}
}
