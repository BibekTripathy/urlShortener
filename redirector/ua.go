package main

// Port of backend/app/useragent.py: the same rules in the same order, so a click gets the
// same device / browser / OS buckets whichever process served it. The test vectors in
// testdata/useragent_vectors.json run against both implementations.
//
// Regex dialects: Go's RE2 supports every construct used here, but its \b and \d are
// ASCII-only, while Python's are Unicode-aware by default (in "Operaé" Python sees no word
// boundary after "Opera", RE2 does). useragent.py therefore compiles its patterns with
// re.ASCII, and both sides match the same text: the header decoded as latin-1 (see latin1).
//   - \b, \d: ASCII in both.
//   - case-insensitive patterns (re.IGNORECASE | re.ASCII folds only A-Z): we lower-case
//     A-Z ourselves and match lower-case patterns instead of using RE2's (?i), whose
//     Unicode folding (the Kelvin sign matches "k") is one more thing to reason about. On
//     latin-1 text the two would agree, but this states the rule directly.

import (
	"regexp"
	"strings"
)

type uaRule struct {
	name string
	re   *regexp.Regexp
}

// Python: _BOT, re.IGNORECASE | re.ASCII. Matched against asciiLower(ua).
var uaBot = regexp.MustCompile(`bot\b|bot/|crawl|spider|slurp|facebookexternalhit|facebookcatalog|embedly|preview|` +
	`headlesschrome|lighthouse|pingdom|uptime|monitor|whatsapp/|bingpreview|` +
	`google-inspectiontool|feedfetcher|mediapartners`)

// Python: _NOT_BOT. Phone brands whose name ends in "bot" (CUBOT) are replaced by a space
// before the bot test. RE2 has no lookbehind, so `(?<!cu)bot` can't express this.
var uaNotBot = regexp.MustCompile(`cubot`)

// Python: _BROWSERS (case-sensitive, re.ASCII). First match wins, so the order matters:
// Edge, Opera and Samsung Internet also contain "Chrome/", Chrome contains "Safari/".
var uaBrowsers = []uaRule{
	{"Edge", regexp.MustCompile(`\bEdg(e|A|iOS)?/`)},
	{"Opera", regexp.MustCompile(`\bOPR/|\bOpera\b|\bOPT/`)},
	{"Samsung Internet", regexp.MustCompile(`SamsungBrowser/`)},
	{"Firefox", regexp.MustCompile(`\bFirefox/|\bFxiOS/`)},
	{"Chrome", regexp.MustCompile(`Chrome/|\bCriOS/|\bChromium/`)},
	{"Safari", regexp.MustCompile(`\bVersion/[\d.]+.*Safari/`)},
}

// Python: _OSES (case-sensitive, re.ASCII). Android before Linux: Android UAs say "Linux".
var uaOSes = []uaRule{
	{"Windows", regexp.MustCompile(`Windows`)},
	{"Android", regexp.MustCompile(`Android`)},
	{"iOS", regexp.MustCompile(`iPhone|iPad|iPod`)},
	{"macOS", regexp.MustCompile(`Macintosh|Mac OS X`)},
	{"ChromeOS", regexp.MustCompile(`\bCrOS\b`)},
	{"Linux", regexp.MustCompile(`Linux|X11`)},
}

// Python: _TABLET and _MOBILE (re.IGNORECASE | re.ASCII), written in lower case here.
var (
	uaTablet = regexp.MustCompile(`ipad|tablet|playbook|kindle|silk/`)
	uaMobile = regexp.MustCompile(`mobi|iphone|ipod|windows phone|opera mini|blackberry`)
)

type userAgent struct{ device, browser, os string }

func firstMatch(rules []uaRule, ua string) string {
	for _, r := range rules {
		if r.re.MatchString(ua) {
			return r.name
		}
	}
	return "Other"
}

// parseUA mirrors useragent.parse_ua for a raw User-Agent header value.
func parseUA(raw string) userAgent {
	ua := pyStrip(latin1(raw)) // the text Python sees: latin-1 decoded, stripped
	if ua == "" {
		return userAgent{"other", "Other", "Other"}
	}
	lower := asciiLower(ua)
	browser, os := firstMatch(uaBrowsers, ua), firstMatch(uaOSes, ua)
	var device string
	switch {
	case uaBot.MatchString(uaNotBot.ReplaceAllLiteralString(lower, " ")):
		device = "bot"
	// Android tablets are the Android devices whose UA lacks "Mobile" (case-sensitive in
	// Python too: `"Mobile" not in ua`).
	case uaTablet.MatchString(lower) || (os == "Android" && !strings.Contains(ua, "Mobile")):
		device = "tablet"
	case uaMobile.MatchString(lower) || os == "Android" || os == "iOS":
		device = "mobile"
	case os == "Windows" || os == "macOS" || os == "Linux" || os == "ChromeOS":
		device = "desktop"
	default:
		device = "other"
	}
	return userAgent{device, browser, os}
}

// asciiLower lower-cases A-Z only: exactly the folding re.IGNORECASE | re.ASCII applies.
func asciiLower(s string) string {
	b := []byte(s)
	for i, c := range b {
		if 'A' <= c && c <= 'Z' {
			b[i] = c + ('a' - 'A')
		}
	}
	return string(b)
}
