package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// api resolves the credentials (usage errors must already have been reported by the caller,
// since auth failures come after them) and performs one authenticated request.
func (a *app) api(method, path string, q url.Values, body any) ([]byte, error) {
	r, err := a.requireAuth()
	if err != nil {
		return nil, err
	}
	return a.newClient(r).Do(method, path, q, body)
}

// linkPath is the API path of one link, with the code escaped, plus an optional suffix such
// as "/stats".
func linkPath(code, suffix string) string {
	return "/api/v1/links/" + url.PathEscape(code) + suffix
}

// Client talks to /api/v1 with a Bearer key. It has no cookie jar and sends no
// X-Requested-With header: the server only demands CSRF protection for cookie sessions, and a
// CLI that quietly sent a cookie would hit the "cookie and key together" 400.
type Client struct {
	base string
	key  string
	http *http.Client
}

func (a *app) newClient(r resolved) *Client {
	if host := cleartextHost(r.BaseURL); host != "" {
		// stderr, so scripts that parse stdout (--json, export) are unaffected.
		fmt.Fprintf(a.io.Stderr, "warning: sending the API key to %s over plain HTTP; use an https:// base URL\n", host)
	}
	h := a.io.HTTP
	if h == nil {
		// A timeout so a dead server cannot hang a script forever.
		h = &http.Client{Timeout: 60 * time.Second}
	}
	return &Client{base: r.BaseURL, key: r.APIKey, http: h}
}

// cleartextHost is the host of base when it is a plain-http URL to a non-loopback machine
// (the key would cross the network readable), else "". Loopback is exempt: local development
// servers, and the tests, speak http.
func cleartextHost(base string) string {
	u, err := url.Parse(base)
	if err != nil || u.Scheme != "http" {
		return ""
	}
	host := u.Hostname()
	if host == "localhost" {
		return ""
	}
	if ip := net.ParseIP(host); ip != nil && ip.IsLoopback() {
		return ""
	}
	return host
}

// send performs a request and returns the response only for 2xx; anything else becomes an
// *APIError with the body's `detail` (a string, or FastAPI's list for 422).
func (c *Client) send(method, path string, q url.Values, body any) (*http.Response, error) {
	u := c.base + path
	if len(q) > 0 {
		u += "?" + q.Encode()
	}
	var rd io.Reader
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return nil, err
		}
		rd = bytes.NewReader(b)
	}
	req, err := http.NewRequest(method, u, rd)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+c.key)
	req.Header.Set("User-Agent", "shrt/"+version)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.http.Do(req)
	if err != nil {
		// url.Error repeats the URL; maskKey in fail() covers anything key-shaped.
		return nil, fmt.Errorf("request failed: %w", err)
	}
	if resp.StatusCode/100 == 2 {
		return resp, nil
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	return nil, &APIError{
		Status:     resp.StatusCode,
		Detail:     errorDetail(raw, resp.Status),
		RetryAfter: resp.Header.Get("Retry-After"),
	}
}

// Do returns the whole body of a successful call.
func (c *Client) Do(method, path string, q url.Values, body any) ([]byte, error) {
	resp, err := c.send(method, path, q, body)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	return io.ReadAll(resp.Body)
}

// Stream copies a successful body to w (export can be large; do not hold it in memory).
func (c *Client) Stream(path string, q url.Values, w func() (io.Writer, error)) (int64, error) {
	resp, err := c.send(http.MethodGet, path, q, nil)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	dst, err := w() // opened only after the status is known: no empty file on a 401
	if err != nil {
		return 0, err
	}
	return io.Copy(dst, resp.Body)
}

// errorDetail extracts `detail`: a string normally, a list of {loc, msg} on a 422.
func errorDetail(raw []byte, status string) string {
	var d struct {
		Detail json.RawMessage `json:"detail"`
	}
	if json.Unmarshal(raw, &d) == nil && len(d.Detail) > 0 {
		var s string
		if json.Unmarshal(d.Detail, &s) == nil && s != "" {
			return s
		}
		var items []struct {
			Loc []any  `json:"loc"`
			Msg string `json:"msg"`
		}
		if json.Unmarshal(d.Detail, &items) == nil && len(items) > 0 {
			parts := make([]string, 0, len(items))
			for _, it := range items {
				field := ""
				for _, l := range it.Loc {
					if s, ok := l.(string); ok && s != "body" {
						field = s
					}
				}
				if field != "" {
					parts = append(parts, field+": "+it.Msg)
				} else {
					parts = append(parts, it.Msg)
				}
			}
			return strings.Join(parts, "; ")
		}
	}
	text := strings.TrimSpace(string(raw))
	if text == "" || len(text) > 200 { // e.g. an HTML error page from a proxy
		return status
	}
	return text
}
