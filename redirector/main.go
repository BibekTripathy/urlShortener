// Command redirector is the Docker deploy's fast path for short-link redirects.
//
// nginx sends every short-code path (/[A-Za-z0-9_-]{3,32}) here. A GET for a live, plain
// link found in the shared Redis cache is answered directly (302, click buffered in Redis);
// everything else is reverse-proxied to the Python API, which stays the single source of
// truth (it owns the database, writes the cache, and flushes the click buffer).
// See README "Architecture" and "Performance".
//
// Configuration (environment):
//
//	LISTEN_ADDR    address to serve on                    default :8080
//	API_URL        the Python API                         default http://localhost:8000
//	REDIS_URL      the Redis the API uses                 default redis://localhost:6379/0
//	REDIS_TIMEOUT  per-operation Redis budget (Go format) default 100ms
//	CLICK_EVENTS_MAX  cap of the Redis click-event list    default 100000
//
// Logs are JSON lines on stdout. Every request carries an X-Request-ID (the valid inbound one,
// else a fresh random one), forwarded to the API and echoed in the response; the warn / error
// lines include it as `request_id`, so one ID finds a request in nginx, here and in Python.
//
// `redirector -healthcheck` calls this process's /healthz and exits 0 or 1. The runtime
// image (distroless) has no shell or curl, so the binary is its own health probe.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"github.com/redis/go-redis/v9"
)

type config struct {
	listenAddr   string
	apiURL       *url.URL
	redisURL     string
	redisTimeout time.Duration

	clickEventsMax int64
}

const defaultClickEventsMax = 100000 // same default as the Python setting click_events_max

func loadConfig() (config, error) {
	c := config{
		listenAddr: getenv("LISTEN_ADDR", ":8080"),
		redisURL:   getenv("REDIS_URL", "redis://localhost:6379/0"),
	}
	api, err := url.Parse(getenv("API_URL", "http://localhost:8000"))
	if err != nil || api.Scheme == "" || api.Host == "" {
		return c, fmt.Errorf("API_URL must be an absolute URL like http://api:8000 (got %q)", os.Getenv("API_URL"))
	}
	c.apiURL = api
	if c.redisTimeout, err = time.ParseDuration(getenv("REDIS_TIMEOUT", "100ms")); err != nil || c.redisTimeout <= 0 {
		return c, fmt.Errorf("REDIS_TIMEOUT must be a positive duration like 100ms (got %q)", os.Getenv("REDIS_TIMEOUT"))
	}
	if c.clickEventsMax, err = strconv.ParseInt(getenv("CLICK_EVENTS_MAX", strconv.Itoa(defaultClickEventsMax)), 10, 64); err != nil || c.clickEventsMax <= 0 {
		return c, fmt.Errorf("CLICK_EVENTS_MAX must be a positive integer like 100000 (got %q)", os.Getenv("CLICK_EVENTS_MAX"))
	}
	return c, nil
}

func getenv(key, def string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return def
}

// newRedisClient builds a client that fails fast. A slow or unreachable Redis must turn
// into "proxy to Python" within REDIS_TIMEOUT, not into a hung redirect, so: short timeouts
// everywhere, deadlines taken from the request context, no retries, one dial attempt.
func newRedisClient(rawURL string, timeout time.Duration) (*redis.Client, error) {
	opts, err := redis.ParseURL(rawURL)
	if err != nil {
		return nil, fmt.Errorf("REDIS_URL: %w", err)
	}
	opts.DialTimeout = timeout
	opts.ReadTimeout = timeout
	opts.WriteTimeout = timeout
	opts.PoolTimeout = timeout // waiting for a free connection counts against the budget too
	opts.ContextTimeoutEnabled = true
	opts.MaxRetries = -1   // -1 = none; a retry would only spend the budget twice
	opts.DialerRetries = 1 // one attempt per dial (the default is 5, 100 ms apart)
	// Above nginx's keepalive pool to us (64), so connections are not the bottleneck. When
	// the pool is exhausted anyway, PoolTimeout expires and the request is proxied: load
	// beyond what Redis can take spills over to Python instead of queueing here.
	opts.PoolSize = 128
	opts.MinIdleConns = 8
	// A GET and a two-command MULTI need nothing from RESP3 or the client-identity
	// handshake, so skip both: plain RESP2, as the Python client speaks.
	if opts.Protocol == 0 {
		opts.Protocol = 2
	}
	opts.DisableIdentity = true
	return redis.NewClient(opts), nil
}

