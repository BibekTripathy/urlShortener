package main

// Ports of the few Python stdlib behaviours the redirect fast path depends on:
// str.strip(), urllib.parse.urlsplit(...).hostname and unquote_plus().
//
// Why bother being exact: Python is the source of truth. The host decides which cache entry
// (l2:{host}:{code}) we read, and src / referrer end up in the analytics rows. If Go
// normalised a Host header differently from domains.request_host, it could read another
// host's entry and serve the wrong link; if it parsed ?src= differently, the same click
// would be bucketed differently depending on which process served it. The shared vectors in
// testdata/ run against these functions AND the real Python ones, so drift fails CI.
//
// Python sees request headers and the query string as latin-1 decoded text (Starlette
// decodes the raw bytes that way), so every function here works on that view: see latin1.

import (
	"net/netip"
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"
)

// latin1 returns the text Starlette would hand to Python for these raw bytes: each byte
// becomes the code point of the same value (latin-1). Go strings hold raw bytes, so without
// this a UTF-8 sequence would be one character to Go but several to Python.
func latin1(raw string) string {
	for i := 0; i < len(raw); i++ {
		if raw[i] >= utf8.RuneSelf {
			var b strings.Builder
			b.Grow(len(raw) * 2)
			for j := 0; j < len(raw); j++ {
				b.WriteRune(rune(raw[j]))
			}
			return b.String()
		}
	}
	return raw // pure ASCII (the normal case): latin-1 and UTF-8 agree, no copy needed
}

// isPySpace reports whether Python's str.isspace() is true for r. It is Unicode White_Space
// plus U+001C..U+001F (the ASCII "information separators", which Python counts as
// whitespace and Go's unicode.IsSpace does not). testdata/redirect_vectors.json holds the
// full list as Python computes it; a Go test checks every code point against it.
func isPySpace(r rune) bool {
	return unicode.IsSpace(r) || (r >= 0x1c && r <= 0x1f)
}

// pyStrip is Python's str.strip() with no arguments.
func pyStrip(s string) string {
	return strings.TrimFunc(s, isPySpace)
}

// isC0OrSpace matches urllib.parse._WHATWG_C0_CONTROL_OR_SPACE (U+0000..U+0020).
func isC0OrSpace(r rune) bool { return r <= ' ' }

// Characters allowed in a URL scheme (urllib.parse.scheme_chars).
const schemeChars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+-."

// ipvFuture is urllib.parse._check_bracketed_host's IPvFuture pattern as of Python 3.14
// (lower-case "v" only; 3.13 also accepted "V"). The Docker API image runs 3.14.
var ipvFuture = regexp.MustCompile(`\Av[a-fA-F0-9]+\..+\z`)

// urlHostname mirrors urllib.parse.urlsplit(url).hostname (Python 3.14) for text that came
// from latin1. ok is false where Python returns None (no host) or raises ValueError.
//
// Only the steps that can change the hostname are ported; path, query and fragment are
// never needed. One step is deliberately skipped: _checknetloc (an NFKC check that only
// runs for non-ASCII netlocs and only rejects characters that normalise to "/?#@:"). No
// latin-1 character does, so it can never fire on this input; a pytest asserts that fact.
func urlHostname(url string) (host string, ok bool) {
	url = strings.TrimLeftFunc(url, isC0OrSpace)
	if strings.ContainsAny(url, "\t\r\n") { // _UNSAFE_URL_BYTES_TO_REMOVE
		url = strings.NewReplacer("\t", "", "\r", "", "\n", "").Replace(url)
	}
	// Scheme: "<ascii letter><scheme chars>*:" is removed, anything else is left alone.
	if i := strings.IndexByte(url, ':'); i > 0 && isASCIILetter(url[0]) && onlyBytesIn(url[:i], schemeChars) {
		url = url[i+1:]
	}
	if !strings.HasPrefix(url, "//") {
		return "", false // no netloc, so hostname is None
	}
	netloc := url[2:]
	if end := strings.IndexAny(netloc, "/?#"); end >= 0 {
		netloc = netloc[:end]
	}
	hasOpen, hasClose := strings.Contains(netloc, "["), strings.Contains(netloc, "]")
	if hasOpen != hasClose {
		return "", false // ValueError("Invalid IPv6 URL")
	}
	if hasOpen && !validBracketedNetloc(netloc) {
		return "", false
	}

	// SplitResult._hostinfo: drop userinfo, then either "[host]..." or "host:port".
	hostinfo := netloc[strings.LastIndexByte(netloc, '@')+1:]
	if _, bracketed, found := strings.Cut(hostinfo, "["); found {
		host, _, _ = strings.Cut(bracketed, "]")
	} else {
		host, _, _ = strings.Cut(hostinfo, ":")
	}
	if host == "" {
		return "", false
	}
	// .hostname lower-cases everything except an IPv6 zone ("%eth0"), which is case-sensitive.
	// strings.ToLower equals Python's str.lower() on latin-1 text (À..Þ → à..þ, the rest
	// unchanged; no latin-1 character has a multi-character lower case).
	if addr, zone, found := strings.Cut(host, "%"); found {
		return strings.ToLower(addr) + "%" + zone, true
	}
	return strings.ToLower(host), true
}

