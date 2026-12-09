package main

import (
	"bufio"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/url"
	"regexp"
	"strings"
)

var commands map[string]command

func init() {
	commands = map[string]command{
		"auth login":  {usage: "auth login [--base-url URL]   (key on stdin or hidden prompt)", run: runLogin},
		"auth logout": {usage: "auth logout", run: runLogout},
		"create": {usage: "create URL [--alias A] [--expires-in DAYS] [--max-clicks N] [--domain ID] [--password-stdin]",
			setup: setupCreate, run: runCreate},
		"list":   {usage: "list [--limit N] [--offset N]", setup: setupList, run: runList},
		"info":   {usage: "info CODE [--domain ID]", setup: setupDomainOnly, run: runInfo},
		"edit":   {usage: "edit CODE [--url U] [--expires-at RFC3339 | --no-expiry] [--max-clicks N | --no-max-clicks] [--password-stdin | --remove-password] [--domain ID]", setup: setupEdit, run: runEdit},
		"delete": {usage: "delete CODE [--domain ID]", setup: setupDomainOnly, run: runDelete},
		"stats":  {usage: "stats CODE [--days 7|30|90] [--domain ID]", setup: setupStats, run: runStats},
		"qr":     {usage: "qr CODE --out FILE [--size N] [--format svg|png] [--domain ID]", setup: setupQR, run: runQR},
		"bulk":   {usage: "bulk FILE.csv [--domain ID]", setup: setupDomainOnly, run: runBulk},
		"export": {usage: "export [--out FILE]", setup: setupExport, run: runExport},
	}
}

// A key is `shrt_<8 hex>_<43 urlsafe>`. Checking the shape locally gives a clear message for
// the commonest mistake (pasting the key prefix, or a trailing junk line) without a round trip.
var keyShape = regexp.MustCompile(`^shrt_[0-9a-f]{8}_[A-Za-z0-9_-]{43}$`)

// readSecret reads one secret line. On a terminal it prompts without echo; otherwise it
// reads a line from stdin (`pass show shrt | shrt auth login`). Never from argv: argv lands
// in shell history and is visible to every user in `ps`.
func (a *app) readSecret(prompt string) (string, error) {
	if a.io.StdinIsTerminal && a.io.ReadPassword != nil {
		fmt.Fprint(a.io.Stderr, prompt)
		b, err := a.io.ReadPassword()
		fmt.Fprintln(a.io.Stderr)
		if err != nil {
			return "", err
		}
		return strings.TrimRight(string(b), "\r\n"), nil
	}
	line, err := bufio.NewReader(a.io.Stdin).ReadString('\n')
	if err != nil && !(errors.Is(err, io.EOF) && line != "") {
		if errors.Is(err, io.EOF) {
			return "", usageErrorf("nothing on stdin")
		}
		return "", err
	}
	return strings.TrimRight(line, "\r\n"), nil
}

func runLogin(a *app, fs *flag.FlagSet, args []string) error {
	if _, err := parseArgs(fs, args, 0, 0); err != nil {
		return err
	}
	key, err := a.readSecret("API key: ")
	if err != nil {
		return err
	}
	key = strings.TrimSpace(key)
	if !keyShape.MatchString(key) {
		// Deliberately does not echo what was typed.
		return usageErrorf("that does not look like an API key (expected shrt_<8 hex>_<43 characters>)")
	}
	// Resolve the base URL without the key already saved or in SHRT_API_KEY: login must
	// verify the key it was just given.
	r, err := a.resolve()
	if err != nil {
		return err
	}
	if r.BaseURL == "" {
		return usageErrorf("no base URL: pass --base-url or set SHRT_BASE_URL")
	}
	r.APIKey = key
	// The cheapest call that needs a key. (So the key needs the links:read scope.)
	if _, err := a.newClient(r).Do("GET", "/api/v1/links", url.Values{"limit": {"1"}}, nil); err != nil {
		return fmt.Errorf("key not saved: %w", err)
	}
	cfg, err := loadConfig(a.io.Getenv)
	if err != nil {
		return err
	}
	cfg.APIKey, cfg.BaseURL = key, r.BaseURL
	if err := saveConfig(a.io.Getenv, cfg); err != nil {
		return err
	}
	if a.json {
		a.printJSON(map[string]any{"logged_in": true, "base_url": r.BaseURL})
	} else {
		fmt.Fprintf(a.io.Stdout, "Logged in to %s (key %s)\n", r.BaseURL, key[:13]+"***")
	}
	return nil
}

func runLogout(a *app, fs *flag.FlagSet, args []string) error {
	if _, err := parseArgs(fs, args, 0, 0); err != nil {
		return err
	}
	cfg, err := loadConfig(a.io.Getenv)
	if err != nil {
		return err
	}
	cfg.APIKey = ""
	if err := saveConfig(a.io.Getenv, cfg); err != nil {
		return err
	}
	if a.json {
		a.printJSON(map[string]any{"logged_in": false})
	} else {
		fmt.Fprintln(a.io.Stdout, "Logged out (the key was only removed locally; revoke it in Settings to disable it).")
	}
	return nil
}
