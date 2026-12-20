package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"time"

	"cloudy/transfer/internal/core"
	"cloudy/transfer/internal/objects"
	"cloudy/transfer/internal/service"
)

// scrub re-reads every committed object and compares its SHA-256 and size with Cloudy Core's record
// (read-only; run by `cloudy.sh scrub`). The result goes to Core's audit trail; exit status 1 means at
// least one object is missing or damaged.
func scrub() int {
	cfg, err := service.FromEnv()
	if err != nil {
		fmt.Fprintln(os.Stderr, "config:", err)
		return 2
	}
	c := core.New(cfg.CoreURL, cfg.CoreHost, cfg.ServiceSecret)
	store := objects.New(cfg.StorageRoot)
	ctx := context.Background()
	started := time.Now().UTC()
	var checked, bytes int64
	damaged, missing := []string{}, []string{}
	after := ""
	for {
		var page struct {
			Items []struct {
				Key    string `json:"key"`
				Path   string `json:"path"`
				SHA256 string `json:"sha256"`
				Size   int64  `json:"size"`
			} `json:"items"`
			Next string `json:"next"`
		}
		if err := c.Call(ctx, "internal/storage/scrub/page", map[string]any{"after": after, "limit": 500}, &page); err != nil {
			fmt.Fprintln(os.Stderr, "core:", err)
			return 2
		}
		for _, it := range page.Items {
			path, err := store.Resolve(it.Key, it.Path)
			if err != nil {
				damaged = append(damaged, it.Key)
				continue
			}
			f, err := os.Open(path)
			if err != nil { // moved since the page was read? ask for the current name once
				var loc struct {
					Path string `json:"path"`
				}
				if c.Call(ctx, "internal/storage/locate", map[string]any{"key": it.Key}, &loc) == nil && loc.Path != it.Path {
					if p, perr := store.Resolve(it.Key, loc.Path); perr == nil {
						f, err = os.Open(p)
					}
				}
			}
			if err != nil {
				missing = append(missing, it.Key)
				continue
			}
			h := sha256.New()
			n, err := io.Copy(h, f)
			f.Close()
			checked++
			bytes += n
			if err != nil || n != it.Size || hex.EncodeToString(h.Sum(nil)) != it.SHA256 {
				damaged = append(damaged, it.Key)
			}
		}
		if page.Next == "" {
			break
		}
		after = page.Next
	}
	report := map[string]any{"started_at": started.Format(time.RFC3339), "checked": checked, "bytes": bytes,
		"seconds": int(time.Since(started).Seconds()), "damaged": damaged, "missing": missing}
	if err := c.Call(ctx, "internal/storage/scrub/report", report, nil); err != nil {
		fmt.Fprintln(os.Stderr, "report:", err)
	}
	_ = json.NewEncoder(os.Stdout).Encode(report)
	if len(damaged)+len(missing) > 0 {
		return 1
	}
	return 0
}
