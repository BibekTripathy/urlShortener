package main

// Handler tests against miniredis (an in-process Redis implementation) and an
// httptest.Server standing in for the Python API.
//
// Why miniredis rather than a real redis-server: the tests then run anywhere `go test`
// runs (CI, a laptop) with no daemon to install or start, and they are deterministic. The
// redirector only uses GET, RPUSH, HINCRBY and MULTI/EXEC, which miniredis implements
// faithfully, including per-command errors inside EXEC (used below). The docker smoke test
// in CI exercises the real Redis 8 server end to end.

import (
	"bytes"
	"encoding/json"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/alicebob/miniredis/v2"
	"github.com/redis/go-redis/v9"
)

var testNow = time.Date(2026, 12, 7, 12, 0, 0, 123456000, time.UTC)

const (
	chromeWin    = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
	iphoneSafari = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
	googlebot    = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
)

// upstreamRequest is what the fake API saw.
type upstreamRequest struct {
	method, uri, host, body string
	header                  http.Header
}

type fixture struct {
	t     *testing.T
	redis *miniredis.Miniredis
	srv   *redirector

	mu       sync.Mutex
	upstream []upstreamRequest
	logs     syncBuffer // what the redirector and its proxy logged (JSON lines)
}

// syncBuffer is a bytes.Buffer that the proxy's goroutines and the test can share.
type syncBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *syncBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

// logLines parses every JSON log line written so far.
func (f *fixture) logLines() []map[string]any {
	var out []map[string]any
	for _, line := range strings.Split(strings.TrimSpace(f.logs.String()), "\n") {
		if line == "" {
			continue
		}
		var m map[string]any
		if err := json.Unmarshal([]byte(line), &m); err != nil {
			f.t.Fatalf("log line %q: %v", line, err)
		}
		out = append(out, m)
	}
	return out
}

// newFixture wires the real handler, the real proxy and the real Redis client options to
// miniredis and a fake API that answers every request with a recognisable 404.
func newFixture(t *testing.T) *fixture {
	t.Helper()
	f := &fixture{t: t, redis: miniredis.RunT(t)}
	rdb, err := newRedisClient("redis://"+f.redis.Addr()+"/0", 100*time.Millisecond)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { rdb.Close() })
	f.srv = f.newRedirector(rdb, 100*time.Millisecond)
	return f
}

func (f *fixture) newRedirector(rdb redis.Cmdable, timeout time.Duration) *redirector {
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		f.mu.Lock()
		f.upstream = append(f.upstream, upstreamRequest{r.Method, r.RequestURI, r.Host, string(body), r.Header.Clone()})
		f.mu.Unlock()
		w.Header().Set("X-Upstream", "api")
		w.WriteHeader(http.StatusNotFound)
		_, _ = io.WriteString(w, `{"detail":"from the API"}`)
	}))
	f.t.Cleanup(api.Close)
	apiURL, _ := url.Parse(api.URL)
	log := f.newLogger()
	s := newRedirector(rdb, newAPIProxy(apiURL, log), timeout, log)
	s.now = func() time.Time { return testNow }
	return s
}

// newLogger returns a JSON logger that writes to the fixture's log buffer.
func (f *fixture) newLogger() *slog.Logger { return slog.New(slog.NewJSONHandler(&f.logs, nil)) }

// setAPI points the redirector's API proxy at u, logging into the fixture's buffer.
func (f *fixture) setAPI(u *url.URL) { f.srv.api = newAPIProxy(u, f.newLogger()) }

// do sends a request as nginx would: from the nginx container's address, with the client
// address in X-Forwarded-For.
func (f *fixture) do(method, target, host string, header http.Header, body string) *httptest.ResponseRecorder {
	f.t.Helper()
	r := httptest.NewRequest(method, target, strings.NewReader(body))
	r.Host = host
	r.RemoteAddr = "10.0.0.2:41000"
	for k, vs := range header {
		r.Header[k] = vs
	}
	w := httptest.NewRecorder()
	f.srv.ServeHTTP(w, r)
	return w
}

