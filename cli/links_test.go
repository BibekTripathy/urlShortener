package main

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestCreateSendsBearerAndBody(t *testing.T) {
	h := newHarness(t)
	h.reply(201, linkJSON)
	h.stdin = "s3cret pass\n"
	code, out, errOut := h.run("create", "https://example.com/long",
		"--alias", "my-alias", "--expires-in", "30", "--max-clicks", "5", "--domain", "3", "--password-stdin")
	if code != 0 {
		t.Fatalf("exit %d, stderr %q", code, errOut)
	}
	r := h.only()
	if r.Method != "POST" || r.Path != "/api/v1/links" || r.RawQuery != "" {
		t.Errorf("request = %s %s?%s", r.Method, r.Path, r.RawQuery)
	}
	assertBearer(t, r)
	if ct := r.Header.Get("Content-Type"); ct != "application/json" {
		t.Errorf("Content-Type = %q", ct)
	}
	want := map[string]any{
		"url": "https://example.com/long", "alias": "my-alias", "expires_in_days": 30.0,
		"max_clicks": 5.0, "domain_id": 3.0, "password": "s3cret pass",
	}
	got := r.JSON(t)
	if len(got) != len(want) {
		t.Errorf("body = %v", got)
	}
	for k, v := range want {
		if got[k] != v {
			t.Errorf("body[%s] = %v, want %v", k, got[k], v)
		}
	}
	mustContain(t, out, "https://sho.rt/abc123", "abc123", "https://example.com/long")
	if strings.Contains(out, "s3cret") {
		t.Error("the password was echoed")
	}
}

func TestCreateMinimalBodyOnlyHasURL(t *testing.T) {
	h := newHarness(t)
	h.reply(201, linkJSON)
	if code, _, e := h.run("create", "https://example.com"); code != 0 {
		t.Fatal(e)
	}
	if got := h.only().JSON(t); len(got) != 1 || got["url"] != "https://example.com" {
		t.Errorf("body = %v", got)
	}
}

func TestFlagsMayFollowThePositional(t *testing.T) {
	h := newHarness(t)
	h.reply(201, linkJSON)
	if code, _, e := h.run("create", "https://example.com", "--alias", "x-y-z", "--json"); code != 0 {
		t.Fatal(e)
	}
	if h.only().JSON(t)["alias"] != "x-y-z" {
		t.Error("alias after the URL was ignored")
	}
}

func TestPasswordStdinReadsOneLineAndStripsNewline(t *testing.T) {
	h := newHarness(t)
	h.reply(201, linkJSON)
	h.stdin = "first line\r\nsecond line\n"
	if code, _, e := h.run("create", "https://example.com", "--password-stdin"); code != 0 {
		t.Fatal(e)
	}
	if got := h.only().JSON(t)["password"]; got != "first line" {
		t.Errorf("password = %q", got)
	}
}

func TestPasswordStdinHiddenPromptOnTerminal(t *testing.T) {
	h := newHarness(t)
	h.reply(201, linkJSON)
	h.tty, h.secret = true, "typed-secret"
	code, out, errOut := h.run("create", "https://example.com", "--password-stdin")
	if code != 0 {
		t.Fatal(errOut)
	}
	if h.only().JSON(t)["password"] != "typed-secret" {
		t.Error("terminal password not used")
	}
	if strings.Contains(out+errOut, "typed-secret") {
		t.Error("typed password echoed")
	}
	mustContain(t, errOut, "Link password:") // the prompt goes to stderr, not into piped stdout
}

func TestPasswordStdinEmptyIsUsageError(t *testing.T) {
	h := newHarness(t)
	h.stdin = "\n"
	code, _, _ := h.run("create", "https://example.com", "--password-stdin")
	if code != exitUsage || h.count() != 0 {
		t.Errorf("code %d, requests %d", code, h.count())
	}
}

func TestCreateJSONPassesServerObjectThrough(t *testing.T) {
	h := newHarness(t)
	h.reply(201, strings.Replace(linkJSON, `"clicks":7`, `"clicks":7,"future_field":"kept"`, 1))
	code, out, _ := h.run("--json", "create", "https://example.com")
	if code != 0 {
		t.Fatal(code)
	}
	var m map[string]any
	if err := json.Unmarshal([]byte(out), &m); err != nil {
		t.Fatalf("stdout is not JSON: %v\n%s", err, out)
	}
	if m["code"] != "abc123" || m["future_field"] != "kept" {
		t.Errorf("object = %v", m)
	}
	if strings.Contains(out, "short url") {
		t.Error("table text leaked into --json output")
	}
}

