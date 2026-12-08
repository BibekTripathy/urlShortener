package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"net/url"
	"strconv"
	"time"
)

// Flag value holder. The commands table is static and a process runs exactly one command, so
// one package-level struct is enough; every setup* function resets it, which also keeps the
// in-process tests (many runs, one process) from leaking flags between runs.
type linkFlags struct {
	alias          string
	expiresIn      int
	maxClicks      int
	domain         int
	passwordStdin  bool
	limit, offset  int
	url            string
	expiresAt      string
	noExpiry       bool
	noMaxClicks    bool
	removePassword bool
	days           string
	out            string
	size           int
	format         string
}

var lf linkFlags

func setupDomainOnly(a *app, fs *flag.FlagSet) {
	lf = linkFlags{}
	fs.IntVar(&lf.domain, "domain", 0, "numeric domain id (see README: keys cannot list domains)")
}

func setupCreate(a *app, fs *flag.FlagSet) {
	lf = linkFlags{}
	fs.StringVar(&lf.alias, "alias", "", "custom short code (3-32 chars: letters, digits, - _)")
	fs.IntVar(&lf.expiresIn, "expires-in", 0, "expire after this many days (1-3650)")
	fs.IntVar(&lf.maxClicks, "max-clicks", 0, "stop redirecting after this many uses")
	fs.IntVar(&lf.domain, "domain", 0, "numeric domain id (default: the primary domain)")
	fs.BoolVar(&lf.passwordStdin, "password-stdin", false, "read the link password from stdin (never from argv)")
}

func setupList(a *app, fs *flag.FlagSet) {
	lf = linkFlags{}
	fs.IntVar(&lf.limit, "limit", 20, "page size (1-100)")
	fs.IntVar(&lf.offset, "offset", 0, "skip this many links")
}

func setupEdit(a *app, fs *flag.FlagSet) {
	lf = linkFlags{}
	fs.StringVar(&lf.url, "url", "", "new target URL")
	fs.StringVar(&lf.expiresAt, "expires-at", "", "new expiry, RFC 3339 (2030-01-02T15:04:05Z)")
	fs.BoolVar(&lf.noExpiry, "no-expiry", false, "remove the expiry")
	fs.IntVar(&lf.maxClicks, "max-clicks", 0, "new use limit")
	fs.BoolVar(&lf.noMaxClicks, "no-max-clicks", false, "remove the use limit")
	fs.BoolVar(&lf.passwordStdin, "password-stdin", false, "set a new password, read from stdin")
	fs.BoolVar(&lf.removePassword, "remove-password", false, "remove the password")
	fs.IntVar(&lf.domain, "domain", 0, "numeric domain id, when the code exists on several of your domains")
}

func domainQuery(domain int) url.Values {
	q := url.Values{}
	if domain > 0 {
		q.Set("domain_id", strconv.Itoa(domain))
	}
	return q
}

func nonNegative(name string, v int) error {
	if v < 0 {
		return usageErrorf("--%s must not be negative", name)
	}
	return nil
}

func runCreate(a *app, fs *flag.FlagSet, args []string) error {
	pos, err := parseArgs(fs, args, 1, 1)
	if err != nil {
		return err
	}
	for name, v := range map[string]int{"expires-in": lf.expiresIn, "max-clicks": lf.maxClicks, "domain": lf.domain} {
		if err := nonNegative(name, v); err != nil {
			return err
		}
	}
	body := map[string]any{"url": pos[0]}
	if lf.alias != "" {
		body["alias"] = lf.alias
	}
	if lf.expiresIn > 0 {
		body["expires_in_days"] = lf.expiresIn
	}
	if lf.maxClicks > 0 {
		body["max_clicks"] = lf.maxClicks
	}
	if lf.domain > 0 {
		body["domain_id"] = lf.domain
	}
	if lf.passwordStdin {
		pw, err := a.readSecret("Link password: ")
		if err != nil {
			return err
		}
		if pw == "" {
			return usageErrorf("--password-stdin got an empty password")
		}
		body["password"] = pw
	}
	r, err := a.requireAuth()
	if err != nil {
		return err
	}
	raw, err := a.newClient(r).Do("POST", "/api/v1/links", nil, body)
	if err != nil {
		return err
	}
	return a.showLink(raw)
}

func (a *app) showLink(raw []byte) error {
	if a.json {
		a.printRaw(raw)
		return nil
	}
	var l Link
	if err := json.Unmarshal(raw, &l); err != nil {
		return fmt.Errorf("unexpected response: %w", err)
	}
	printLink(a.io.Stdout, l)
	return nil
}

