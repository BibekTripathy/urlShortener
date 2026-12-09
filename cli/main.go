// Command shrt is the command-line client for the URL shortener's API.
//
// It authenticates with an API key (README "API keys (B)") sent as `Authorization: Bearer`,
// never with the browser session cookie, so it needs no CSRF header and no cookie jar.
//
// Everything below main() is testable: run() takes its streams, environment and HTTP client
// in an IO value, so the tests drive whole commands against an httptest server without
// touching the real terminal, environment variables or ~/.config.
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"

	"golang.org/x/term"
)

// version is stamped by the release workflow: -ldflags "-X main.version=1.2.3".
var version = "dev"

// Exit codes. Scripts branch on these, so they are part of the CLI's public contract
// (README "Command-line tool (C)").
const (
	exitOK         = 0
	exitGeneric    = 1 // network failure, 5xx, anything unexpected
	exitUsage      = 2 // bad flags or arguments, caught before any request
	exitAuth       = 3 // 401, 403 (or no key configured)
	exitNotFound   = 4 // 404
	exitRateLimit  = 5 // 429
	exitValidation = 6 // 400, 409, 422 (and bulk rows that failed)
)

// IO bundles everything run() touches in the outside world.
type IO struct {
	Stdin  io.Reader
	Stdout io.Writer
	Stderr io.Writer
	Getenv func(string) string
	// StdinIsTerminal decides between the hidden prompt and reading a piped key.
	StdinIsTerminal bool
	// ReadPassword reads a line from the terminal without echo (x/term in production).
	ReadPassword func() ([]byte, error)
	HTTP         *http.Client
}

func main() {
	fd := int(os.Stdin.Fd())
	os.Exit(run(IO{
		Stdin:           os.Stdin,
		Stdout:          os.Stdout,
		Stderr:          os.Stderr,
		Getenv:          os.Getenv,
		StdinIsTerminal: term.IsTerminal(fd),
		ReadPassword:    func() ([]byte, error) { return term.ReadPassword(fd) },
		HTTP:            nil, // defaulted in newClient
	}, os.Args[1:]))
}

// app carries the global flags shared by every subcommand.
type app struct {
	io      IO
	json    bool
	baseURL string // --base-url
}

type command struct {
	usage string // one line, shown by -h and on usage errors
	run   func(a *app, fs *flag.FlagSet, args []string) error
	setup func(a *app, fs *flag.FlagSet) // registers the command's own flags
}

var errHelp = errors.New("help requested")

func run(io IO, args []string) int {
	a := &app{io: io}
	// Global flags before the subcommand (`shrt --json list`). They are registered again on
	// each subcommand's FlagSet, so `shrt list --json` works too.
	for len(args) > 0 && strings.HasPrefix(args[0], "-") && args[0] != "-" {
		switch name, val, hasVal := splitFlag(args[0]); name {
		case "json":
			a.json = !hasVal || val != "false"
			args = args[1:]
		case "base-url":
			if !hasVal {
				if len(args) < 2 {
					return a.fail(usageErrorf("--base-url needs a value"))
				}
				val, args = args[1], args[1:]
			}
			a.baseURL = val
			args = args[1:]
		case "h", "help":
			a.printHelp()
			return exitOK
		case "version":
			fmt.Fprintln(a.io.Stdout, "shrt", version)
			return exitOK
		default:
			return a.fail(usageErrorf("unknown flag %s", args[0]))
		}
	}
	if len(args) == 0 {
		a.printHelp()
		return exitUsage
	}
	name, rest := args[0], args[1:]
	switch name {
	case "help":
		a.printHelp()
		return exitOK
	case "version":
		fmt.Fprintln(a.io.Stdout, "shrt", version)
		return exitOK
	case "auth":
		if len(rest) == 0 {
			return a.fail(usageErrorf("auth needs a subcommand: login or logout"))
		}
		name, rest = "auth "+rest[0], rest[1:]
	}
	cmd, ok := commands[name]
	if !ok {
		return a.fail(usageErrorf("unknown command %q (try `shrt help`)", name))
	}
	fs := flag.NewFlagSet("shrt "+name, flag.ContinueOnError)
	fs.SetOutput(io2discard{})
	fs.Usage = func() {}
	fs.BoolVar(&a.json, "json", a.json, "machine-readable output (errors become JSON on stderr)")
	fs.StringVar(&a.baseURL, "base-url", a.baseURL, "API base URL (overrides SHRT_BASE_URL and the config file)")
	if cmd.setup != nil {
		cmd.setup(a, fs)
	}
	err := cmd.run(a, fs, rest)
	if errors.Is(err, errHelp) {
		fmt.Fprintf(a.io.Stdout, "usage: shrt %s\n\nflags:\n", cmd.usage)
		fs.SetOutput(a.io.Stdout)
		fs.PrintDefaults()
		return exitOK
	}
	if err != nil {
		return a.fail(err)
	}
	return exitOK
}

type io2discard struct{}

func (io2discard) Write(p []byte) (int, error) { return len(p), nil }

func splitFlag(arg string) (name, val string, hasVal bool) {
	arg = strings.TrimLeft(arg, "-")
	name, val, hasVal = strings.Cut(arg, "=")
	return
}

// parseArgs parses flags interleaved with positionals (`shrt create URL --alias x`), which
// the standard flag package does not do on its own: it stops at the first non-flag.
func parseArgs(fs *flag.FlagSet, args []string, minPos, maxPos int) ([]string, error) {
	var tail []string
	for i, v := range args {
		if v == "--" {
			args, tail = args[:i], args[i+1:]
			break
		}
	}
	var pos []string
	for {
		if err := fs.Parse(args); err != nil {
			if errors.Is(err, flag.ErrHelp) {
				return nil, errHelp
			}
			return nil, usageErrorf("%v", err)
		}
		rest := fs.Args()
		if len(rest) == 0 {
			break
		}
		pos = append(pos, rest[0])
		args = rest[1:]
	}
	pos = append(pos, tail...)
	if len(pos) < minPos || len(pos) > maxPos {
		return nil, usageErrorf("expected %s argument(s), got %d", rangeText(minPos, maxPos), len(pos))
	}
	return pos, nil
}

func rangeText(lo, hi int) string {
	if lo == hi {
		return fmt.Sprint(lo)
	}
	return fmt.Sprintf("%d-%d", lo, hi)
}

func (a *app) printHelp() {
	fmt.Fprint(a.io.Stdout, `shrt - command-line client for the URL shortener

usage: shrt [--json] [--base-url URL] <command> [flags] [args]

commands:
  auth login      save an API key (hidden prompt, or piped on stdin)
  auth logout     forget the saved key
  create URL      shorten a URL (--alias --expires-in --max-clicks --domain --password-stdin)
  list            list your links (--limit --offset)
  info CODE       show one link
  edit CODE       change a link (--url --expires-at --no-expiry --max-clicks --no-max-clicks
                  --password-stdin --remove-password)
  delete CODE     delete a link
  stats CODE      click statistics (--days 7|30|90)
  qr CODE         write the QR code to a file (--out FILE --size N --format svg|png)
  bulk FILE.csv   create many links from a CSV (header: url,alias,expires_in_days,max_clicks,domain_id,password)
  export          download all links as CSV (--out FILE)
  version         print the version

exit codes: 0 ok, 1 error/network, 2 usage, 3 auth, 4 not found, 5 rate limited, 6 validation
environment: SHRT_API_KEY, SHRT_BASE_URL (override the config file)
`)
}