func (f *fixture) proxied() []upstreamRequest {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]upstreamRequest(nil), f.upstream...)
}

func (f *fixture) events() []string {
	if !f.redis.Exists(clickEventsKey) {
		return nil
	}
	list, err := f.redis.List(clickEventsKey)
	if err != nil {
		f.t.Fatal(err)
	}
	return list
}

func (f *fixture) pending(linkID string) string {
	if !f.redis.Exists(clickPendingKey) {
		return ""
	}
	return f.redis.HGet(clickPendingKey, linkID)
}

// plainEntry is what Python's cache._dump writes for a plain link without expiry.
func plainEntry(url string, id int) string {
	b, _ := json.Marshal(map[string]any{"u": url, "e": nil, "id": id, "f": false, "p": false, "m": false})
	return string(b)
}

func assertProxied(t *testing.T, w *httptest.ResponseRecorder) {
	t.Helper()
	if w.Code != http.StatusNotFound || w.Header().Get("X-Upstream") != "api" {
		t.Fatalf("want the API's response, got %d %v %q", w.Code, w.Header(), w.Body.String())
	}
	if w.Header().Get("X-Served-By") != "" {
		t.Fatalf("a proxied response must not claim the fast path")
	}
}

func TestPlainLinkIsServedFromCache(t *testing.T) {
	f := newFixture(t)
	f.redis.Set("l2:sho.rt:abc", plainEntry("https://example.com/a b?q=é", 42))

	h := http.Header{}
	h.Set("User-Agent", iphoneSafari)
	h.Set("Referer", "https://t.co/xyz")
	// Host as a browser might send it straight to us (nginx would already have normalised
	// it); src repeated: Starlette keeps the LAST value.
	w := f.do("GET", "/abc?src=first&src=NewsLetter", "SHO.RT.:8080", h, "")

	if w.Code != http.StatusFound {
		t.Fatalf("status %d, want 302 (body %q)", w.Code, w.Body.String())
	}
	want := map[string]string{
		"Location":      "https://example.com/a%20b?q=%C3%A9", // quoted like Starlette
		"Cache-Control": "no-store",
		"X-Served-By":   "redirector",
	}
	for k, v := range want {
		if got := w.Header().Get(k); got != v {
			t.Errorf("%s = %q, want %q", k, got, v)
		}
	}
	if w.Body.Len() != 0 {
		t.Errorf("body %q, want empty", w.Body.String())
	}
	if n := len(f.proxied()); n != 0 {
		t.Errorf("the API was called %d times on a cache hit", n)
	}

	events := f.events()
	if len(events) != 1 {
		t.Fatalf("events %v, want 1", events)
	}
	ts := strconv.FormatFloat(float64(testNow.UnixMicro())/1e6, 'f', -1, 64)
	wantEvent := `{"link_id":42,"ts":` + ts + `,"device":"mobile","browser":"Safari","os":"iOS",` +
		`"referrer_host":"t.co","source":"newsletter"}`
	if events[0] != wantEvent {
		t.Errorf("event\n got %s\nwant %s", events[0], wantEvent)
	}
	if got := f.pending("42"); got != "1" {
		t.Errorf("pending[42] = %q, want 1", got)
	}

	f.do("GET", "/abc", "sho.rt", nil, "")
	if got := f.pending("42"); got != "2" || len(f.events()) != 2 {
		t.Errorf("after a second click: pending %q, %d events", got, len(f.events()))
	}
}

func TestEventHasExactlyThePythonKeys(t *testing.T) {
	f := newFixture(t)
	f.redis.Set("l2:sho.rt:abc", plainEntry("https://example.com/", 7))
	f.do("GET", "/abc", "sho.rt", nil, "") // no UA, no referrer, no src

	var got map[string]any
	if err := json.Unmarshal([]byte(f.events()[0]), &got); err != nil {
		t.Fatal(err)
	}
	keys := []string{"link_id", "ts", "device", "browser", "os", "referrer_host", "source"}
	if len(got) != len(keys) {
		t.Errorf("keys %v, want exactly %v", got, keys)
	}
	for _, k := range keys {
		if _, ok := got[k]; !ok {
			t.Errorf("missing key %q in %v", k, got)
		}
	}
	if got["referrer_host"] != nil || got["source"] != nil || got["device"] != "other" {
		t.Errorf("unexpected values %v", got)
	}
}

