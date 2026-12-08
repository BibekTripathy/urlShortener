package main

import "strings"

// locationSafe is the `safe` argument Starlette's RedirectResponse passes to
// urllib.parse.quote. Together with quote's always-safe set (ASCII letters, digits and
// "_.-~") these bytes are left alone; everything else is percent-encoded.
//
// "%" is safe, so an existing escape like %20 is kept as is (not double-encoded), and the
// URL's structure characters (":/?#[]@" and the sub-delims) survive. What gets encoded is
// what may not appear raw in a header or a URI: spaces, control characters, non-ASCII
// (as UTF-8 bytes), and `"<>\^{|}` plus the backtick.
const locationSafe = ":/%#?=@[]!$&'()*+,;"

const upperHex = "0123456789ABCDEF"

func isLocationSafe(c byte) bool {
	return ('a' <= c && c <= 'z') || ('A' <= c && c <= 'Z') || ('0' <= c && c <= '9') ||
		strings.IndexByte("_.-~"+locationSafe, c) >= 0
}

// quoteLocation returns the Location header value Starlette would send for this URL:
// quote(url, safe=locationSafe) over the URL's UTF-8 bytes, with upper-case hex digits.
// Python serves the same link when the cache misses, so the header must not depend on
// which process answered.
func quoteLocation(url string) string {
	n := 0 // bytes that need encoding; usually none, then the URL is returned as is
	for i := 0; i < len(url); i++ {
		if !isLocationSafe(url[i]) {
			n++
		}
	}
	if n == 0 {
		return url
	}
	var b strings.Builder
	b.Grow(len(url) + 2*n)
	for i := 0; i < len(url); i++ {
		if c := url[i]; isLocationSafe(c) {
			b.WriteByte(c)
		} else {
			b.WriteByte('%')
			b.WriteByte(upperHex[c>>4])
			b.WriteByte(upperHex[c&0x0f])
		}
	}
	return b.String()
}