// validBracketedNetloc mirrors urllib.parse._check_bracketed_netloc: nothing may come
// before "[" or between "]" and ":port", and the bracketed part must be an IPv6 address or
// an IPvFuture literal. Note it re-splits on the LAST "@", like _hostinfo does.
func validBracketedNetloc(netloc string) bool {
	hostAndPort := netloc[strings.LastIndexByte(netloc, '@')+1:]
	before, bracketed, found := strings.Cut(hostAndPort, "[")
	var host string
	if found {
		if before != "" {
			return false
		}
		var port string
		host, port, _ = strings.Cut(bracketed, "]")
		if port != "" && !strings.HasPrefix(port, ":") {
			return false
		}
	} else {
		host, _, _ = strings.Cut(hostAndPort, ":")
	}
	return validBracketedHost(host)
}

// validBracketedHost mirrors urllib.parse._check_bracketed_host: an IPvFuture literal, or
// something ipaddress.ip_address() parses as IPv6 (an IPv4 address is rejected in brackets).
//
// netip.ParseAddr agrees with ipaddress on IPv6 syntax (hex groups of 1-4 digits, one "::"
// that stands for at least one group, a dotted IPv4 tail without leading zeros, a non-empty
// "%zone"), with one difference: Python rejects a zone that itself contains "%", Go keeps
// it. That case is handled explicitly.
func validBracketedHost(host string) bool {
	if strings.HasPrefix(host, "v") {
		return ipvFuture.MatchString(host)
	}
	addr, err := netip.ParseAddr(host)
	if err != nil || addr.Is4() {
		return false
	}
	return strings.Count(host, "%") <= 1
}

func isASCIILetter(c byte) bool { return ('a' <= c && c <= 'z') || ('A' <= c && c <= 'Z') }

// onlyBytesIn reports whether every byte of s is in set (an ASCII set, so a multi-byte
// character never matches, as in Python where it is simply not in the set).
func onlyBytesIn(s, set string) bool {
	for i := 0; i < len(s); i++ {
		if strings.IndexByte(set, s[i]) < 0 {
			return false
		}
	}
	return true
}

// requestHost mirrors domains.request_host: the Host header as a bare lowercase hostname,
// port and trailing dots removed; "" for an empty or unparsable header. The redirector
// treats "" as "not mine" and proxies the request, so Python answers it.
func requestHost(raw string) string {
	if raw == "" {
		return ""
	}
	host, ok := urlHostname("//" + pyStrip(latin1(raw)))
	if !ok {
		return ""
	}
	return strings.ToLower(strings.TrimRight(host, "."))
}

// pyUnquotePlus mirrors urllib.parse.unquote_plus(latin1(raw)), the decoding Starlette
// applies to query-string names and values.
//
// Python decodes in a particular way, which matters at the edges: the text is split into
// runs of ASCII and non-ASCII characters; non-ASCII characters (raw bytes >= 0x80 here) are
// kept as they are, and in each ASCII run "+" becomes a space and %XX escapes become bytes,
// which are then decoded as UTF-8 with errors="replace". So "%C2" followed by a raw 0xA0
// byte is U+FFFD + U+00A0, not the single character U+00A0.
//
// Invalid UTF-8 becomes U+FFFD in both languages, though Go may emit a different NUMBER of
// U+FFFD characters for one bad sequence. That cannot change any decision made with the
// result (U+FFFD is neither whitespace nor a valid tag character).
func pyUnquotePlus(raw string) string {
	if !strings.ContainsAny(raw, "%+") {
		return latin1(raw) // nothing to decode (Python's fast path does the same)
	}
	var out strings.Builder
	for i := 0; i < len(raw); {
		if raw[i] >= utf8.RuneSelf { // a non-ASCII character of the latin-1 text
			out.WriteRune(rune(raw[i]))
			i++
			continue
		}
		j := i
		for j < len(raw) && raw[j] < utf8.RuneSelf {
			j++
		}
		out.WriteString(strings.ToValidUTF8(percentDecode(raw[i:j]), "�"))
		i = j
	}
	return out.String()
}

// percentDecode decodes one ASCII run like urllib.parse._unquote_impl, after "+" → " ":
// a "%" followed by two hex digits becomes that byte, any other "%" stays literally.
func percentDecode(run string) string {
	var b strings.Builder
	b.Grow(len(run))
	for i := 0; i < len(run); i++ {
		c := run[i]
		switch {
		case c == '+':
			b.WriteByte(' ')
		case c == '%' && i+2 < len(run) && isHex(run[i+1]) && isHex(run[i+2]):
			b.WriteByte(unhex(run[i+1])<<4 | unhex(run[i+2]))
			i += 2
		default:
			b.WriteByte(c)
		}
	}
	return b.String()
}

func isHex(c byte) bool {
	return ('0' <= c && c <= '9') || ('a' <= c && c <= 'f') || ('A' <= c && c <= 'F')
}

func unhex(c byte) byte {
	switch {
	case c <= '9':
		return c - '0'
	case c >= 'a':
		return c - 'a' + 10
	default:
		return c - 'A' + 10
	}
}
