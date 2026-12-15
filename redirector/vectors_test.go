package main

// The shared test vectors in ../testdata are the contract between this service and the
// Python API: backend/tests/test_shared_vectors.py checks the SAME files against the real
// Python functions, so neither side can drift without a red test.

import (
	"encoding/json"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func loadVectors(t *testing.T, name string, v any) {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "testdata", name))
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(raw, v); err != nil {
		t.Fatalf("%s: %v", name, err)
	}
}

// latin1Bytes encodes a vector string as the raw bytes it stands for: one byte per
// character, the inverse of the latin-1 decoding Starlette applies.
func latin1Bytes(t *testing.T, s string) string {
	t.Helper()
	b := make([]byte, 0, len(s))
	for _, r := range s {
		if r > 0xff {
			t.Fatalf("vector %q has a character outside latin-1", s)
		}
		b = append(b, byte(r))
	}
	return string(b)
}

// show prints an optional string; nil (Python's None) is distinct from "".
func show(s *string) string {
	if s == nil {
		return "<nil>"
	}
	return *s
}

// orEmpty is the header value Go sees: a missing header (null in the vectors) reads as "".
func orEmpty(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

func TestUserAgentVectors(t *testing.T) {
	var file struct {
		Vectors []struct {
			Name                string
			UA                  *string
			Device, Browser, OS string
		}
	}
	loadVectors(t, "useragent_vectors.json", &file)
	if len(file.Vectors) < 50 {
		t.Fatalf("only %d user agent vectors loaded", len(file.Vectors))
	}
	for _, v := range file.Vectors {
		got := parseUA(orEmpty(v.UA))
		want := userAgent{v.Device, v.Browser, v.OS}
		if got != want {
			t.Errorf("%s: parseUA(%q) = %v, want %v", v.Name, show(v.UA), got, want)
		}
	}
}

type redirectVectors struct {
	Host []struct {
		Name string
		Raw  *string
		Host string
	}
	Click []struct {
		Name         string
		Query        string
		Referer      *string
		Source       *string
		ReferrerHost *string `json:"referrer_host"`
	}
	Location []struct{ URL, Location string }
	Cache    []struct {
		Name     string
		Raw      string
		FastPath bool `json:"fast_path"`
	}
	Event []struct {
		JSON         string
		LinkID       int64 `json:"link_id"`
		TS           float64
		Device       string
		Browser      string
		OS           string
		ReferrerHost *string `json:"referrer_host"`
		Source       *string
	}
	ShortCodes []struct {
		Code  string
		Valid bool
	} `json:"short_codes"`
	RedisKeys struct {
		LinkKeys []struct{ Host, Code, Key string } `json:"link_keys"`
		Events   string                             `json:"click_events"`
		Pending  string                             `json:"click_pending"`
	} `json:"redis_keys"`
	PythonWhitespace []rune `json:"python_whitespace"`
}

func loadRedirectVectors(t *testing.T) redirectVectors {
	var v redirectVectors
	loadVectors(t, "redirect_vectors.json", &v)
	return v
}

func TestShortCodeVectors(t *testing.T) {
	v := loadRedirectVectors(t)
	if len(v.ShortCodes) < 20 {
		t.Fatalf("only %d short code vectors loaded", len(v.ShortCodes))
	}
	for _, c := range v.ShortCodes {
		if got := isShortCode(c.Code); got != c.Valid {
			t.Errorf("isShortCode(%q) = %v, want %v", c.Code, got, c.Valid)
		}
	}
}

func TestRedisKeyVectors(t *testing.T) {
	v := loadRedirectVectors(t).RedisKeys
	if len(v.LinkKeys) < 2 || v.Events == "" || v.Pending == "" {
		t.Fatalf("redis key vectors not loaded: %+v", v)
	}
	for _, k := range v.LinkKeys {
		if got := cacheKey(k.Host, k.Code); got != k.Key {
			t.Errorf("cacheKey(%q, %q) = %q, want %q", k.Host, k.Code, got, k.Key)
		}
	}
	if clickEventsKey != v.Events || clickPendingKey != v.Pending {
		t.Errorf("click keys = %q, %q; want %q, %q", clickEventsKey, clickPendingKey, v.Events, v.Pending)
	}
}

func TestHostVectors(t *testing.T) {
	for _, v := range loadRedirectVectors(t).Host {
		raw := latin1Bytes(t, orEmpty(v.Raw))
		if got := requestHost(raw); got != v.Host {
			t.Errorf("%s: requestHost(%q) = %q, want %q", v.Name, raw, got, v.Host)
		}
	}
}

func TestClickVectors(t *testing.T) {
	for _, v := range loadRedirectVectors(t).Click {
		r := httptest.NewRequest("GET", "/abc", nil)
		r.URL.RawQuery = latin1Bytes(t, v.Query)
		if v.Referer != nil {
			r.Header.Set("Referer", latin1Bytes(t, *v.Referer))
		}
		e := newClickEvent(1, r, time.Now())
		if show(e.Source) != show(v.Source) || show(e.ReferrerHost) != show(v.ReferrerHost) {
			t.Errorf("%s: query %q referer %q: got source %q host %q, want %q %q", v.Name,
				v.Query, show(v.Referer), show(e.Source), show(e.ReferrerHost),
				show(v.Source), show(v.ReferrerHost))
		}
	}
}

func TestLocationVectors(t *testing.T) {
	for _, v := range loadRedirectVectors(t).Location {
		if got := quoteLocation(v.URL); got != v.Location {
			t.Errorf("quoteLocation(%q) = %q, want %q", v.URL, got, v.Location)
		}
	}
}

func TestCacheContractVectors(t *testing.T) {
	now := time.Date(2026, 12, 7, 12, 0, 0, 0, time.UTC)
	for _, v := range loadRedirectVectors(t).Cache {
		l, err := decodeCachedLink([]byte(v.Raw))
		if got := err == nil && l.servable(now); got != v.FastPath {
			t.Errorf("%s: %s: fast path = %v (decode err %v), want %v", v.Name, v.Raw, got, err, v.FastPath)
		}
	}
}

// The click event JSON must be byte-identical to ClickEvent.dumps() for ASCII values, so a
// reader of the Redis list cannot tell which process wrote an event.
func TestClickEventWireFormat(t *testing.T) {
	for _, v := range loadRedirectVectors(t).Event {
		got, err := json.Marshal(clickEvent{v.LinkID, v.TS, v.Device, v.Browser, v.OS, v.ReferrerHost, v.Source})
		if err != nil {
			t.Fatal(err)
		}
		if string(got) != v.JSON {
			t.Errorf("got  %s\nwant %s", got, v.JSON)
		}
	}
}

func TestPythonWhitespaceSet(t *testing.T) {
	want := map[rune]bool{}
	for _, r := range loadRedirectVectors(t).PythonWhitespace {
		want[r] = true
	}
	if len(want) < 20 {
		t.Fatalf("only %d whitespace code points loaded", len(want))
	}
	for r := rune(0); r <= 0x10ffff; r++ {
		if isPySpace(r) != want[r] {
			t.Errorf("isPySpace(%U) = %v, Python says %v", r, isPySpace(r), want[r])
		}
	}
}

// testdata/request_id_vectors.json is shared with backend/tests/test_request_id.py: the
// same strings must be valid (kept) on both sides and invalid (replaced) on both.
func TestRequestIDVectors(t *testing.T) {
	var v struct{ Valid, Invalid []string }
	loadVectors(t, "request_id_vectors.json", &v)
	if len(v.Valid) < 5 || len(v.Invalid) < 5 {
		t.Fatalf("too few request ID vectors: %d valid, %d invalid", len(v.Valid), len(v.Invalid))
	}
	for _, id := range v.Valid {
		if !validRequestID(id) {
			t.Errorf("validRequestID(%q) = false, want true", id)
		}
	}
	for _, id := range v.Invalid {
		if validRequestID(id) {
			t.Errorf("validRequestID(%q) = true, want false", id)
		}
	}
}
