package main

import (
	"encoding/json"
	"errors"
	"os"
	"runtime"
	"strings"
	"testing"
)

func TestLoginReadsKeyFromStdinVerifiesAndSaves(t *testing.T) {
	h := newHarness(t)
	h.reply(200, `{"items":[],"total":0}`)
	delete(h.env, "SHRT_API_KEY")
	h.stdin = testKey + "\n"
	code, out, errOut := h.run("auth", "login")
	if code != 0 {
		t.Fatalf("exit %d: %s", code, errOut)
	}
	r := h.only()
	if r.Method != "GET" || r.Path != "/api/v1/links" || r.RawQuery != "limit=1" {
		t.Errorf("verification call = %s %s?%s", r.Method, r.Path, r.RawQuery)
	}
	assertBearer(t, r)
	if strings.Contains(out+errOut, testKey) {
		t.Error("the full key was printed")
	}
	var cfg Config
	b, err := os.ReadFile(h.configFile())
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(b, &cfg); err != nil || cfg.APIKey != testKey || cfg.BaseURL != h.srv.URL {
		t.Errorf("config = %+v (%v)", cfg, err)
	}
}

// The key must never come from argv (shell history, `ps`): extra arguments are refused, so
// pasting the key after `login` fails instead of being used, and nothing is sent.
func TestLoginRefusesKeyOnTheCommandLine(t *testing.T) {
	h := newHarness(t)
	delete(h.env, "SHRT_API_KEY")
	code, out, errOut := h.run("auth", "login", testKey)
	if code != exitUsage || h.count() != 0 {
		t.Errorf("exit %d, requests %d", code, h.count())
	}
	if strings.Contains(out+errOut, testKey) {
		t.Error("the key from argv was echoed back")
	}
	if _, err := os.Stat(h.configFile()); err == nil {
		t.Error("config was written")
	}
	if code, _, _ := h.run("auth", "login", "--key", testKey); code != exitUsage {
		t.Errorf("--key flag exists? exit %d", code)
	}
}

func TestLoginHiddenPromptOnTerminal(t *testing.T) {
	h := newHarness(t)
	h.reply(200, `{"items":[],"total":0}`)
	h.tty, h.secret = true, testKey
	h.stdin = "ignored: a terminal is read through ReadPassword"
	code, out, errOut := h.run("auth", "login")
	if code != 0 {
		t.Fatalf("exit %d: %s", code, errOut)
	}
	mustContain(t, errOut, "API key:")
	if strings.Contains(out+errOut, testKey) {
		t.Error("key echoed")
	}
	assertBearer(t, h.only())
}

func TestLoginRejectsMalformedKeyWithoutARequest(t *testing.T) {
	h := newHarness(t)
	h.stdin = "shrt_0123abcd\n"
	code, out, errOut := h.run("auth", "login")
	if code != exitUsage || h.count() != 0 {
		t.Errorf("exit %d requests %d", code, h.count())
	}
	if strings.Contains(out+errOut, "0123abcd") {
		t.Error("typed value echoed")
	}
	h.stdin = ""
	if code, _, _ := h.run("auth", "login"); code != exitUsage {
		t.Errorf("empty stdin: exit %d", code)
	}
}

func TestLoginDoesNotSaveAKeyTheServerRejects(t *testing.T) {
	h := newHarness(t)
	h.reply(401, `{"detail":"invalid or expired API key"}`)
	h.stdin = testKey + "\n"
	code, _, errOut := h.run("auth", "login")
	if code != exitAuth {
		t.Errorf("exit %d", code)
	}
	mustContain(t, errOut, "key not saved", "401")
	if _, err := os.Stat(h.configFile()); !errors.Is(err, os.ErrNotExist) {
		t.Error("config written for a rejected key")
	}
}

func TestConfigPermissions(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("POSIX modes")
	}
	h := newHarness(t)
	h.reply(200, `{"items":[],"total":0}`)
	h.stdin = testKey + "\n"
	if code, _, e := h.run("auth", "login"); code != 0 {
		t.Fatal(e)
	}
	fi, err := os.Stat(h.configFile())
	if err != nil {
		t.Fatal(err)
	}
	if fi.Mode().Perm() != 0o600 {
		t.Errorf("config mode = %v, want 0600", fi.Mode().Perm())
	}
	di, _ := os.Stat(h.xdg + "/shrt")
	if di.Mode().Perm() != 0o700 {
		t.Errorf("config dir mode = %v, want 0700", di.Mode().Perm())
	}
	// A rewrite (second login) must not loosen the mode.
	h.stdin = testKey + "\n"
	if code, _, e := h.run("auth", "login"); code != 0 {
		t.Fatal(e)
	}
	if fi, _ := os.Stat(h.configFile()); fi.Mode().Perm() != 0o600 {
		t.Errorf("mode after rewrite = %v", fi.Mode().Perm())
	}
	if m, _ := os.ReadDir(h.xdg + "/shrt"); len(m) != 1 {
		t.Errorf("temp files left behind: %v", m)
	}
}

