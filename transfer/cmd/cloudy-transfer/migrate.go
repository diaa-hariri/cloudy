package main

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"os"
	"time"

	"cloudy/transfer/internal/core"
	"cloudy/transfer/internal/objects"
	"cloudy/transfer/internal/service"
)

// migrateDerived moves legacy derived directories (derived/<k[0:2]>/<k[2:4]>/<key>) to the random-tail
// sharding and removes empty shard directories (run by `cloudy.sh storage-migrate derived`). It holds the
// object area for the whole run: Core then gives workers no jobs, and the move starts only once running
// jobs have ended, so no worker writes into a directory being moved. Each move is one rename; the run is
// resumable and changes no file's content.
func migrateDerived() int {
	cfg, err := service.FromEnv()
	if err != nil {
		fmt.Fprintln(os.Stderr, "config:", err)
		return 2
	}
	c := core.New(cfg.CoreURL, cfg.CoreHost, cfg.ServiceSecret)
	store := objects.New(cfg.StorageRoot)
	ctx := context.Background()
	hold := uuid4()
	take := func() (int, error) {
		var out struct {
			Settled bool `json:"settled"`
			Leases  int  `json:"leases"`
		}
		err := c.Call(ctx, "internal/storage/hold", map[string]any{"purpose": "migration", "seconds": 1800, "name": hold, "note": "derived-file migration"}, &out)
		if err == nil && !out.Settled {
			out.Leases++ // files still moving for the collector: wait as for a running job
		}
		return out.Leases, err
	}
	defer func() { _ = c.Call(ctx, "internal/storage/hold", map[string]any{"release": hold}, nil) }()
	deadline := time.Now().Add(15 * time.Minute)
	for {
		leases, err := take()
		if err != nil {
			fmt.Fprintln(os.Stderr, "core:", err)
			return 2
		}
		if leases == 0 {
			break
		}
		if time.Now().After(deadline) {
			fmt.Fprintln(os.Stderr, "worker jobs still running after 15 minutes; try again later")
			return 1
		}
		time.Sleep(5 * time.Second)
	}
	renewed := time.Now()
	res, err := store.MigrateDerived(func() error {
		if time.Since(renewed) > 5*time.Minute {
			renewed = time.Now()
			_, err := take()
			return err
		}
		return nil
	})
	out, _ := json.Marshal(res)
	fmt.Println(string(out))
	if err != nil {
		fmt.Fprintln(os.Stderr, "migrate:", err)
		return 1
	}
	return 0
}

func uuid4() string {
	b := make([]byte, 16)
	_, _ = rand.Read(b)
	b[6] = b[6]&0x0f | 0x40
	b[8] = b[8]&0x3f | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:16])
}