func TestTableAndJSONOutputDiffer(t *testing.T) {
	h := newHarness(t)
	h.reply(200, `{"items":[`+linkJSON+`],"total":41}`)
	_, table, _ := h.run("list")
	mustContain(t, table, "CODE", "SHORT URL", "CLICKS", "abc123", "1 of 41 links")
	_, js, _ := h.run("list", "--json")
	var m struct {
		Items []map[string]any
		Total int
	}
	if err := json.Unmarshal([]byte(js), &m); err != nil || m.Total != 41 || len(m.Items) != 1 {
		t.Fatalf("bad --json output: %v\n%s", err, js)
	}
	if strings.Contains(js, "SHORT URL") {
		t.Error("table header in JSON mode")
	}
}

func TestListQuery(t *testing.T) {
	h := newHarness(t)
	h.reply(200, `{"items":[],"total":0}`)
	if code, _, e := h.run("list", "--limit", "50", "--offset", "100"); code != 0 {
		t.Fatal(e)
	}
	r := h.only()
	if r.Method != "GET" || r.Path != "/api/v1/links" || r.RawQuery != "limit=50&offset=100" {
		t.Errorf("request = %s %s?%s", r.Method, r.Path, r.RawQuery)
	}
	assertBearer(t, r)
	if r.Header.Get("Content-Type") != "" || len(r.Body) != 0 {
		t.Error("a GET carried a body")
	}
}

func TestListLimitValidatedLocally(t *testing.T) {
	h := newHarness(t)
	for _, l := range []string{"0", "101", "-1"} {
		if code, _, _ := h.run("list", "--limit", l); code != exitUsage {
			t.Errorf("limit %s: exit %d", l, code)
		}
	}
	if h.count() != 0 {
		t.Error("an invalid limit reached the server")
	}
}

func TestInfoPathEscapingAndDomainParam(t *testing.T) {
	h := newHarness(t)
	h.reply(200, linkJSON)
	code, out, _ := h.run("info", "abc123", "--domain", "4")
	if code != 0 {
		t.Fatal(code)
	}
	r := h.only()
	if r.Method != "GET" || r.Path != "/api/v1/links/abc123" || r.RawQuery != "domain_id=4" {
		t.Errorf("request = %s %s?%s", r.Method, r.Path, r.RawQuery)
	}
	assertBearer(t, r)
	mustContain(t, out, "short url", "https://sho.rt/abc123", "clicks", "7", "password", "no")

	// A code with URL metacharacters must stay one path segment (decoded by the server).
	h2 := newHarness(t)
	h2.reply(200, linkJSON)
	h2.run("info", "a/b?c")
	if p := h2.only(); p.Path != "/api/v1/links/a/b?c" || p.RawQuery != "" {
		t.Errorf("path = %q query = %q", p.Path, p.RawQuery)
	}
}

func TestEditBodies(t *testing.T) {
	cases := []struct {
		name  string
		args  []string
		stdin string
		want  map[string]any
	}{
		{"url", []string{"--url", "https://new.example"}, "", map[string]any{"url": "https://new.example"}},
		{"expiry", []string{"--expires-at", "2031-02-03T04:05:06+02:00"}, "", map[string]any{"expires_at": "2031-02-03T02:05:06Z"}},
		{"no expiry is explicit null", []string{"--no-expiry"}, "", map[string]any{"expires_at": nil}},
		{"max clicks", []string{"--max-clicks", "9"}, "", map[string]any{"max_clicks": 9.0}},
		{"no max clicks is explicit null", []string{"--no-max-clicks"}, "", map[string]any{"max_clicks": nil}},
		{"password", []string{"--password-stdin"}, "newpass\n", map[string]any{"password": "newpass"}},
		{"remove password is explicit null", []string{"--remove-password"}, "", map[string]any{"password": nil}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			h := newHarness(t)
			h.reply(200, linkJSON)
			h.stdin = c.stdin
			code, _, e := h.run(append([]string{"edit", "abc123"}, c.args...)...)
			if code != 0 {
				t.Fatalf("exit %d: %s", code, e)
			}
			r := h.only()
			if r.Method != "PATCH" || r.Path != "/api/v1/links/abc123" {
				t.Errorf("request = %s %s", r.Method, r.Path)
			}
			assertBearer(t, r)
			got := r.JSON(t)
			if len(got) != len(c.want) {
				t.Errorf("body = %v, want %v", got, c.want)
			}
			for k, v := range c.want {
				if gv, ok := got[k]; !ok || gv != v {
					t.Errorf("body[%s] = %v (present %v), want %v", k, gv, ok, v)
				}
			}
		})
	}
}

