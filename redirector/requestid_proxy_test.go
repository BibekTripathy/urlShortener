package main

import (
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"testing"
)

// The real API echoes the X-Request-ID it was sent. The proxy must not append that to the ID
// the redirector already put on the response: clients would see two (identical) values.
func TestProxiedResponseCarriesOneRequestIDHeader(t *testing.T) {
	f := newFixture(t)
	echo := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-Request-ID", r.Header.Get("X-Request-ID"))
		w.WriteHeader(http.StatusNotFound)
	}))
	t.Cleanup(echo.Close)
	u, _ := url.Parse(echo.URL)
	f.srv.api = newAPIProxy(u, slog.New(slog.NewJSONHandler(&f.logs, nil)))
	w := f.do("GET", "/missing", "sho.rt", withID(goodID), "")
	if got := w.Header().Values("X-Request-ID"); len(got) != 1 || got[0] != goodID {
		t.Errorf("X-Request-ID values = %q, want exactly [%q]", got, goodID)
	}
}