func runList(a *app, fs *flag.FlagSet, args []string) error {
	if _, err := parseArgs(fs, args, 0, 0); err != nil {
		return err
	}
	if lf.limit < 1 || lf.limit > 100 {
		return usageErrorf("--limit must be between 1 and 100")
	}
	if err := nonNegative("offset", lf.offset); err != nil {
		return err
	}
	r, err := a.requireAuth()
	if err != nil {
		return err
	}
	q := url.Values{"limit": {strconv.Itoa(lf.limit)}, "offset": {strconv.Itoa(lf.offset)}}
	raw, err := a.newClient(r).Do("GET", "/api/v1/links", q, nil)
	if err != nil {
		return err
	}
	if a.json {
		a.printRaw(raw)
		return nil
	}
	var out struct {
		Items []Link `json:"items"`
		Total int    `json:"total"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return fmt.Errorf("unexpected response: %w", err)
	}
	printLinkTable(a.io.Stdout, out.Items)
	fmt.Fprintf(a.io.Stdout, "\n%d of %d links\n", len(out.Items), out.Total)
	return nil
}

func runInfo(a *app, fs *flag.FlagSet, args []string) error {
	pos, err := parseArgs(fs, args, 1, 1)
	if err != nil {
		return err
	}
	r, err := a.requireAuth()
	if err != nil {
		return err
	}
	raw, err := a.newClient(r).Do("GET", "/api/v1/links/"+url.PathEscape(pos[0]), domainQuery(lf.domain), nil)
	if err != nil {
		return err
	}
	return a.showLink(raw)
}

func runEdit(a *app, fs *flag.FlagSet, args []string) error {
	pos, err := parseArgs(fs, args, 1, 1)
	if err != nil {
		return err
	}
	// Only fields the user named go into the PATCH body: omitted means "unchanged" to the
	// API, while an explicit null means "remove". Hence the paired --no-* flags.
	set := map[string]bool{}
	fs.Visit(func(f *flag.Flag) { set[f.Name] = true })
	body := map[string]any{}
	if set["url"] {
		body["url"] = lf.url
	}
	if lf.noExpiry && set["expires-at"] {
		return usageErrorf("use either --expires-at or --no-expiry")
	}
	if set["expires-at"] {
		t, err := time.Parse(time.RFC3339, lf.expiresAt)
		if err != nil {
			return usageErrorf("--expires-at must be RFC 3339, e.g. 2030-01-02T15:04:05Z")
		}
		body["expires_at"] = t.UTC().Format(time.RFC3339)
	}
	if lf.noExpiry {
		body["expires_at"] = nil
	}
	if lf.noMaxClicks && set["max-clicks"] {
		return usageErrorf("use either --max-clicks or --no-max-clicks")
	}
	if set["max-clicks"] {
		if lf.maxClicks < 1 {
			return usageErrorf("--max-clicks must be at least 1 (use --no-max-clicks to remove the limit)")
		}
		body["max_clicks"] = lf.maxClicks
	}
	if lf.noMaxClicks {
		body["max_clicks"] = nil
	}
	if lf.passwordStdin && lf.removePassword {
		return usageErrorf("use either --password-stdin or --remove-password")
	}
	if lf.passwordStdin {
		pw, err := a.readSecret("New link password: ")
		if err != nil {
			return err
		}
		if pw == "" {
			return usageErrorf("--password-stdin got an empty password")
		}
		body["password"] = pw
	}
	if lf.removePassword {
		body["password"] = nil
	}
	if len(body) == 0 {
		return usageErrorf("nothing to change: pass at least one of --url, --expires-at, --no-expiry, --max-clicks, --no-max-clicks, --password-stdin, --remove-password")
	}
	r, err := a.requireAuth()
	if err != nil {
		return err
	}
	raw, err := a.newClient(r).Do("PATCH", "/api/v1/links/"+url.PathEscape(pos[0]), domainQuery(lf.domain), body)
	if err != nil {
		return err
	}
	return a.showLink(raw)
}

func runDelete(a *app, fs *flag.FlagSet, args []string) error {
	pos, err := parseArgs(fs, args, 1, 1)
	if err != nil {
		return err
	}
	r, err := a.requireAuth()
	if err != nil {
		return err
	}
	if _, err := a.newClient(r).Do("DELETE", "/api/v1/links/"+url.PathEscape(pos[0]), domainQuery(lf.domain), nil); err != nil {
		return err
	}
	if a.json {
		a.printJSON(map[string]any{"deleted": pos[0]})
	} else {
		fmt.Fprintf(a.io.Stdout, "Deleted %s\n", pos[0])
	}
	return nil
}
