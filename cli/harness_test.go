package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

// testKey has the real key shape: shrt_<8 hex>_<43 urlsafe characters>.
const testKey = "shrt_0123abcd_" + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopq"

// rec is one request as the fake server saw it.
type rec struct {
	Method, Path, RawQuery string
	Header                 http.Header
	Body                   []byte
}

func (r rec) JSON(t *testing.T) map[string]any {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal(r.Body, &m); err != nil {
		t.Fatalf("body is not a JSON object: %q (%v)", r.Body, err)
	}
	return m
}

// harness runs whole CLI invocations in-process against an httptest server, with a private
// config directory and environment, so no test touches the real ~/.config or the network.
type harness struct {
	t       *testing.T
	srv     *httptest.Server
	mu      sync.Mutex
	reqs    []rec
	handler http.HandlerFunc
	env     map[string]string
	stdin   string
	tty     bool
	secret  string // what the stubbed hidden prompt returns
	xdg     string
}

func newHarness(t *testing.T) *harness {
	t.Helper()
	h := &harness{t: t, xdg: t.TempDir()}
	h.handler = func(w http.ResponseWriter, r *http.Request) { http.NotFound(w, r) }
	h.srv = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		r.Body = io.NopCloser(bytes.NewReader(body)) // handlers may decode it again
		h.mu.Lock()
		h.reqs = append(h.reqs, rec{r.Method, r.URL.Path, r.URL.RawQuery, r.Header.Clone(), body})
		h.mu.Unlock()
		h.handler(w, r)
	}))
	t.Cleanup(h.srv.Close)
	h.env = map[string]string{
		"XDG_CONFIG_HOME": h.xdg,
		"SHRT_API_KEY":    testKey,
		"SHRT_BASE_URL":   h.srv.URL,
	}
	return h
}

// reply makes the server answer every request with this status and JSON body.
func (h *harness) reply(status int, body string) {
	h.handler = func(w http.ResponseWriter, r *http.Request) {
		if body != "" {
			w.Header().Set("Content-Type", "application/json")
		}
		w.WriteHeader(status)
		io.WriteString(w, body)
	}
}

func (h *harness) run(args ...string) (code int, stdout, stderr string) {
	h.t.Helper()
	var out, errb bytes.Buffer
	code = run(IO{
		Stdin:           strings.NewReader(h.stdin),
		Stdout:          &out,
		Stderr:          &errb,
		Getenv:          func(k string) string { return h.env[k] },
		StdinIsTerminal: h.tty,
		ReadPassword:    func() ([]byte, error) { return []byte(h.secret), nil },
	}, args)
	return code, out.String(), errb.String()
}

// login answers the verification call with an empty link list, feeds the test key on stdin
// and runs `shrt auth login`.
func (h *harness) login() (code int, out, errOut string) {
	h.reply(200, `{"items":[],"total":0}`)
	h.stdin = testKey + "\n"
	return h.run("auth", "login")
}

func (h *harness) only() rec {
	h.t.Helper()
	h.mu.Lock()
	defer h.mu.Unlock()
	if len(h.reqs) != 1 {
		h.t.Fatalf("want exactly 1 request, got %d: %+v", len(h.reqs), h.reqs)
	}
	return h.reqs[0]
}

// requests returns a copy of the recorded requests, taken under the lock.
func (h *harness) requests() []rec {
	h.mu.Lock()
	defer h.mu.Unlock()
	return append([]rec(nil), h.reqs...)
}

func (h *harness) count() int {
	h.mu.Lock()
	defer h.mu.Unlock()
	return len(h.reqs)
}

func (h *harness) configFile() string { return filepath.Join(h.xdg, "shrt", "config.json") }

// readConfig loads the saved config file: a missing or unreadable file fails the test at
// once, while a file that is not valid JSON is returned as the error.
func (h *harness) readConfig() (Config, error) {
	h.t.Helper()
	b, err := os.ReadFile(h.configFile())
	if err != nil {
		h.t.Fatal(err)
	}
	var cfg Config
	err = json.Unmarshal(b, &cfg)
	return cfg, err
}

// assertBearer checks what every call must look like: the Bearer key and nothing that would
// make the server treat the request as a cookie session.
func assertBearer(t *testing.T, r rec) {
	t.Helper()
	if got := r.Header.Get("Authorization"); got != "Bearer "+testKey {
		t.Errorf("Authorization = %q", got)
	}
	if c := r.Header.Get("Cookie"); c != "" {
		t.Errorf("a Cookie header was sent: %q", c)
	}
	if v := r.Header.Get("X-Requested-With"); v != "" {
		t.Errorf("X-Requested-With was sent: %q (CSRF header is for cookie sessions)", v)
	}
	if !strings.HasPrefix(r.Header.Get("User-Agent"), "shrt/") {
		t.Errorf("User-Agent = %q", r.Header.Get("User-Agent"))
	}
}

const linkJSON = `{"code":"abc123","domain_id":1,"domain":"sho.rt","short_url":"https://sho.rt/abc123",
"url":"https://example.com/long","clicks":7,"created_at":"2030-01-01T00:00:00Z","expires_at":null,
"has_password":false,"max_clicks":null,"uses":0,"flagged":false,"flag_reason":null,"disabled":false,"disabled_reason":null}`

func mustContain(t *testing.T, s string, subs ...string) {
	t.Helper()
	for _, sub := range subs {
		if !strings.Contains(s, sub) {
			t.Errorf("output missing %q:\n%s", sub, s)
		}
	}
}

// assertNoKey fails with msg if the full test key appears in the given output.
func assertNoKey(t *testing.T, msg, output string) {
	t.Helper()
	if strings.Contains(output, testKey) {
		t.Error(msg)
	}
}