func TestEditUsageErrors(t *testing.T) {
	for _, args := range [][]string{
		{"edit", "abc123"},
		{"edit", "abc123", "--no-expiry", "--expires-at", "2031-01-01T00:00:00Z"},
		{"edit", "abc123", "--max-clicks", "3", "--no-max-clicks"},
		{"edit", "abc123", "--expires-at", "tomorrow"},
		{"edit", "abc123", "--max-clicks", "0"},
		{"edit", "abc123", "--password-stdin", "--remove-password"},
		{"edit"},
	} {
		h := newHarness(t)
		h.stdin = "x\n"
		if code, _, _ := h.run(args...); code != exitUsage {
			t.Errorf("%v: exit %d", args, code)
		}
		if h.count() != 0 {
			t.Errorf("%v: reached the server", args)
		}
	}
}

func TestDelete(t *testing.T) {
	h := newHarness(t)
	h.reply(204, "")
	code, out, _ := h.run("delete", "abc123", "--domain", "2")
	if code != 0 {
		t.Fatal(code)
	}
	r := h.only()
	if r.Method != "DELETE" || r.Path != "/api/v1/links/abc123" || r.RawQuery != "domain_id=2" {
		t.Errorf("request = %s %s?%s", r.Method, r.Path, r.RawQuery)
	}
	assertBearer(t, r)
	mustContain(t, out, "Deleted abc123")
	_, js, _ := h.run("delete", "abc123", "--json")
	mustContain(t, js, `"deleted": "abc123"`)
}

func TestStats(t *testing.T) {
	body := `{"code":"abc123","days":30,"total":12,"bots":3,"by_day":[{"date":"2030-01-01","count":5},{"date":"2030-01-02","count":7}],
"referrers":[{"name":"news.example","count":8}],"devices":[{"name":"mobile","count":4}],"browsers":[],"os":[{"name":"Android","count":4}],"sources":[]}`
	h := newHarness(t)
	h.reply(200, body)
	code, out, _ := h.run("stats", "abc123", "--days", "30")
	if code != 0 {
		t.Fatal(code)
	}
	r := h.only()
	if r.Method != "GET" || r.Path != "/api/v1/links/abc123/stats" || r.RawQuery != "days=30" {
		t.Errorf("request = %s %s?%s", r.Method, r.Path, r.RawQuery)
	}
	assertBearer(t, r)
	mustContain(t, out, "12 human clicks in the last 30 days", "3 bot clicks", "2030-01-02", "news.example", "Android")
	if strings.Contains(out, "BROWSERS") {
		t.Error("empty section printed")
	}
	_, js, _ := h.run("stats", "abc123", "--json")
	var m map[string]any
	if err := json.Unmarshal([]byte(js), &m); err != nil || m["total"] != 12.0 {
		t.Errorf("bad JSON: %v %s", err, js)
	}
	if code, _, _ := h.run("stats", "abc123", "--days", "14"); code != exitUsage {
		t.Errorf("--days 14: exit %d", code)
	}
}

func TestHelpAndUsage(t *testing.T) {
	h := newHarness(t)
	if code, out, _ := h.run("help"); code != 0 || !strings.Contains(out, "exit codes") {
		t.Errorf("help: %d %q", code, out)
	}
	if code, out, _ := h.run("create", "-h"); code != 0 || !strings.Contains(out, "--alias") {
		t.Errorf("create -h: %d %q", code, out)
	}
	if code, out, _ := h.run("version"); code != 0 || !strings.Contains(out, "shrt dev") {
		t.Errorf("version: %d %q", code, out)
	}
	for _, args := range [][]string{{}, {"nope"}, {"auth"}, {"auth", "nope"}, {"create"}, {"create", "a", "b"}, {"create", "x", "--bogus"}, {"--bogus"}} {
		if code, _, _ := h.run(args...); code != exitUsage {
			t.Errorf("%v: exit %d, want 2", args, code)
		}
	}
	if h.count() != 0 {
		t.Error("usage errors reached the server")
	}
}
