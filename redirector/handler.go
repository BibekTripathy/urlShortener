package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"log/slog"
	"net/http"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/redis/go-redis/v9"
)

// redirector answers GET /{code} for live plain links straight from the Redis cache and
// hands every other request to the Python API, unchanged.
//
// The safety argument is that the fast path is a strict subset of what Python does: it
// only answers when the cached entry says "plain, live link", and then does exactly what
// redirect.py does for that case (record the click, 302 with no-store). Any doubt (no
// entry, an entry it does not fully understand, Redis slow or down) means "proxy", and
// Python gives its normal answer and refills the cache. Being wrong in the direction of
// proxying costs latency, never correctness.
type redirector struct {
	rdb          redis.Cmdable
	api          http.Handler // reverse proxy to the Python API
	redisTimeout time.Duration
	now          func() time.Time
	log          *slog.Logger

	readErrors  *throttle // Redis read failures (each one is also a proxied request)
	writeErrors *throttle // click write failures (the redirect is still served)
	dropWarns   *throttle // click events dropped because the Redis list is full

	clickEventsMax int64        // cap of the Redis click list (CLICK_EVENTS_MAX)
	droppedClicks  atomic.Int64 // click events dropped by the cap since start
}

func newRedirector(rdb redis.Cmdable, api http.Handler, redisTimeout time.Duration, log *slog.Logger) *redirector {
	return &redirector{
		rdb: rdb, api: api, redisTimeout: redisTimeout, now: time.Now, log: log,
		readErrors:  &throttle{every: 10 * time.Second},
		writeErrors: &throttle{every: 10 * time.Second},
		dropWarns:   &throttle{every: 10 * time.Second},

		clickEventsMax: defaultClickEventsMax,
	}
}

