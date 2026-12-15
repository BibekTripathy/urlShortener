package main

import (
	"context"
	"encoding/json"
	"net/http"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/redis/go-redis/v9"
)

// The Redis click buffer shared with Python (backend/app/clicks.py). The redirector only
// appends; the Python flusher (CLICK_MODE=buffered, the Docker default) drains both keys in
// one MULTI every CLICK_FLUSH_SECONDS and writes the clicks rows + links.clicks counters.
// In CLICK_MODE=direct nothing drains them, so the redirector requires buffered mode.
const (
	clickEventsKey  = "clicks:events:id"  // list of JSON click events
	clickPendingKey = "clicks:pending:id" // hash link_id -> counted (non-bot) clicks
)

// clickEvent is clicks.ClickEvent on the wire. Python rebuilds it with ClickEvent(**json),
// so the keys (and their order, for byte-for-byte readability) match the dataclass exactly.
// Pointers marshal to null, as Python's None does.
type clickEvent struct {
	LinkID       int64   `json:"link_id"`
	TS           float64 `json:"ts"` // epoch seconds, like time.time()
	Device       string  `json:"device"`
	Browser      string  `json:"browser"`
	OS           string  `json:"os"`
	ReferrerHost *string `json:"referrer_host"`
	Source       *string `json:"source"`
}

// counted mirrors ClickEvent.counted: bots get an analytics row but never bump links.clicks.
func (e clickEvent) counted() bool { return e.Device != "bot" }

// newClickEvent mirrors clicks.click_event: reduce the request to analytics buckets. No IP
// address and no raw user agent are kept.
func newClickEvent(linkID int64, r *http.Request, now time.Time) clickEvent {
	ua := parseUA(r.Header.Get("User-Agent"))
	return clickEvent{
		LinkID:       linkID,
		TS:           float64(now.UnixMicro()) / 1e6, // Python stores microseconds
		Device:       ua.device,
		Browser:      ua.browser,
		OS:           ua.os,
		ReferrerHost: referrerHost(r.Header.Get("Referer")),
		Source:       sourceTag(r.URL.RawQuery),
	}
}

// referrerHost mirrors `urlsplit(referer).hostname` (None when there is no host or the URL
// is invalid), truncated to 255 characters like clicks.click_event.
func referrerHost(referer string) *string {
	if referer == "" {
		return nil
	}
	host, ok := urlHostname(latin1(referer))
	if !ok {
		return nil
	}
	if utf8.RuneCountInString(host) > 255 { // Python slices characters, not bytes
		host = string([]rune(host)[:255])
	}
	return &host
}

// sourceTag mirrors `request.query_params.get("src", "").strip()` followed by the SOURCE_RE
// fullmatch ([A-Za-z0-9._-]{1,64}) and .lower().
//
// The subtle part is which value counts when src is repeated: Starlette's QueryParams.get
// returns the LAST one (its dict is built pair by pair), whereas Go's url.Values.Get returns
// the first. Go's url.ParseQuery would also differ elsewhere: it drops pairs containing ";"
// and pairs with a bad %-escape, where Python keeps them. So the query is split and decoded
// here the way urllib.parse.parse_qsl(keep_blank_values=True) does.
func sourceTag(rawQuery string) *string {
	value, found := "", false
	for _, pair := range strings.Split(rawQuery, "&") {
		if pair == "" {
			continue // parse_qsl skips empty fields ("a=1&&b=2")
		}
		name, v, _ := strings.Cut(pair, "=") // no "=": a blank value, like keep_blank_values
		if pyUnquotePlus(name) == "src" {
			value, found = v, true // keep going: the last one wins
		}
	}
	if !found {
		return nil
	}
	tag := pyStrip(pyUnquotePlus(value))
	if len(tag) < 1 || len(tag) > 64 || !onlyBytesIn(tag, sourceChars) {
		return nil
	}
	tag = strings.ToLower(tag) // ASCII only at this point
	return &tag
}

// sourceChars is the character class of clicks.SOURCE_RE.
const sourceChars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-"

// recordClick appends the event exactly like RedisClickBuffer.record: one MULTI/EXEC with
// RPUSH of the event and, for non-bots, HINCRBY of the link's pending counter. The
// transaction is what keeps the two in step with the flusher's atomic drain (it takes the
// list and the hash together in its own MULTI), so a click is never counted without its row
// or vice versa.
//
// The list is capped at max entries (bug 5b): LTRIM keeps the newest, so a stopped flusher
// or CLICK_MODE=direct cannot grow it without bound. HINCRBY is untouched, so links.clicks
// stays exact and only analytics rows are dropped. It returns how many events this call
// pushed over the cap (0 when none, or when the transaction failed).
func recordClick(ctx context.Context, rdb redis.Cmdable, e clickEvent, max int64) (dropped int64, err error) {
	payload, err := json.Marshal(e)
	if err != nil {
		return 0, err
	}
	var pushed *redis.IntCmd
	_, err = rdb.TxPipelined(ctx, func(p redis.Pipeliner) error {
		pushed = p.RPush(ctx, clickEventsKey, payload)
		p.LTrim(ctx, clickEventsKey, -max, -1)
		if e.counted() {
			p.HIncrBy(ctx, clickPendingKey, strconv.FormatInt(e.LinkID, 10), 1)
		}
		return nil
	})
	if err != nil {
		return 0, err
	}
	if n := pushed.Val() - max; n > 0 {
		dropped = n
	}
	return dropped, nil
}
