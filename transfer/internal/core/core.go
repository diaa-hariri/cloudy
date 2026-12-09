// Package core calls Cloudy Core's internal transfer API. Cloudy Core (Frappe) owns every
// database decision: sessions, reservations, blobs, references and authorisation. Requests are
// authenticated with an HMAC over the timestamp, route and body hash, and are made directly on the
// backend network (the edge refuses internal routes and strips the service header).
package core

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"sync"
	"time"
)

const ServiceHeader = "X-Cloudy-Service"

// Error is a problem document returned by Cloudy Core.
type Error struct {
	Status int
	Code   string
}

func (e *Error) Error() string { return fmt.Sprintf("core: %d %s", e.Status, e.Code) }

// IsDenied reports a definitive refusal (as opposed to Core being unreachable).
func IsDenied(err error) bool {
	var ce *Error
	return errors.As(err, &ce) && ce.Status >= 400 && ce.Status < 500
}

type Client struct {
	base   string
	host   string
	secret []byte
	http   *http.Client
	now    func() time.Time
}

func New(base, host string, secret []byte) *Client {
	return &Client{base: base, host: host, secret: secret, now: time.Now,
		http: &http.Client{Timeout: 30 * time.Second}}
}

// Sign returns the service header value for a request (shared with Cloudy Core's verifier).
func Sign(secret []byte, ts int64, route string, body []byte) string {
	sum := sha256.Sum256(body)
	m := hmac.New(sha256.New, secret)
	fmt.Fprintf(m, "%d\nPOST\n%s\n%s", ts, route, hex.EncodeToString(sum[:]))
	return "v1:" + strconv.FormatInt(ts, 10) + ":" + hex.EncodeToString(m.Sum(nil))
}

func (c *Client) Call(ctx context.Context, route string, in, out any) error {
	body, err := json.Marshal(in)
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost,
		c.base+"/api/method/cloudy_core.api.v1.dispatch", bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Host = c.host
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Cloudy-Api-Route", route)
	req.Header.Set(ServiceHeader, Sign(c.secret, c.now().Unix(), route, body))
	resp, err := c.http.Do(req)
	if err != nil {
		return fmt.Errorf("core unreachable: %w", err)
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	if err != nil {
		return err
	}
	if resp.StatusCode >= 300 {
		var p struct {
			Code string `json:"code"`
		}
		_ = json.Unmarshal(data, &p)
		return &Error{Status: resp.StatusCode, Code: p.Code}
	}
	if out != nil && len(data) > 0 {
		return json.Unmarshal(data, out)
	}
	return nil
}

// Cache remembers successful authorisation checks for a short time (revocation takes effect
// within that time) and never caches failures.
type Cache struct {
	ttl time.Duration
	mu  sync.Mutex
	ok  map[string]time.Time
}

func NewCache(ttl time.Duration) *Cache { return &Cache{ttl: ttl, ok: map[string]time.Time{}} }

func (c *Cache) Check(key string, fetch func() error) error {
	c.mu.Lock()
	until, hit := c.ok[key]
	c.mu.Unlock()
	if hit && time.Now().Before(until) {
		return nil
	}
	if err := fetch(); err != nil {
		c.Forget(key)
		return err
	}
	c.mu.Lock()
	c.ok[key] = time.Now().Add(c.ttl)
	if len(c.ok) > 10000 {
		for k, t := range c.ok {
			if time.Now().After(t) {
				delete(c.ok, k)
			}
		}
	}
	c.mu.Unlock()
	return nil
}

func (c *Cache) Forget(key string) {
	c.mu.Lock()
	delete(c.ok, key)
	c.mu.Unlock()
}
