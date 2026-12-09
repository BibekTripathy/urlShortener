package main

import (
	"strings"
	"testing"
)

// The key goes out in an Authorization header on every call, so a plain-http base URL to a
// remote host sends it readable to everyone on the path. Loopback (dev servers, the test
// harness) is exempt; https is fine.
func TestWarnsWhenTheKeyWouldTravelOverPlainHTTP(t *testing.T) {
	h := newHarness(t)
	h.env["SHRT_BASE_URL"] = "http://shrt.invalid" // never resolves: only the warning matters
	_, _, errOut := h.run("list")
	mustContain(t, errOut, "warning", "plain HTTP")
	if strings.Contains(errOut, testKey) {
		t.Error("the key was printed")
	}
}

func TestNoCleartextWarningForLoopbackOrHTTPS(t *testing.T) {
	h := newHarness(t) // base URL is http://127.0.0.1:port
	h.reply(200, `{"items":[],"total":0}`)
	if _, _, errOut := h.run("list"); strings.Contains(errOut, "plain HTTP") {
		t.Errorf("loopback warned: %s", errOut)
	}
	for _, base := range []string{"https://sho.rt", "http://localhost:8000", "http://[::1]:8000"} {
		if a := cleartextHost(base); a != "" {
			t.Errorf("%s flagged as cleartext (%q)", base, a)
		}
	}
	if a := cleartextHost("http://sho.rt"); a != "sho.rt" {
		t.Errorf("http://sho.rt not flagged: %q", a)
	}
}
