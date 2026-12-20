// cloudy-transfer: resumable uploads (tus 1.0 via tusd), protected downloads and object storage
// maintenance for Cloudy. Subcommands: serve (default), health, keygen, diagnose, version.
package main

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"cloudy/transfer/internal/guard"
	"cloudy/transfer/internal/service"
)

func main() {
	cmd := "serve"
	if len(os.Args) > 1 {
		cmd = os.Args[1]
	}
	switch cmd {
	case "serve":
		os.Exit(serve())
	case "health":
		os.Exit(health())
	case "keygen":
		os.Exit(keygen())
	case "diagnose":
		os.Exit(diagnose())
	case "scrub":
		os.Exit(scrub())
	case "migrate-derived":
		os.Exit(migrateDerived())
	case "version":
		fmt.Println(service.Version, service.TusdVersion)
	default:
		fmt.Fprintln(os.Stderr, "usage: cloudy-transfer [serve|health|keygen|diagnose|scrub|migrate-derived|version]")
		os.Exit(2)
	}
}

func serve() int {
	log := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	cfg, err := service.FromEnv()
	if err != nil {
		log.Error("config", "error", err.Error())
		return 1
	}
	svc, err := service.New(cfg, log)
	if err != nil {
		log.Error("init", "error", err.Error())
		return 1
	}
	// The service starts even when storage is unavailable: every storage operation then fails
	// closed and /internal/health reports the reason, instead of a restart loop.
	st := svc.Diagnostics()["storage"]
	log.Info("starting", "version", service.Version, "tusd", service.TusdVersion, "storage", st)

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	public := &http.Server{Addr: cfg.Listen, Handler: svc.Handler(), ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout: 120 * time.Second, MaxHeaderBytes: 64 << 10}
	internal := &http.Server{Addr: cfg.InternalListen, Handler: svc.InternalHandler(), ReadHeaderTimeout: 10 * time.Second}
	errs := make(chan error, 2)
	go func() { errs <- public.ListenAndServe() }()
	go func() { errs <- internal.ListenAndServe() }()
	go svc.Run(ctx)
	select {
	case <-ctx.Done():
	case err := <-errs:
		if !errors.Is(err, http.ErrServerClosed) {
			log.Error("listen", "error", err.Error())
			return 1
		}
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	_ = public.Shutdown(shutdown)
	_ = internal.Shutdown(shutdown)
	log.Info("stopped")
	return 0
}

func health() int {
	addr := os.Getenv("CLOUDY_INTERNAL_LISTEN")
	if addr == "" {
		addr = ":8081"
	}
	c := &http.Client{Timeout: 3 * time.Second}
	_, port, err := net.SplitHostPort(addr)
	if err != nil {
		return 1
	}
	resp, err := c.Get("http://127.0.0.1:" + port + "/internal/health")
	if err != nil {
		return 1
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return 1
	}
	return 0
}

// keygen prints fresh key material as JSON: the private ticket key (for Cloudy Core) and the
// secrets file for the transfer service.
func keygen() int {
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		return 1
	}
	secret := func() string {
		b := make([]byte, 32)
		_, _ = rand.Read(b)
		return base64.StdEncoding.EncodeToString(b)
	}
	out := map[string]any{
		"core": map[string]string{"ticket_private_key": base64.StdEncoding.EncodeToString(priv.Seed())},
		"transfer": service.Secrets{TicketPublicKey: base64.StdEncoding.EncodeToString(pub),
			ServiceSecret: secret(), SessionSecret: secret()},
	}
	_ = json.NewEncoder(os.Stdout).Encode(out)
	return 0
}

// diagnose prints the storage guard's verdict for the configured root (read-only, no secrets).
func diagnose() int {
	floor, _ := strconv.ParseUint(os.Getenv("CLOUDY_STORAGE_FLOOR_BYTES"), 10, 64)
	root := os.Getenv("CLOUDY_STORAGE_ROOT")
	if root == "" {
		root = "/storage"
	}
	g, err := guard.New(root, os.Getenv("CLOUDY_STORAGE_FS_UUID"), floor)
	if err == nil {
		g.ExpectStorageID(os.Getenv("CLOUDY_STORAGE_ID"))
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 2
	}
	st := g.Check()
	_ = json.NewEncoder(os.Stdout).Encode(st)
	if !st.Writable {
		return 1
	}
	return 0
}