func main() {
	healthcheck := flag.Bool("healthcheck", false, "probe this service's /healthz and exit (for the container health check)")
	flag.Parse()

	cfg, err := loadConfig()
	if err != nil {
		fmt.Fprintln(os.Stderr, "redirector:", err)
		os.Exit(2)
	}
	if *healthcheck {
		os.Exit(probe(cfg.listenAddr))
	}

	log := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	if err := run(cfg, log); err != nil {
		log.Error("redirector stopped", "err", err)
		os.Exit(1)
	}
}

func run(cfg config, log *slog.Logger) error {
	rdb, err := newRedisClient(cfg.redisURL, cfg.redisTimeout)
	if err != nil {
		return err
	}
	defer rdb.Close()

	handler := newRedirector(rdb, newAPIProxy(cfg.apiURL, log), cfg.redisTimeout, log)
	handler.clickEventsMax = cfg.clickEventsMax
	srv := &http.Server{
		Addr:    cfg.listenAddr,
		Handler: handler,
		// Slow-client protection; nginx buffers in front of us, but keep sane bounds anyway.
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       30 * time.Second,
		WriteTimeout:      60 * time.Second, // proxied API calls included
		// Longer than nginx's upstream keepalive_timeout (60 s): nginx must be the side that
		// closes an idle pooled connection, otherwise it can reuse one we are closing (502).
		IdleTimeout: 120 * time.Second,
		ErrorLog:    slog.NewLogLogger(log.Handler(), slog.LevelWarn),
	}

	// SIGTERM is what `docker stop` sends; give in-flight requests (and their click
	// writes) time to finish before Docker's 10 s SIGKILL.
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stop()

	errc := make(chan error, 1)
	go func() {
		log.Info("redirector listening", "addr", cfg.listenAddr, "api", cfg.apiURL.String(),
			"redis_timeout", cfg.redisTimeout.String(), "click_events_max", cfg.clickEventsMax)
		errc <- srv.ListenAndServe()
	}()

	select {
	case err := <-errc: // could not listen (port in use, ...)
		return err
	case <-ctx.Done():
	}
	log.Info("shutting down")
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	if err := srv.Shutdown(shutdownCtx); err != nil {
		return fmt.Errorf("graceful shutdown: %w", err)
	}
	if err := <-errc; !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	return nil
}

// probe is the -healthcheck mode: GET /healthz on our own port, exit code 0 when it is 200.
func probe(listenAddr string) int {
	resp, err := (&http.Client{Timeout: 2 * time.Second}).Get(healthURL(listenAddr))
	if err != nil {
		fmt.Fprintln(os.Stderr, "healthcheck:", err)
		return 1
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		fmt.Fprintln(os.Stderr, "healthcheck: status", resp.Status)
		return 1
	}
	return 0
}

// healthURL turns LISTEN_ADDR (":8080", "0.0.0.0:8080", "[::]:8080") into a loopback URL.
func healthURL(listenAddr string) string {
	host, port, err := net.SplitHostPort(listenAddr)
	if err != nil {
		host, port = "", "8080"
	}
	if ip := net.ParseIP(host); host == "" || (ip != nil && ip.IsUnspecified()) {
		host = "127.0.0.1"
	}
	return "http://" + net.JoinHostPort(host, port) + "/healthz"
}