func TestBotClickIsRecordedButNotCounted(t *testing.T) {
	f := newFixture(t)
	f.redis.Set("l2:sho.rt:abc", plainEntry("https://example.com/", 42))
	h := http.Header{}
	h.Set("User-Agent", googlebot)

	if w := f.do("GET", "/abc", "sho.rt", h, ""); w.Code != http.StatusFound {
		t.Fatalf("status %d, want 302", w.Code)
	}
	events := f.events()
	if len(events) != 1 || !strings.Contains(events[0], `"device":"bot"`) {
		t.Fatalf("events %v, want one bot event", events)
	}
	if f.redis.Exists(clickPendingKey) {
		t.Errorf("a bot must not touch the pending counters (HINCRBY), got %v", f.pending("42"))
	}
}

func TestEverythingButALivePlainLinkIsProxied(t *testing.T) {
	cases := map[string]string{
		"cache miss": "",
		"tombstone":  `{"u":null,"e":null,"id":null,"f":false,"p":false,"m":false}`,
		"expired":    `{"u":"https://example.com/","e":946684800.0,"id":42,"f":false,"p":false,"m":false}`,
		"expires right now": `{"u":"https://example.com/","e":` + strconv.FormatFloat(float64(testNow.UnixMicro())/1e6, 'f', -1, 64) +
			`,"id":42,"f":false,"p":false,"m":false}`,
		"flagged":          `{"u":"https://example.com/","e":null,"id":42,"f":true,"p":false,"m":false}`,
		"protected":        `{"u":"https://example.com/","e":null,"id":42,"f":false,"p":true,"m":false}`,
		"limited":          `{"u":"https://example.com/","e":null,"id":42,"f":false,"p":false,"m":true}`,
		"flag key missing": `{"u":"https://example.com/","e":null,"id":42,"f":false,"p":false}`,
		"unknown key":      `{"u":"https://example.com/","e":null,"id":42,"f":false,"p":false,"m":false,"pw":1}`,
		"legacy v1 value":  `["https://example.com/",null,42]`,
		"garbage":          `{`,
	}
	for name, entry := range cases {
		t.Run(name, func(t *testing.T) {
			f := newFixture(t)
			if entry != "" {
				f.redis.Set("l2:sho.rt:abc", entry)
			}
			assertProxied(t, f.do("GET", "/abc?src=x", "sho.rt", nil, ""))
			up := f.proxied()
			if len(up) != 1 || up[0].method != "GET" || up[0].uri != "/abc?src=x" || up[0].host != "sho.rt" {
				t.Fatalf("upstream saw %+v", up)
			}
			if len(f.events()) != 0 {
				t.Errorf("a proxied request must not record a click (Python records its own)")
			}
		})
	}
}

func TestOnlyGetTakesTheFastPath(t *testing.T) {
	for _, method := range []string{"POST", "HEAD", "PUT", "PATCH", "DELETE", "OPTIONS"} {
		t.Run(method, func(t *testing.T) {
			f := newFixture(t)
			f.redis.Set("l2:sho.rt:abc", plainEntry("https://example.com/", 42))
			h := http.Header{}
			h.Set("Content-Type", "application/x-www-form-urlencoded")
			body := ""
			if method == "POST" {
				body = "password=hunter2" // the unlock form must reach Python intact
			}
			w := f.do(method, "/abc", "sho.rt", h, body)
			if w.Code != http.StatusNotFound || w.Header().Get("X-Upstream") != "api" {
				t.Fatalf("got %d, want the API's 404", w.Code)
			}
			up := f.proxied()
			if len(up) != 1 || up[0].method != method || up[0].body != body {
				t.Fatalf("upstream saw %+v", up)
			}
			if len(f.events()) != 0 {
				t.Errorf("no click for %s", method)
			}
		})
	}
}

