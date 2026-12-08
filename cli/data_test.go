package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestExitCodePerStatus(t *testing.T) {
	cases := []struct {
		status int
		want   int
	}{
		{400, exitValidation}, {401, exitAuth}, {403, exitAuth}, {404, exitNotFound},
		{409, exitValidation}, {422, exitValidation}, {429, exitRateLimit},
		{500, exitGeneric}, {502, exitGeneric}, {418, exitGeneric},
	}
	for _, c := range cases {
		h := newHarness(t)
		h.reply(c.status, `{"detail":"nope"}`)
		code, out, errOut := h.run("info", "abc123")
		if code != c.want {
			t.Errorf("HTTP %d: exit %d, want %d", c.status, code, c.want)
		}
		if out != "" {
			t.Errorf("HTTP %d: stdout not empty: %q", c.status, out)
		}
		mustContain(t, errOut, "nope")
	}
}

func TestRateLimitPrintsRetryAfter(t *testing.T) {
	h := newHarness(t)
	h.handler = func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Retry-After", "42")
		w.WriteHeader(429)
		io.WriteString(w, `{"detail":"rate limit exceeded"}`)
	}
	code, _, errOut := h.run("list")
	if code != exitRateLimit {
		t.Errorf("exit %d", code)
	}
	mustContain(t, errOut, "rate limit exceeded", "retry after 42")
	_, _, jsonErr := h.run("list", "--json")
	var e struct {
		Error struct {
			Status     int
			Detail     string
			ExitCode   int    `json:"exit_code"`
			RetryAfter string `json:"retry_after"`
		}
	}
	if err := json.Unmarshal([]byte(jsonErr), &e); err != nil {
		t.Fatalf("stderr is not JSON: %v\n%s", err, jsonErr)
	}
	if e.Error.Status != 429 || e.Error.RetryAfter != "42" || e.Error.ExitCode != 5 {
		t.Errorf("error object = %+v", e.Error)
	}
}

func TestJSONErrorsGoToStderrAsJSON(t *testing.T) {
	h := newHarness(t)
	h.reply(404, `{"detail":"link not found"}`)
	code, out, errOut := h.run("--json", "info", "zzz")
	if code != exitNotFound || out != "" {
		t.Errorf("exit %d stdout %q", code, out)
	}
	var e map[string]map[string]any
	if err := json.Unmarshal([]byte(errOut), &e); err != nil {
		t.Fatalf("not JSON: %s", errOut)
	}
	if e["error"]["detail"] != "link not found" || e["error"]["exit_code"] != 4.0 || e["error"]["status"] != 404.0 {
		t.Errorf("error = %v", e)
	}
	// Usage errors are JSON too, so a wrapper script can always parse stderr.
	_, _, errOut = h.run("--json", "create")
	if !json.Valid([]byte(errOut)) {
		t.Errorf("usage error not JSON: %s", errOut)
	}
}

func TestValidationErrorListIsFlattened(t *testing.T) {
	h := newHarness(t)
	h.reply(422, `{"detail":[{"loc":["body","expires_in_days"],"msg":"Input should be at least 1","type":"x"},{"loc":["body","url"],"msg":"Field required"}]}`)
	code, _, errOut := h.run("create", "https://example.com")
	if code != exitValidation {
		t.Errorf("exit %d", code)
	}
	mustContain(t, errOut, "expires_in_days: Input should be at least 1", "url: Field required")
}

func TestNonJSONErrorBodyFallsBack(t *testing.T) {
	h := newHarness(t)
	h.handler = func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(502)
		io.WriteString(w, "<html>"+strings.Repeat("bad gateway ", 50)+"</html>")
	}
	code, _, errOut := h.run("list")
	if code != exitGeneric {
		t.Errorf("exit %d", code)
	}
	mustContain(t, errOut, "502 Bad Gateway")
	if len(errOut) > 200 {
		t.Errorf("an HTML page was dumped: %d bytes", len(errOut))
	}
}

func TestNetworkFailureIsExit1(t *testing.T) {
	h := newHarness(t)
	h.srv.Close()
	code, _, errOut := h.run("list")
	if code != exitGeneric {
		t.Errorf("exit %d", code)
	}
	mustContain(t, errOut, "request failed")
}

