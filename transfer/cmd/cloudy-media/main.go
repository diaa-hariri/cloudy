// cloudy-media: derived images and metadata for photos and videos (see internal/media).
// Subcommands: run (default), version.
package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"slices"
	"strings"
	"syscall"
	"time"

	"cloudy/transfer/internal/core"
	"cloudy/transfer/internal/guard"
	"cloudy/transfer/internal/media"
	"cloudy/transfer/internal/objects"
)

const version = "0.8.0"

func env(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "version" {
		if len(os.Args) > 2 && os.Args[2] == "--json" { // deployment readiness (cloudy.sh workers-check)
			out, _ := json.Marshal(map[string]any{"family": "media", "version": version, "contract": media.Contract, "tasks": media.Tasks})
			fmt.Println(string(out))
			return
		}
		fmt.Println("cloudy-media", version, "contract", media.Contract)
		return
	}
	log := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	// Only the service secret: this container cannot mint upload sessions or download links.
	var secrets struct {
		ServiceSecret string `json:"service_secret"`
	}
	data, err := os.ReadFile(env("CLOUDY_SECRETS_FILE", "/run/secrets/media"))
	if err == nil {
		err = json.Unmarshal(data, &secrets)
	}
	secret, err2 := base64.StdEncoding.DecodeString(secrets.ServiceSecret)
	if err != nil || err2 != nil || len(secret) < 32 {
		log.Error("config", "error", "secrets file missing or invalid")
		os.Exit(1)
	}
	root := env("CLOUDY_STORAGE_ROOT", "/storage")
	g, err := guard.New(root, os.Getenv("CLOUDY_STORAGE_FS_UUID"), 0)
	if err == nil {
		g.ExpectStorageID(os.Getenv("CLOUDY_STORAGE_ID"))
	}
	if err != nil {
		log.Error("config", "error", err.Error())
		os.Exit(1)
	}
	host, _ := os.Hostname()
	w := &media.Worker{
		Core:    core.New(env("CLOUDY_CORE_URL", "http://bench:8000"), env("CLOUDY_CORE_HOST", "cloudy.localhost"), secret),
		Guard:   g,
		Objects: objects.New(root),
		Root:    root,
		Name:    host,
		Log:     log,
		Run:     media.ExecRunner,
		Poll:    5 * time.Second,
		// Two thumbnail lanes: a photo's thumbnails use one core (HEIC decoding), so a second lane nearly
		// doubles how fast a large backup becomes visible within the worker's two CPUs (12 HEIC photos:
		// 23.4 s with one lane, 12.4 s with two, 27.9 s with three; N-037).
		Lanes:   strings.Split(env("CLOUDY_MEDIA_LANES", "derive,derive,play"), ","),
		Version: version,
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	// The GPU (render node only, D-170) serves the conversion lane; CLOUDY_MEDIA_HWACCEL=off keeps software.
	if slices.Contains(w.Lanes, "play") && env("CLOUDY_MEDIA_HWACCEL", "auto") != "off" {
		w.Accel = media.DetectAccel(ctx, media.ExecRunner, env("CLOUDY_MEDIA_RENDER_NODE", "/dev/dri/renderD128"), log)
		w.Version = version + w.Accel.Suffix()
	}
	log.Info("started", "version", w.Version, "contract", media.Contract)
	w.Loop(ctx)
	log.Info("stopped")
}
