package service

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strconv"
	"time"
)

type Config struct {
	Listen          string
	InternalListen  string
	StorageRoot     string
	FSUUID          string
	StorageID       string // optional: the installation's marker id (CLOUDY_STORAGE_ID)
	FloorBytes      uint64
	CoreURL         string
	CoreHost        string
	MaxUploadBytes  int64
	MaxStreams      int
	Environment     string
	RereadEvery     int64
	RereadMinBytes  int64
	PendingTimeout  time.Duration
	FinalizedKeep   time.Duration
	AbandonedAfter  time.Duration
	SweepInterval   time.Duration
	ReconcileEvery  time.Duration
	OrphanScanEvery time.Duration
	GCInterval      time.Duration
	VolumeInterval  time.Duration
	RevocationTTL   time.Duration
	NetworkTimeout  time.Duration

	TicketKey     ed25519.PublicKey
	ServiceSecret []byte
	SessionSecret []byte
}

// Secrets is the file written by `cloudy.sh setup` (state/transfer.json). The private ticket key
// stays with Cloudy Core.
type Secrets struct {
	TicketPublicKey string `json:"ticket_public_key"`
	ServiceSecret   string `json:"service_secret"`
	SessionSecret   string `json:"session_secret"`
}

func env(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

func envInt(key string, def int64) int64 {
	v, err := strconv.ParseInt(env(key, ""), 10, 64)
	if err != nil {
		return def
	}
	return v
}

func envDur(key string, def time.Duration) time.Duration {
	v, err := time.ParseDuration(env(key, ""))
	if err != nil {
		return def
	}
	return v
}

func FromEnv() (Config, error) {
	c := Config{
		Listen:          env("CLOUDY_LISTEN", ":8080"),
		InternalListen:  env("CLOUDY_INTERNAL_LISTEN", ":8081"),
		StorageRoot:     env("CLOUDY_STORAGE_ROOT", "/storage"),
		FSUUID:          os.Getenv("CLOUDY_STORAGE_FS_UUID"),
		StorageID:       os.Getenv("CLOUDY_STORAGE_ID"),
		FloorBytes:      uint64(envInt("CLOUDY_STORAGE_FLOOR_BYTES", 0)),
		CoreURL:         env("CLOUDY_CORE_URL", "http://bench:8000"),
		CoreHost:        env("CLOUDY_CORE_HOST", "cloudy.localhost"),
		MaxUploadBytes:  envInt("CLOUDY_MAX_UPLOAD_BYTES", 64<<30),
		MaxStreams:      int(envInt("CLOUDY_MAX_STREAMS", 8)),
		Environment:     env("CLOUDY_ENVIRONMENT", "production"),
		RereadEvery:     envInt("CLOUDY_REREAD_EVERY", 20),
		RereadMinBytes:  envInt("CLOUDY_REREAD_MIN_BYTES", 1<<30),
		PendingTimeout:  envDur("CLOUDY_PENDING_TIMEOUT", 10*time.Minute),
		FinalizedKeep:   envDur("CLOUDY_FINALIZED_KEEP", 24*time.Hour),
		AbandonedAfter:  envDur("CLOUDY_ABANDONED_AFTER", time.Hour),
		SweepInterval:   envDur("CLOUDY_SWEEP_INTERVAL", time.Minute),
		ReconcileEvery:  envDur("CLOUDY_RECONCILE_INTERVAL", 5*time.Minute),
		OrphanScanEvery: envDur("CLOUDY_ORPHAN_SCAN_INTERVAL", time.Hour),
		GCInterval:      envDur("CLOUDY_GC_INTERVAL", time.Minute),
		VolumeInterval:  envDur("CLOUDY_VOLUME_INTERVAL", 30*time.Second),
		RevocationTTL:   envDur("CLOUDY_REVOCATION_TTL", 5*time.Second),
		NetworkTimeout:  envDur("CLOUDY_NETWORK_TIMEOUT", 60*time.Second),
	}
	if c.FSUUID == "" {
		return c, errors.New("CLOUDY_STORAGE_FS_UUID is required")
	}
	data, err := os.ReadFile(env("CLOUDY_SECRETS_FILE", "/run/secrets/transfer.json"))
	if err != nil {
		return c, fmt.Errorf("secrets: %w", err)
	}
	var s Secrets
	if err := json.Unmarshal(data, &s); err != nil {
		return c, fmt.Errorf("secrets: %w", err)
	}
	pub, err1 := base64.StdEncoding.DecodeString(s.TicketPublicKey)
	svc, err2 := base64.StdEncoding.DecodeString(s.ServiceSecret)
	ses, err3 := base64.StdEncoding.DecodeString(s.SessionSecret)
	if err1 != nil || err2 != nil || err3 != nil || len(pub) != ed25519.PublicKeySize || len(svc) < 32 || len(ses) < 32 {
		return c, errors.New("secrets: invalid key material")
	}
	c.TicketKey, c.ServiceSecret, c.SessionSecret = pub, svc, ses
	return c, nil
}
