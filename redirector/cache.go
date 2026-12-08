package main

import (
	"bytes"
	"encoding/json"
	"time"
)

// cacheKey is the Redis key Python's RedisCache uses for a link: "l2:" + link_key(host, code)
// (backend/app/cache.py). The redirector only ever READS these keys: Python writes them on
// link creation and on every cache miss, and deletes them on edit / delete.
func cacheKey(host, code string) string { return "l2:" + host + ":" + code }

// cachedLink is one l2: value, the JSON object written by cache._dump:
//
//	{"u": url|null, "e": expiry epoch seconds|null, "id": link id|null,
//	 "f": flagged, "p": password protected, "m": max-clicks limited}
//
// Every field is a pointer so "missing" and "null" are visible (nil) instead of silently
// becoming "" / 0 / false. That matters for the flags: a missing flag must NOT read as
// "not flagged".
type cachedLink struct {
	URL       *string  `json:"u"`
	Expires   *float64 `json:"e"`
	ID        *int64   `json:"id"`
	Flagged   *bool    `json:"f"`
	Protected *bool    `json:"p"`
	Limited   *bool    `json:"m"`
}

// decodeCachedLink parses an l2: value. Unknown keys are an error on purpose (fail closed):
// if a later release adds a field, for example a new kind of restriction, the redirector
// must not serve a link whose meaning it does not fully understand. It proxies instead,
// and Python, which knows the new field, decides. The cost of that choice is only that the
// fast path is off for such entries until this decoder learns the new key.
func decodeCachedLink(raw []byte) (cachedLink, error) {
	var l cachedLink
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	err := dec.Decode(&l)
	return l, err
}

// servable reports whether this entry is a live, plain link: the ONLY case the fast path
// answers itself (redirect.py's case 5). Everything else needs Python: a tombstone (410),
// an expired link (410), a flagged link (warning page), a password (unlock form) or a
// click limit (a use must be reserved in the database).
func (l cachedLink) servable(now time.Time) bool {
	if l.URL == nil || *l.URL == "" || l.ID == nil {
		return false
	}
	// Python: service.is_expired is `expires_at <= now`, so live means strictly in the future.
	if l.Expires != nil && *l.Expires <= float64(now.UnixMicro())/1e6 {
		return false
	}
	return isFalse(l.Flagged) && isFalse(l.Protected) && isFalse(l.Limited)
}

// isFalse is true only for an explicit JSON false; a missing or null flag is not plain.
func isFalse(b *bool) bool { return b != nil && !*b }