func TestQRWritesFile(t *testing.T) {
	png := []byte("\x89PNG\r\n\x1a\nfake-image-bytes\x00\xff")
	h := newHarness(t)
	h.handler = func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "image/png")
		w.Write(png)
	}
	out := filepath.Join(t.TempDir(), "code.png")
	code, stdout, errOut := h.run("qr", "abc123", "--out", out, "--size", "512")
	if code != 0 {
		t.Fatalf("exit %d %s", code, errOut)
	}
	r := h.only()
	if r.Method != "GET" || r.Path != "/api/v1/links/abc123/qr" {
		t.Errorf("request = %s %s", r.Method, r.Path)
	}
	// Format is inferred from the .png extension.
	if r.RawQuery != "format=png&size=512" {
		t.Errorf("query = %q", r.RawQuery)
	}
	assertBearer(t, r)
	got, err := os.ReadFile(out)
	if err != nil || !bytes.Equal(got, png) {
		t.Errorf("file = %q (%v)", got, err)
	}
	mustContain(t, stdout, "Wrote", "bytes")

	svg := filepath.Join(t.TempDir(), "code.svg")
	h.run("qr", "abc123", "--out", svg, "--domain", "2")
	if q := h.reqs[1].RawQuery; q != "domain_id=2&format=svg" {
		t.Errorf("svg query = %q", q)
	}
	h.run("qr", "abc123", "--out", svg, "--format", "png")
	if q := h.reqs[2].RawQuery; q != "format=png" {
		t.Errorf("explicit format query = %q", q)
	}
}

func TestQRErrors(t *testing.T) {
	h := newHarness(t)
	for _, args := range [][]string{
		{"qr", "abc123"}, {"qr", "abc123", "--out", "x.svg", "--format", "gif"}, {"qr", "abc123", "--out", "x.svg", "--size", "10"},
	} {
		if code, _, _ := h.run(args...); code != exitUsage {
			t.Errorf("%v: exit %d", args, code)
		}
	}
	// A failing call writes no file.
	h.reply(404, `{"detail":"link not found"}`)
	out := filepath.Join(t.TempDir(), "x.svg")
	if code, _, _ := h.run("qr", "nope", "--out", out); code != exitNotFound {
		t.Errorf("exit %d", code)
	}
	if _, err := os.Stat(out); !errors.Is(err, os.ErrNotExist) {
		t.Error("file created for an error response")
	}
}

func TestExportToStdoutAndFile(t *testing.T) {
	csv := "short_url,code,domain,url,clicks,created_at,expires_at\r\nhttps://sho.rt/a,a,sho.rt,https://e.com,1,2030-01-01T00:00:00Z,\r\n"
	h := newHarness(t)
	h.handler = func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/csv; charset=utf-8")
		io.WriteString(w, csv)
	}
	code, out, _ := h.run("export", "--json") // --json must not wrap a CSV stream
	if code != 0 || out != csv {
		t.Errorf("stdout export: exit %d %q", code, out)
	}
	r := h.reqs[0]
	if r.Method != "GET" || r.Path != "/api/v1/links/export.csv" {
		t.Errorf("request = %s %s", r.Method, r.Path)
	}
	assertBearer(t, r)
	file := filepath.Join(t.TempDir(), "links.csv")
	code, out, _ = h.run("export", "--out", file)
	if b, _ := os.ReadFile(file); code != 0 || string(b) != csv {
		t.Errorf("file export: exit %d content %q", code, b)
	}
	mustContain(t, out, "Wrote")
}

func TestExportErrorLeavesNoFile(t *testing.T) {
	h := newHarness(t)
	h.reply(403, `{"detail":"API key lacks the links:read scope"}`)
	file := filepath.Join(t.TempDir(), "links.csv")
	code, _, errOut := h.run("export", "--out", file)
	if code != exitAuth {
		t.Errorf("exit %d", code)
	}
	mustContain(t, errOut, "links:read")
	if _, err := os.Stat(file); !errors.Is(err, os.ErrNotExist) {
		t.Error("an empty file was left behind")
	}
}