// ServeHTTP is deliberately not an http.ServeMux: the mux cleans paths and answers some
// requests itself (301 for "//x", "/a/../b"), and every request that is not ours must
// reach Python exactly as nginx sent it.
func (s *redirector) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	// One request ID per request, from here on: the same value goes to the API (the proxy
	// copies the headers), into this response, and into every warn / error line below. The
	// header is rewritten in place, so an invalid inbound value never travels any further.
	rid := requestID(r)
	r.Header.Set(requestIDHeader, rid)
	w.Header().Set(requestIDHeader, rid)

	if r.URL.Path == "/healthz" && (r.Method == http.MethodGet || r.Method == http.MethodHead) {
		// Liveness of this process only. Not Redis or the API: without them we still work
		// (we proxy, or nginx/the API report their own errors), and failing the health
		// check would only get a working proxy restarted. nginx sends /healthz to the API,
		// so this is reached by the container health check alone.
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"status":"ok","service":"redirector"}`))
		return
	}
	if r.Method != http.MethodGet { // POST unlock, HEAD, ...: Python handles them all
		s.api.ServeHTTP(w, r)
		return
	}
	link, ok := s.lookup(r)
	if !ok {
		s.api.ServeHTTP(w, r)
		return
	}

	now := s.now()
	// Synchronous, like Python's buffered mode: the extra Redis round trip is ~0.1 ms, it
	// gives natural back-pressure, and graceful shutdown (which waits for in-flight
	// requests) cannot lose a click. WithoutCancel: a client that hangs up mid-request still
	// clicked, so the write is not tied to its connection, only to our own timeout.
	ctx, cancel := context.WithTimeout(context.WithoutCancel(r.Context()), s.redisTimeout)
	defer cancel()
	dropped, err := recordClick(ctx, s.rdb, newClickEvent(*link.ID, r, now), s.clickEventsMax)
	if dropped > 0 {
		// The list is full (flusher stopped, or CLICK_MODE=direct): the oldest events went.
		// links.clicks is unaffected; only analytics rows are lost.
		s.droppedClicks.Add(dropped)
		if n, ok := s.dropWarns.allow(now); ok {
			s.log.Warn("click events dropped: buffer full", "dropped", dropped, "max", s.clickEventsMax, "total_dropped", s.droppedClicks.Load(), "suppressed", n, "request_id", rid)
		}
	}
	if err != nil {
		// Losing one analytics event is better than failing (or delaying) a redirect.
		s.warnThrottled(s.writeErrors, now, "click write failed; redirect served anyway", err, rid, "link_id", *link.ID)
	}

	// Same response as Python's resolve.redirect_to: 302, Location quoted like Starlette,
	// no-store so browsers come back every time (every click counted, edits take effect).
	h := w.Header()
	h.Set("Location", quoteLocation(*link.URL))
	h.Set("Cache-Control", "no-store")
	// Lets the smoke test and the benchmark see which process answered. It reveals nothing
	// about the link, only that a cache hit was served by Go.
	h.Set("X-Served-By", "redirector")
	w.WriteHeader(http.StatusFound) // empty body, Content-Length: 0, like Starlette
}

// warnThrottled logs a rate-limited warning: err, then any extra attrs, then how many
// occurrences were suppressed since the last line, then the request ID.
func (s *redirector) warnThrottled(t *throttle, now time.Time, msg string, err error, rid string, extra ...any) {
	n, ok := t.allow(now)
	if !ok {
		return
	}
	attrs := append([]any{"err", err}, extra...)
	s.log.Warn(msg, append(attrs, "suppressed", n, "request_id", rid)...)
}

// lookup returns the cached entry when this request may take the fast path.
func (s *redirector) lookup(r *http.Request) (cachedLink, bool) {
	// The path can lack the leading "/" (e.g. an absolute-form "GET http://host" request),
	// so check it instead of slicing blindly.
	code, rooted := strings.CutPrefix(r.URL.Path, "/")
	if !rooted || !isShortCode(code) {
		return cachedLink{}, false
	}
	// resolve.live_entry also maps Vercel's *.vercel.app alias hosts to the primary host
	// before building the key. Those aliases exist only on Vercel, which does not run this
	// service, so here the normalised Host is the key as is.
	host := requestHost(r.Host)
	if host == "" {
		return cachedLink{}, false
	}
	ctx, cancel := context.WithTimeout(r.Context(), s.redisTimeout)
	defer cancel()
	raw, err := s.rdb.Get(ctx, cacheKey(host, code)).Bytes()
	if err != nil {
		if !errors.Is(err, redis.Nil) { // redis.Nil is a plain cache miss
			s.warnThrottled(s.readErrors, s.now(), "redis read failed; proxying to the API", err, r.Header.Get(requestIDHeader))
		}
		return cachedLink{}, false
	}
	link, err := decodeCachedLink(raw)
	if err != nil || !link.servable(s.now()) {
		return cachedLink{}, false
	}
	return link, true
}

const requestIDHeader = "X-Request-ID"

// validRequestID mirrors backend/app/logs.py REQUEST_ID_RE and frontend/nginx.conf,
// ^[A-Za-z0-9._-]{8,64}$, without a regex. testdata/request_id_vectors.json pins all three.
// The set is narrow because the ID is echoed in a header and written into log lines.
func validRequestID(id string) bool {
	if len(id) < 8 || len(id) > 64 {
		return false
	}
	for i := 0; i < len(id); i++ {
		c := id[i]
		if !(('a' <= c && c <= 'z') || ('A' <= c && c <= 'Z') || ('0' <= c && c <= '9') || c == '.' || c == '_' || c == '-') {
			return false
		}
	}
	return true
}

// requestID is the inbound X-Request-ID when it is valid (nginx already replaced a bad one,
// but this port may be reached directly), else 16 random bytes as hex.
func requestID(r *http.Request) string {
	if id := r.Header.Get(requestIDHeader); validRequestID(id) {
		return id
	}
	var b [16]byte
	_, _ = rand.Read(b[:]) // crypto/rand.Read does not fail on supported platforms
	return hex.EncodeToString(b[:])
}

// isShortCode mirrors schemas.ALIAS_RE, ^[A-Za-z0-9_-]{3,32}$, without a regex.
func isShortCode(code string) bool {
	if len(code) < 3 || len(code) > 32 {
		return false
	}
	for i := 0; i < len(code); i++ {
		c := code[i]
		if !(('a' <= c && c <= 'z') || ('A' <= c && c <= 'Z') || ('0' <= c && c <= '9') || c == '_' || c == '-') {
			return false
		}
	}
	return true
}

// throttle rate-limits a log line: when Redis is down, every request fails the same way,
// and one line per request would flood the logs (and cost CPU) exactly when it hurts most.
// allow says whether to log now and how many occurrences were suppressed since last time.
type throttle struct {
	every      time.Duration
	mu         sync.Mutex
	last       time.Time
	suppressed int
}

func (t *throttle) allow(now time.Time) (suppressed int, ok bool) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if !t.last.IsZero() && now.Sub(t.last) < t.every {
		t.suppressed++
		return 0, false
	}
	suppressed, t.suppressed, t.last = t.suppressed, 0, now
	return suppressed, true
}
