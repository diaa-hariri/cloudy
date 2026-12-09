package core

import (
	"context"
	"time"
)

// Access is one access check: the body of Core's `storage/access`.
type Access struct {
	Ref     string `json:"ref_id"`
	Key     string `json:"object_key"`
	User    string `json:"user"`
	Device  string `json:"device,omitempty"`
	Epoch   int64  `json:"epoch"`
	Session string `json:"session,omitempty"`
	Link    string `json:"link,omitempty"`
}

// Batcher groups the access checks of requests that arrive together into one `storage/access-many`
// call. A gallery screen asks for dozens of thumbnails at once, each with its own reference; checked
// one by one they queue behind each other in Core (a Python process per request) and add their wait
// to every picture's first byte. A check waits at most `window` for others to join it, and at most
// `lanes` batches are in flight; checks arriving while every lane is busy join the next batch, so a
// busy Core receives fewer, larger calls. Each result still answers only for its own item, and the
// caller's cache still keeps successes for the revocation time only.
type Batcher struct {
	client *Client
	window time.Duration
	queue  chan *pending
}

type pending struct {
	item Access
	done chan error
}

const maxBatch = 64 // Core's limit for one call

func NewBatcher(c *Client, window time.Duration, lanes int) *Batcher {
	b := &Batcher{client: c, window: window, queue: make(chan *pending, 4096)}
	for range lanes {
		go b.lane()
	}
	return b
}

// Check returns nil when Core allows the access, a *Error when it refuses it, another error when Core
// cannot answer. It returns early with the context's error if the request goes away.
func (b *Batcher) Check(ctx context.Context, a Access) error {
	p := &pending{item: a, done: make(chan error, 1)}
	select {
	case b.queue <- p:
	case <-ctx.Done():
		return ctx.Err()
	}
	select {
	case err := <-p.done:
		return err
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (b *Batcher) lane() {
	for first := range b.queue {
		batch := []*pending{first}
		timer := time.NewTimer(b.window)
	gather:
		for len(batch) < maxBatch {
			select {
			case p := <-b.queue:
				batch = append(batch, p)
			case <-timer.C:
				break gather
			}
		}
		timer.Stop()
		b.send(batch)
	}
}

func (b *Batcher) send(batch []*pending) {
	items := make([]Access, len(batch))
	for i, p := range batch {
		items[i] = p.item
	}
	var out struct {
		Results []struct {
			Status int    `json:"status"`
			Code   string `json:"code"`
		} `json:"results"`
	}
	err := b.client.Call(context.Background(), "internal/storage/access-many", map[string]any{"items": items}, &out)
	if err == nil && len(out.Results) != len(batch) {
		err = &Error{Status: 502, Code: "bad_batch"}
	}
	for i, p := range batch {
		switch {
		case err != nil:
			p.done <- err
		case out.Results[i].Status >= 300:
			p.done <- &Error{Status: out.Results[i].Status, Code: out.Results[i].Code}
		default:
			p.done <- nil
		}
	}
}