// ---- bulk ------------------------------------------------------------------------------

func writeCSV(t *testing.T, content string) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "in.csv")
	if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	return p
}

func TestParseBulkCSV(t *testing.T) {
	in := "\xef\xbb\xbfurl,alias,expires_in_days,max_clicks,domain_id,password\n" +
		"https://a.example,a-one,7,3,2,pw1234\n" + // full row (BOM on the header)
		"https://b.example,,,,,\n" + // only a URL
		"\n" + // blank line is skipped
		",nourl,,,,\n" + // missing URL
		"https://c.example,,abc,,,\n" + // bad number
		"https://d.example,,0,,,\n" + // zero is not positive
		"\"https://e.example/?q=a,b\",quoted,,,,\n" + // comma inside quotes
		"https://f.example,x,1,1,1,pw,extra\n" // too many fields
	rows, err := parseBulkCSV(strings.NewReader(in), 9)
	if err != nil {
		t.Fatal(err)
	}
	if len(rows) != 7 {
		t.Fatalf("got %d rows: %+v", len(rows), rows)
	}
	full := rows[0].Item
	if full["url"] != "https://a.example" || full["alias"] != "a-one" || full["expires_in_days"] != 7 ||
		full["max_clicks"] != 3 || full["domain_id"] != 2 || full["password"] != "pw1234" || rows[0].Err != "" {
		t.Errorf("row 2 = %+v", rows[0])
	}
	// Defaults: --domain applies only where the row has no domain_id; empty cells are omitted.
	if len(rows[1].Item) != 2 || rows[1].Item["domain_id"] != 9 || rows[1].Err != "" {
		t.Errorf("row 3 = %+v", rows[1])
	}
	wantErr := map[int]string{2: "url is empty", 3: "expires_in_days", 4: "expires_in_days", 6: "7 fields"}
	for i, sub := range wantErr {
		if !strings.Contains(rows[i].Err, sub) {
			t.Errorf("row %d err = %q, want to contain %q", i, rows[i].Err, sub)
		}
	}
	if rows[2].Line != 5 {
		t.Errorf("line number = %d, want 5 (blank line counts)", rows[2].Line)
	}
	if rows[5].Err != "" || rows[5].Item["url"] != "https://e.example/?q=a,b" {
		t.Errorf("quoted row = %+v", rows[5])
	}
}

func TestParseBulkCSVHeaderErrors(t *testing.T) {
	for name, in := range map[string]string{
		"empty":      "",
		"no url col": "alias,max_clicks\nx,1\n",
		"unknown":    "url,color\nhttps://a.example,red\n",
		"no rows":    "url\n",
	} {
		if _, err := parseBulkCSV(strings.NewReader(in), 0); err == nil || exitCode(err) != exitUsage {
			t.Errorf("%s: err = %v", name, err)
		}
	}
	if rows, err := parseBulkCSV(strings.NewReader("URL,Alias\nhttps://a.example,abc\n"), 0); err != nil || rows[0].Item["alias"] != "abc" {
		t.Errorf("case-insensitive header: %v %+v", err, rows)
	}
}

func TestBulkSendsGoodRowsAndReportsBadOnes(t *testing.T) {
	h := newHarness(t)
	h.handler = func(w http.ResponseWriter, r *http.Request) {
		var req struct{ Items []map[string]any }
		json.NewDecoder(r.Body).Decode(&req)
		// 2 items sent: the first becomes a link, the second is rejected by the server.
		io.WriteString(w, `{"results":[{"index":0,"ok":true,"link":`+linkJSON+`},`+
			`{"index":1,"ok":false,"error":{"status":409,"detail":"alias already taken"}}],"created":1,"failed":1}`)
	}
	csvFile := writeCSV(t, "url,alias\nhttps://a.example,one\nhttps://b.example,taken\nnot-a-row-with,,,,extra\n,missing\n")
	code, out, errOut := h.run("bulk", csvFile)
	if code != exitValidation {
		t.Errorf("exit %d, want 6 when any row failed (stderr %q)", code, errOut)
	}
	r := h.only()
	if r.Method != "POST" || r.Path != "/api/v1/links/bulk" {
		t.Errorf("request = %s %s", r.Method, r.Path)
	}
	assertBearer(t, r)
	var body struct{ Items []map[string]any }
	if err := json.Unmarshal(r.Body, &body); err != nil {
		t.Fatal(err)
	}
	if len(body.Items) != 2 || body.Items[0]["alias"] != "one" || body.Items[1]["alias"] != "taken" {
		t.Errorf("items = %v (bad rows must not be sent)", body.Items)
	}
	mustContain(t, out, "ok", "https://sho.rt/abc123", "409: alias already taken", "url is empty", "1 created, 3 failed")
	if strings.Contains(out, "FAILED  fields") {
		t.Log(out)
	}
}