func TestSavedConfigIsUsedWhenNoEnv(t *testing.T) {
	h := newHarness(t)
	h.reply(200, `{"items":[],"total":0}`)
	cfg := Config{APIKey: testKey, BaseURL: h.srv.URL + "/"} // trailing slash is normalised
	if err := saveConfig(func(k string) string { return h.env[k] }, cfg); err != nil {
		t.Fatal(err)
	}
	delete(h.env, "SHRT_API_KEY")
	delete(h.env, "SHRT_BASE_URL")
	if code, _, e := h.run("list"); code != 0 {
		t.Fatal(e)
	}
	r := h.only()
	assertBearer(t, r)
	if r.Path != "/api/v1/links" {
		t.Errorf("path = %q", r.Path)
	}
}

func TestEnvOverridesConfigAndFlagOverridesEnv(t *testing.T) {
	cfgSrv := newHarness(t) // the "config file" server: must not be used
	envSrv := newHarness(t)
	flagSrv := newHarness(t)
	for _, s := range []*harness{cfgSrv, envSrv, flagSrv} {
		s.reply(200, `{"items":[],"total":0}`)
	}
	otherKey := "shrt_deadbeef_" + strings.Repeat("Z", 43)
	getenv := func(k string) string { return envSrv.env[k] }
	if err := saveConfig(getenv, Config{APIKey: otherKey, BaseURL: cfgSrv.srv.URL}); err != nil {
		t.Fatal(err)
	}
	// Env beats the config file: both key and base URL.
	if code, _, e := envSrv.run("list"); code != 0 {
		t.Fatal(e)
	}
	assertBearer(t, envSrv.only())
	if cfgSrv.count() != 0 {
		t.Error("config-file server was used despite the env override")
	}
	// --base-url beats SHRT_BASE_URL.
	envSrv.env["SHRT_API_KEY"] = testKey
	if code, _, e := envSrv.run("list", "--base-url", flagSrv.srv.URL); code != 0 {
		t.Fatal(e)
	}
	assertBearer(t, flagSrv.only())
	if envSrv.count() != 1 {
		t.Errorf("env server got %d requests, want only the first", envSrv.count())
	}
	// Global flag position before the command works too.
	if code, _, e := envSrv.run("--base-url", flagSrv.srv.URL, "list"); code != 0 {
		t.Fatal(e)
	}
	if flagSrv.count() != 2 {
		t.Errorf("flagSrv got %d", flagSrv.count())
	}
}

func TestLogoutRemovesKeyKeepsBaseURL(t *testing.T) {
	h := newHarness(t)
	getenv := func(k string) string { return h.env[k] }
	if err := saveConfig(getenv, Config{APIKey: testKey, BaseURL: h.srv.URL}); err != nil {
		t.Fatal(err)
	}
	if code, _, e := h.run("auth", "logout"); code != 0 {
		t.Fatal(e)
	}
	b, _ := os.ReadFile(h.configFile())
	if strings.Contains(string(b), "shrt_") || !strings.Contains(string(b), h.srv.URL) {
		t.Errorf("config after logout: %s", b)
	}
	delete(h.env, "SHRT_API_KEY")
	code, _, errOut := h.run("list")
	if code != exitAuth || h.count() != 0 {
		t.Errorf("exit %d, requests %d", code, h.count())
	}
	mustContain(t, errOut, "not logged in")
}

func TestMissingConfigurationErrors(t *testing.T) {
	h := newHarness(t)
	delete(h.env, "SHRT_BASE_URL")
	if code, _, _ := h.run("list"); code != exitUsage {
		t.Errorf("no base URL: exit %d, want 2", code)
	}
	h.env["SHRT_BASE_URL"] = "not a url"
	if code, _, _ := h.run("list"); code != exitUsage {
		t.Errorf("bad base URL: exit %d, want 2", code)
	}
	h.env["SHRT_BASE_URL"] = h.srv.URL
	delete(h.env, "SHRT_API_KEY")
	if code, _, _ := h.run("list"); code != exitAuth {
		t.Errorf("no key: exit %d, want 3", code)
	}
}

func TestMaskKey(t *testing.T) {
	got := maskKey("bad key " + testKey + " and shrt_12ab")
	if strings.Contains(got, "ABCDEF") || !strings.Contains(got, "shrt_0123abcd_***") {
		t.Errorf("maskKey = %q", got)
	}
}

func TestKeyNeverAppearsInErrors(t *testing.T) {
	h := newHarness(t)
	// A server that echoes the key back in its error text, and a 422 list that does too.
	h.reply(400, `{"detail":"bad credentials `+testKey+`"}`)
	code, out, errOut := h.run("list")
	if code != exitValidation {
		t.Errorf("exit %d", code)
	}
	if strings.Contains(out+errOut, testKey) || strings.Contains(out+errOut, "ABCDEFGH") {
		t.Errorf("key leaked:\n%s%s", out, errOut)
	}
	_, _, errOut = h.run("list", "--json")
	if strings.Contains(errOut, "ABCDEFGH") {
		t.Errorf("key leaked in JSON error: %s", errOut)
	}
	// And a transport error: the URL (with a key-shaped path) is part of net/http's message.
	h.env["SHRT_BASE_URL"] = "http://127.0.0.1:1/" + testKey
	_, _, errOut = h.run("list")
	if strings.Contains(errOut, "ABCDEFGH") {
		t.Errorf("key leaked in a network error: %s", errOut)
	}
}
