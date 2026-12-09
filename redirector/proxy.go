package main

import (
	"log/slog"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"time"
)

// newAPIProxy returns the reverse proxy for everything the fast path does not answer:
// cache misses, tombstones, expired / flagged / protected / limited links, non-GET methods
// (POST /{code} is the password unlock), bad hosts or codes, and any Redis trouble.
//
// The proxy must be invisible to the API, because the API makes decisions from the
// request: the Host header picks the domain (custom domains!), and the client IP drives the
// per-IP rate limits (login, link unlock).
func newAPIProxy(api *url.URL, log *slog.Logger) *httputil.ReverseProxy {
	return &httputil.ReverseProxy{
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(api)
			// SetURL points the Host header at the API ("api:8000"); restore the client's.
			pr.Out.Host = pr.In.Host
			// Rewrite starts with the X-Forwarded-* headers stripped (so a client cannot
			// inject them by default). Here the inbound values come from nginx, which sets
			// X-Forwarded-For to the real peer address, so we keep them: SetXForwarded then
			// APPENDS our peer (nginx), giving "client, nginx". uvicorn runs with
			// --forwarded-allow-ips='*' and takes the leftmost entry, i.e. the client.
			pr.Out.Header["X-Forwarded-For"] = pr.In.Header["X-Forwarded-For"]
			pr.SetXForwarded()
			// SetXForwarded sets X-Forwarded-Proto from OUR connection (always plain http);
			// nginx's value is the one that describes the client, so keep it when present.
			if proto := pr.In.Header.Get("X-Forwarded-Proto"); proto != "" {
				pr.Out.Header.Set("X-Forwarded-Proto", proto)
			}
			// The request ID (set by ServeHTTP, already validated) follows the request to the
			// API, which logs and echoes the same one.
			if rid := pr.In.Header.Get(requestIDHeader); rid != "" {
				pr.Out.Header.Set(requestIDHeader, rid)
			}
		},
		Transport: newAPITransport(),
		// ServeHTTP already put the request ID on the response; the API echoes the same value
		// and ReverseProxy would APPEND it, so the client would see the header twice.
		ModifyResponse: func(resp *http.Response) error {
			resp.Header.Del(requestIDHeader)
			return nil
		},
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			log.Error("proxy to API failed", "method", r.Method, "path", r.URL.Path, "err", err,
				"request_id", r.Header.Get(requestIDHeader))
			w.WriteHeader(http.StatusBadGateway)
		},
		ErrorLog: slog.NewLogLogger(log.Handler(), slog.LevelError),
	}
}

// newAPITransport is a Transport tuned for one busy upstream.
func newAPITransport() *http.Transport {
	return &http.Transport{
		// Never route the internal hop through an HTTP(S)_PROXY from the environment.
		Proxy: nil,
		DialContext: (&net.Dialer{
			Timeout:   5 * time.Second,
			KeepAlive: 30 * time.Second,
		}).DialContext,
		// The default MaxIdleConnsPerHost is 2: under load nearly every request would open a
		// new TCP connection and close it again, leaving thousands of sockets in TIME_WAIT
		// until ephemeral ports run out (the same failure the README describes for nginx
		// without `keepalive`). Keep a pool as large as nginx's pool towards us.
		MaxIdleConns:        128,
		MaxIdleConnsPerHost: 128,
		// uvicorn closes idle keep-alive connections after 5 s (--timeout-keep-alive's
		// default). If we kept them longer, we could pick a connection the server is closing
		// at that very moment and fail the request (Go retries that only for requests
		// without a body, so a POST unlock would get a 502). Closing first avoids the race.
		IdleConnTimeout:       4 * time.Second,
		ResponseHeaderTimeout: 30 * time.Second,
		ExpectContinueTimeout: time.Second,
	}
}