func TestBadHostOrPathIsProxied(t *testing.T) {
	cases := []struct{ name, path, host string }{
		{"code too short", "/ab", "sho.rt"},
		{"code too long", "/" + strings.Repeat("a", 33), "sho.rt"},
		{"dot in code", "/a.b", "sho.rt"},
		{"nested path", "/abc/def", "sho.rt"},
		{"root", "/", "sho.rt"},
		{"no path (absolute-form request)", "", "sho.rt"},
		{"no host", "/abc", ""},
		{"unparsable host", "/abc", "[::1"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			f := newFixture(t)
			// Make sure a fast-path answer WOULD be possible if the request were valid.
			f.redis.Set("l2:sho.rt:abc", plainEntry("https://example.com/", 42))
			r := httptest.NewRequest("GET", "/abc", nil)
			r.URL.Path, r.Host, r.RemoteAddr = c.path, c.host, "10.0.0.2:41000"
			w := httptest.NewRecorder()
			f.srv.ServeHTTP(w, r)
			assertProxied(t, w)
		})
	}
}

func TestProxyKeepsHostAndClientAddress(t *testing.T) {
	f := newFixture(t)
	h := http.Header{}
	h.Set("X-Forwarded-For", "203.0.113.7") // set by nginx to the real client ($remote_addr)
	h.Set("X-Forwarded-Proto", "https")
	h.Set("Cookie", "shrt_session=abc")
	f.do("GET", "/promo?src=qr", "go.example.com", h, "")

	up := f.proxied()
	if len(up) != 1 {
		t.Fatalf("upstream saw %d requests", len(up))
	}
	got := up[0]
	if got.host != "go.example.com" {
		t.Errorf("Host = %q: custom domains depend on it", got.host)
	}
	// Client first: uvicorn (--forwarded-allow-ips='*') uses the leftmost entry.
	if xff := got.header.Get("X-Forwarded-For"); xff != "203.0.113.7, 10.0.0.2" {
		t.Errorf("X-Forwarded-For = %q, want %q", xff, "203.0.113.7, 10.0.0.2")
	}
	if p := got.header.Get("X-Forwarded-Proto"); p != "https" {
		t.Errorf("X-Forwarded-Proto = %q, want nginx's value", p)
	}
	if got.uri != "/promo?src=qr" || got.header.Get("Cookie") != "shrt_session=abc" {
		t.Errorf("request changed on the way: %+v", got)
	}

	// Without an inbound X-Forwarded-For the peer address alone is sent.
	f.do("GET", "/promo", "go.example.com", nil, "")
	if xff := f.proxied()[1].header.Get("X-Forwarded-For"); xff != "10.0.0.2" {
		t.Errorf("X-Forwarded-For = %q, want the peer", xff)
	}
}

// A dead or hung Redis must cost at most the timeout, then Python answers.
func TestRedisFailuresFallBackToTheAPI(t *testing.T) {
	closed := func(t *testing.T) string { // a port nobody listens on
		l, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			t.Fatal(err)
		}
		addr := l.Addr().String()
		l.Close()
		return addr
	}
	blackhole := func(t *testing.T) string { // accepts connections, never answers
		l, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			t.Fatal(err)
		}
		var mu sync.Mutex
		var conns []net.Conn
		t.Cleanup(func() {
			l.Close()
			mu.Lock()
			defer mu.Unlock()
			for _, c := range conns {
				c.Close()
			}
		})
		go func() {
			for {
				c, err := l.Accept()
				if err != nil {
					return
				}
				mu.Lock()
				conns = append(conns, c)
				mu.Unlock()
			}
		}()
		return l.Addr().String()
	}
	for name, addr := range map[string]func(*testing.T) string{"redis down": closed, "redis hangs": blackhole} {
		t.Run(name, func(t *testing.T) {
			f := &fixture{t: t}
			rdb, err := newRedisClient("redis://"+addr(t)+"/0", 50*time.Millisecond)
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { rdb.Close() })
			f.srv = f.newRedirector(rdb, 50*time.Millisecond)

			start := time.Now()
			assertProxied(t, f.do("GET", "/abc", "sho.rt", nil, ""))
			if took := time.Since(start); took > time.Second {
				t.Errorf("fallback took %v; the Redis timeout is 50ms", took)
			}
		})
	}
}

