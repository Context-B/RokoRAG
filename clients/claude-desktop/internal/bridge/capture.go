package bridge

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// Capture writes rotating, local JSONL diagnostics for the Claude-to-RokoRAG
// bridge. Raw mode includes startup identity/environment and protocol contents,
// which may contain credentials or documents. Redacted mode records only event
// kinds and timing; off mode writes nothing. Byte slices are encoded as base64.
type Capture struct {
	mu             sync.Mutex
	mode, dir, run string
	file           *os.File
	size           int64
	index          int
	Limit          int64
}

// NewCapture creates a private per-run directory when capture is enabled.
func NewCapture(mode, dir string) (*Capture, error) {
	if mode != "off" && mode != "redacted" && mode != "raw" {
		return nil, fmt.Errorf("capture must be off, redacted, or raw")
	}
	c := &Capture{mode: mode, dir: dir, run: fmt.Sprintf("%s-%d", time.Now().UTC().Format("20060102T150405.000000000"), os.Getpid()), Limit: 25 * 1024 * 1024}
	if mode != "off" {
		c.dir = filepath.Join(dir, c.run)
		if err := os.MkdirAll(c.dir, 0700); err != nil {
			return nil, err
		}
		if err := protectDirectory(c.dir); err != nil {
			return nil, err
		}
		if err := c.rotate(); err != nil {
			return nil, err
		}
	}
	return c, nil
}
func (c *Capture) rotate() error {
	if c.file != nil {
		c.file.Close()
	}
	c.index++
	p := filepath.Join(c.dir, fmt.Sprintf("%s-%d.jsonl", c.run, c.index))
	f, e := os.OpenFile(p, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if e != nil {
		return e
	}
	c.file = f
	c.size = 0
	if c.index > 4 {
		if e := os.Remove(filepath.Join(c.dir, fmt.Sprintf("%s-%d.jsonl", c.run, c.index-4))); e != nil {
			return e
		}
	}
	return nil
}

// Record serializes one diagnostic event without writing to MCP stdout.
func (c *Capture) Record(kind string, data any) {
	if c == nil || c.mode == "off" {
		return
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	event := map[string]any{"time": time.Now().UTC(), "run": c.run, "kind": kind}
	if c.mode == "raw" {
		event["data"] = data
	}
	b, e := json.Marshal(event)
	if e != nil {
		fmt.Fprintln(os.Stderr, "capture encoding failed")
		return
	}
	b = append(b, '\n')
	if c.size+int64(len(b)) > c.Limit {
		if e = c.rotate(); e != nil {
			fmt.Fprintln(os.Stderr, "capture rotation failed:", e)
			return
		}
	}
	n, e := c.file.Write(b)
	c.size += int64(n)
	if e != nil {
		fmt.Fprintln(os.Stderr, "capture write failed:", e)
	}
}
func (c *Capture) Close() {
	if c != nil {
		c.mu.Lock()
		defer c.mu.Unlock()
		if c.file != nil {
			c.file.Close()
		}
	}
}