func TestBulkJSONReportAndAllGood(t *testing.T) {
	h := newHarness(t)
	h.handler = func(w http.ResponseWriter, r *http.Request) {
		io.WriteString(w, `{"results":[{"index":0,"ok":true,"link":`+linkJSON+`}],"created":1,"failed":0}`)
	}
	code, out, _ := h.run("bulk", writeCSV(t, "url\nhttps://a.example\n"), "--json")
	if code != 0 {
		t.Errorf("exit %d", code)
	}
	var rep struct {
		Results []struct {
			Line int
			OK   bool
			Code string
		}
		Created, Failed int
	}
	if err := json.Unmarshal([]byte(out), &rep); err != nil || rep.Created != 1 || rep.Failed != 0 || rep.Results[0].Code != "abc123" || rep.Results[0].Line != 2 {
		t.Errorf("report = %+v (%v)\n%s", rep, err, out)
	}
}

func TestBulkNoValidRowsSendsNothing(t *testing.T) {
	h := newHarness(t)
	code, out, _ := h.run("bulk", writeCSV(t, "url,max_clicks\n,5\nhttps://x.example,zero\n"))
	if code != exitValidation || h.count() != 0 {
		t.Errorf("exit %d, requests %d", code, h.count())
	}
	mustContain(t, out, "0 created, 2 failed")
}

func TestBulkChunksAtServerLimit(t *testing.T) {
	var sb strings.Builder
	sb.WriteString("url\n")
	for i := 0; i < 250; i++ {
		sb.WriteString("https://example.com/" + strings.Repeat("x", 1) + "\n")
	}
	h := newHarness(t)
	h.handler = func(w http.ResponseWriter, r *http.Request) {
		var req struct{ Items []map[string]any }
		json.NewDecoder(r.Body).Decode(&req)
		var res []string
		for i := range req.Items {
			res = append(res, `{"index":`+itoa(i)+`,"ok":true,"link":`+linkJSON+`}`)
		}
		io.WriteString(w, `{"results":[`+strings.Join(res, ",")+`]}`)
	}
	code, out, e := h.run("bulk", writeCSV(t, sb.String()))
	if code != 0 {
		t.Fatalf("exit %d %s", code, e)
	}
	sizes := []int{}
	for _, r := range h.reqs {
		var b struct{ Items []any }
		json.Unmarshal(r.Body, &b)
		sizes = append(sizes, len(b.Items))
	}
	if len(sizes) != 3 || sizes[0] != 100 || sizes[1] != 100 || sizes[2] != 50 {
		t.Errorf("chunk sizes = %v", sizes)
	}
	mustContain(t, out, "250 created, 0 failed")
}

func itoa(i int) string { b, _ := json.Marshal(i); return string(b) }

func TestBulkServerErrorStopsWithItsExitCode(t *testing.T) {
	h := newHarness(t)
	h.reply(403, `{"detail":"API key lacks the links:write scope"}`)
	code, _, errOut := h.run("bulk", writeCSV(t, "url\nhttps://a.example\n"))
	if code != exitAuth {
		t.Errorf("exit %d", code)
	}
	mustContain(t, errOut, "links:write")
	if code, _, _ := h.run("bulk", "/nonexistent/file.csv"); code != exitUsage {
		t.Errorf("missing file: exit %d", code)
	}
}