func TestFailedClickWriteStillRedirects(t *testing.T) {
	f := newFixture(t)
	f.redis.Set("l2:sho.rt:abc", plainEntry("https://example.com/", 42))
	f.redis.Set(clickEventsKey, "not a list") // RPUSH now fails with WRONGTYPE inside EXEC

	w := f.do("GET", "/abc", "sho.rt", nil, "")
	if w.Code != http.StatusFound || w.Header().Get("Location") != "https://example.com/" {
		t.Fatalf("got %d %q, want the redirect anyway", w.Code, w.Header().Get("Location"))
	}
	if len(f.proxied()) != 0 {
		t.Errorf("a click write failure must not turn into a proxied request")
	}
}

func TestHealthz(t *testing.T) {
	f := newFixture(t)
	w := f.do("GET", "/healthz", "redirector:8080", nil, "")
	if w.Code != http.StatusOK || !strings.Contains(w.Body.String(), `"service":"redirector"`) {
		t.Fatalf("got %d %q", w.Code, w.Body.String())
	}
	if len(f.proxied()) != 0 {
		t.Errorf("/healthz must be answered locally")
	}
	// Other methods are not ours: they go to the API like everything else.
	assertProxied(t, f.do("POST", "/healthz", "sho.rt", nil, ""))
}

