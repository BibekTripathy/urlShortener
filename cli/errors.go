package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
)

// UsageError is a mistake in the command line itself, found before any request is sent.
type UsageError struct{ msg string }

func (e *UsageError) Error() string { return e.msg }

func usageErrorf(format string, a ...any) error {
	return &UsageError{msg: fmt.Sprintf(format, a...)}
}

// AuthError means there is no usable key locally (nothing was sent to the server).
type AuthError struct{ msg string }

func (e *AuthError) Error() string { return e.msg }

// APIError is a non-2xx answer from the server.
type APIError struct {
	Status     int
	Detail     string
	RetryAfter string // raw Retry-After header, "" when absent
}

// Error is only the detail: the status and Retry-After are carried as fields and added by
// fail(), and a wrapping caller ("key not saved: ...") must stay visible in the message.
func (e *APIError) Error() string { return e.Detail }

// failedRowsError is returned by bulk when some rows did not become links. The per-row
// report has already been printed; this only carries the exit code.
type failedRowsError struct{ failed int }

func (e *failedRowsError) Error() string { return fmt.Sprintf("%d row(s) failed", e.failed) }

// exitCode maps an error onto the documented exit codes.
func exitCode(err error) int {
	var (
		u *UsageError
		a *AuthError
		e *APIError
		f *failedRowsError
	)
	switch {
	case err == nil:
		return exitOK
	case errors.As(err, &u):
		return exitUsage
	case errors.As(err, &a):
		return exitAuth
	case errors.As(err, &f):
		return exitValidation
	case errors.As(err, &e):
		switch e.Status {
		case 401, 403:
			return exitAuth
		case 404:
			return exitNotFound
		case 429:
			return exitRateLimit
		case 400, 409, 422:
			return exitValidation
		}
	}
	return exitGeneric
}

// keyRE matches the key format `shrt_<8 hex>_<43 urlsafe>`; the lax tail also catches a
// truncated or slightly malformed key that a user pasted.
var keyRE = regexp.MustCompile(`shrt_[0-9a-fA-F]{4,}_[A-Za-z0-9_-]+`)

// maskKey hides the secret part of anything key-shaped. Error text can contain a URL or a
// server message that echoes input, and a key must never reach a terminal log or a CI log.
func maskKey(s string) string {
	return keyRE.ReplaceAllStringFunc(s, func(m string) string {
		if len(m) >= 14 { // shrt_ + 8 hex + _
			return m[:14] + "***"
		}
		return "shrt_***"
	})
}

// fail prints err (stderr, JSON with --json) and returns its exit code.
func (a *app) fail(err error) int {
	code := exitCode(err)
	var f *failedRowsError
	if errors.As(err, &f) {
		// The per-row report is already out; keep stderr to one summary line.
		a.errorLine(code, 0, err.Error(), "")
		return code
	}
	var e *APIError
	status, retry := 0, ""
	if errors.As(err, &e) {
		status, retry = e.Status, e.RetryAfter
	}
	msg := maskKey(err.Error())
	if code == exitUsage {
		msg += " (see `shrt help`)"
	}
	a.errorLine(code, status, msg, retry)
	return code
}

func (a *app) errorLine(code, status int, msg, retry string) {
	if a.json {
		obj := map[string]any{"detail": msg, "exit_code": code}
		if status != 0 {
			obj["status"] = status
		}
		if retry != "" {
			obj["retry_after"] = retry
		}
		b, _ := json.Marshal(map[string]any{"error": obj})
		fmt.Fprintln(a.io.Stderr, string(b))
		return
	}
	text := "error: " + msg
	if status != 0 {
		text = fmt.Sprintf("error: %s (HTTP %d)", msg, status)
	}
	if status == 429 && retry != "" {
		text += fmt.Sprintf("; retry after %s s", retry)
	}
	fmt.Fprintln(a.io.Stderr, text)
}