func TestHealthURL(t *testing.T) {
	for in, want := range map[string]string{
		":8080":          "http://127.0.0.1:8080/healthz",
		"0.0.0.0:9000":   "http://127.0.0.1:9000/healthz",
		"[::]:8080":      "http://127.0.0.1:8080/healthz",
		"127.0.0.1:8081": "http://127.0.0.1:8081/healthz",
		"[::1]:8080":     "http://[::1]:8080/healthz",
	} {
		if got := healthURL(in); got != want {
			t.Errorf("healthURL(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestThrottle(t *testing.T) {
	th := &throttle{every: 10 * time.Second}
	t0 := time.Unix(1000, 0)
	if n, ok := th.allow(t0); !ok || n != 0 {
		t.Fatalf("first call: %d %v", n, ok)
	}
	for i := 1; i <= 3; i++ {
		if _, ok := th.allow(t0.Add(time.Duration(i) * time.Second)); ok {
			t.Fatalf("call %d within the window was allowed", i)
		}
	}
	if n, ok := th.allow(t0.Add(11 * time.Second)); !ok || n != 3 {
		t.Fatalf("after the window: %d %v, want 3 suppressed", n, ok)
	}
}

func TestLoadConfig(t *testing.T) {
	t.Setenv("API_URL", "")
	t.Setenv("REDIS_TIMEOUT", "")
	c, err := loadConfig()
	if err != nil || c.listenAddr != ":8080" || c.apiURL.String() != "http://localhost:8000" || c.redisTimeout != 100*time.Millisecond {
		t.Fatalf("defaults: %+v %v", c, err)
	}
	t.Setenv("REDIS_TIMEOUT", "soon")
	if _, err := loadConfig(); err == nil {
		t.Error("a bad REDIS_TIMEOUT must be rejected")
	}
	t.Setenv("REDIS_TIMEOUT", "")
	t.Setenv("API_URL", "api:8000")
	if _, err := loadConfig(); err == nil {
		t.Error("API_URL without a scheme must be rejected")
	}
}

// --- request IDs (M8 E) ---------------------------------------------------------------------

const goodID = "req-0123456789"

func withID(id string) http.Header {
	h := http.Header{}
	h.Set("X-Request-ID", id)
	return h
}

// A valid ID from nginx reaches the API unchanged, so one ID follows a request through
// nginx, the redirector and Python.
func TestValidRequestIDIsForwardedToTheAPI(t *testing.T) {
	f := newFixture(t)
	assertProxied(t, f.do("GET", "/missing", "sho.rt", withID(goodID), ""))
	if got := f.proxied()[0].header.Get("X-Request-ID"); got != goodID {
		t.Errorf("upstream saw X-Request-ID %q, want %q", got, goodID)
	}
}

// Anything that is not a valid ID is replaced, never forwarded: it would end up in the
// API's logs and response headers.
func TestInvalidOrMissingRequestIDIsReplaced(t *testing.T) {
	f := newFixture(t)
	for _, bad := range []string{"short", "has space in it", strings.Repeat("a", 65)} {
		f.do("GET", "/missing", "sho.rt", withID(bad), "")
	}
	f.do("GET", "/missing", "sho.rt", nil, "")
	seen := map[string]bool{}
	for _, up := range f.proxied() {
		id := up.header.Get("X-Request-ID")
		if !validRequestID(id) {
			t.Errorf("upstream saw %q, want a valid generated ID", id)
		}
		if id == "short" || id == "has space in it" || strings.HasPrefix(id, "aaaaaaaa") {
			t.Errorf("an invalid ID was forwarded: %q", id)
		}
		if seen[id] {
			t.Errorf("generated ID %q was reused", id)
		}
		seen[id] = true
	}
	if len(seen) != 4 {
		t.Errorf("got %d distinct IDs, want 4", len(seen))
	}
}

// The 302 Go serves itself carries the ID, like every Python response does.
func TestRequestIDOnGoServedRedirectAndHealthz(t *testing.T) {
	f := newFixture(t)
	f.redis.Set("l2:sho.rt:abc", plainEntry("https://example.com/", 1))
	if got := f.do("GET", "/abc", "sho.rt", withID(goodID), "").Header().Get("X-Request-ID"); got != goodID {
		t.Errorf("302 X-Request-ID = %q, want %q", got, goodID)
	}
	w := f.do("GET", "/abc", "sho.rt", withID("bad id"), "")
	if id := w.Header().Get("X-Request-ID"); !validRequestID(id) || id == "bad id" {
		t.Errorf("302 without a valid ID got %q, want a generated one", id)
	}
	if got := f.do("GET", "/healthz", "r:8080", withID(goodID), "").Header().Get("X-Request-ID"); got != goodID {
		t.Errorf("healthz X-Request-ID = %q", got)
	}
}

// The existing warn / error lines carry the same ID, so a log search for one request ID
// finds the Go side too.
func TestWarnAndErrorLinesCarryTheRequestID(t *testing.T) {
	f := newFixture(t)
	f.redis.Set("l2:sho.rt:abc", plainEntry("https://example.com/", 42))
	f.redis.Set(clickEventsKey, "not a list")
	f.do("GET", "/abc", "sho.rt", withID(goodID), "")
	f.redis.Close() // every later Redis read fails: "redis read failed", then proxied
	f.do("GET", "/abd", "sho.rt", withID("req-read-failed-1"), "")

	want := map[string]string{
		"click write failed; redirect served anyway": goodID,
		"redis read failed; proxying to the API":     "req-read-failed-1",
	}
	for _, line := range f.logLines() {
		msg, _ := line["msg"].(string)
		if id, ok := want[msg]; ok {
			if line["request_id"] != id {
				t.Errorf("%q: request_id = %v, want %q", msg, line["request_id"], id)
			}
			delete(want, msg)
		}
	}
	for msg := range want {
		t.Errorf("no %q line was logged", msg)
	}
}

func TestProxyFailureLineCarriesTheRequestID(t *testing.T) {
	f := newFixture(t)
	dead, _ := url.Parse("http://127.0.0.1:1")
	f.setAPI(dead)
	w := f.do("GET", "/missing", "sho.rt", withID(goodID), "")
	if w.Code != http.StatusBadGateway {
		t.Fatalf("status %d, want 502", w.Code)
	}
	if w.Header().Get("X-Request-ID") != goodID {
		t.Errorf("502 X-Request-ID = %q", w.Header().Get("X-Request-ID"))
	}
	var found bool
	for _, line := range f.logLines() {
		if line["msg"] == "proxy to API failed" {
			found = true
			if line["request_id"] != goodID {
				t.Errorf("request_id = %v, want %q", line["request_id"], goodID)
			}
		}
	}
	if !found {
		t.Errorf("no 'proxy to API failed' line: %s", f.logs.String())
	}
}

// --- click list cap (bug 5b) ------------------------------------------------------------------

func TestClickEventsListIsCapped(t *testing.T) {
	f := newFixture(t)
	f.srv.clickEventsMax = 3
	f.redis.Set("l2:sho.rt:abc", plainEntry("https://example.com/", 42))

	for i := 1; i <= 5; i++ {
		w := f.do("GET", "/abc?src=n"+strconv.Itoa(i), "sho.rt", nil, "")
		if w.Code != http.StatusFound {
			t.Fatalf("click %d: status %d, want the redirect", i, w.Code)
		}
	}

	events := f.events()
	if len(events) != 3 {
		t.Fatalf("list length %d, want 3 (the cap): %v", len(events), events)
	}
	for i, want := range []string{"n3", "n4", "n5"} { // the newest three, oldest first
		if !strings.Contains(events[i], `"source":"`+want+`"`) {
			t.Errorf("events[%d] = %s, want source %s", i, events[i], want)
		}
	}
	if got := f.pending("42"); got != "5" {
		t.Errorf("pending[42] = %q, want 5: links.clicks totals must stay exact", got)
	}
	if got := f.srv.droppedClicks.Load(); got != 2 {
		t.Errorf("dropped counter = %d, want 2", got)
	}
	var warns []map[string]any
	for _, l := range f.logLines() {
		if l["msg"] == "click events dropped: buffer full" {
			warns = append(warns, l)
		}
	}
	if len(warns) != 1 {
		t.Fatalf("%d drop warnings inside the throttle window, want 1: %v", len(warns), f.logLines())
	}
	w := warns[0]
	if w["level"] != "WARN" || w["dropped"] != float64(1) || w["max"] != float64(3) || w["request_id"] == nil || w["request_id"] == "" {
		t.Errorf("warning fields: %v", w)
	}
}

func TestClickEventsUnderTheCapDropNothing(t *testing.T) {
	f := newFixture(t)
	f.srv.clickEventsMax = 3
	f.redis.Set("l2:sho.rt:abc", plainEntry("https://example.com/", 42))
	for i := 0; i < 3; i++ {
		f.do("GET", "/abc", "sho.rt", nil, "")
	}
	if n := len(f.events()); n != 3 || f.srv.droppedClicks.Load() != 0 {
		t.Errorf("%d events, %d dropped; want 3 and 0", n, f.srv.droppedClicks.Load())
	}
}

func TestLoadConfigClickEventsMax(t *testing.T) {
	t.Setenv("API_URL", "")
	t.Setenv("REDIS_TIMEOUT", "")
	t.Setenv("CLICK_EVENTS_MAX", "")
	c, err := loadConfig()
	if err != nil || c.clickEventsMax != 100000 {
		t.Fatalf("default: %+v %v, want 100000", c, err)
	}
	t.Setenv("CLICK_EVENTS_MAX", "250")
	if c, err = loadConfig(); err != nil || c.clickEventsMax != 250 {
		t.Fatalf("250: %+v %v", c, err)
	}
	for _, bad := range []string{"0", "-1", "abc", "1.5"} {
		t.Setenv("CLICK_EVENTS_MAX", bad)
		_, err := loadConfig()
		want := "CLICK_EVENTS_MAX must be a positive integer like 100000 (got \"" + bad + "\")"
		if err == nil || err.Error() != want {
			t.Errorf("CLICK_EVENTS_MAX=%q: err %v, want %q", bad, err, want)
		}
	}
}
