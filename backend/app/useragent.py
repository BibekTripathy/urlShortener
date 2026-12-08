"""Tiny user-agent bucketer for click analytics (no third-party UA database).

Only coarse buckets are kept; the raw user agent is never stored.
device: desktop | mobile | tablet | bot | other   (other = unknown non-browser client)
browser: Edge | Opera | Samsung Internet | Firefox | Chrome | Safari | Other
os: Windows | Android | iOS | macOS | ChromeOS | Linux | Other
"""

import re
from typing import NamedTuple

# Every pattern is compiled with re.ASCII. By default Python's \b, \d and IGNORECASE are
# Unicode-aware (in "Opera\u00e9" there is no word boundary after "Opera"; IGNORECASE lets the
# Kelvin sign "\u212a" match "k"), while the Go redirector's RE2 engine is ASCII-only. With
# re.ASCII both engines mean the same thing, so the Go port (redirector/ua.go) buckets every
# user agent exactly like this module; testdata/useragent_vectors.json checks both. Real user
# agents are ASCII, for which the flag changes nothing.
_A = re.ASCII
_AI = re.ASCII | re.IGNORECASE

# Crawlers and link-preview fetchers (chat apps unfurling a pasted link).
_BOT = re.compile(
    r"bot\b|bot/|crawl|spider|slurp|facebookexternalhit|facebookcatalog|embedly|preview|"
    r"headlesschrome|lighthouse|pingdom|uptime|monitor|whatsapp/|bingpreview|"
    r"google-inspectiontool|feedfetcher|mediapartners",
    _AI,
)
# Phone brands whose name ends in "bot" (CUBOT): without this, `bot\b` would call every
# Cubot phone a bot, and a bot never gets through a one-time link. Replaced by a space
# before the bot test (not removed, so no new word can form). RE2 has no lookbehind, so
# `(?<!cu)bot` isn't an option: the Go port (redirector/ua.go) must do the same.
_NOT_BOT = re.compile(r"cubot", _AI)

_BROWSERS: list[tuple[str, re.Pattern[str]]] = [
    ("Edge", re.compile(r"\bEdg(e|A|iOS)?/", _A)),
    ("Opera", re.compile(r"\bOPR/|\bOpera\b|\bOPT/", _A)),
    ("Samsung Internet", re.compile(r"SamsungBrowser/", _A)),
    ("Firefox", re.compile(r"\bFirefox/|\bFxiOS/", _A)),
    ("Chrome", re.compile(r"Chrome/|\bCriOS/|\bChromium/", _A)),
    ("Safari", re.compile(r"\bVersion/[\d.]+.*Safari/", _A)),
]

_OSES: list[tuple[str, re.Pattern[str]]] = [
    ("Windows", re.compile(r"Windows", _A)),
    ("Android", re.compile(r"Android", _A)),
    ("iOS", re.compile(r"iPhone|iPad|iPod", _A)),
    ("macOS", re.compile(r"Macintosh|Mac OS X", _A)),
    ("ChromeOS", re.compile(r"\bCrOS\b", _A)),
    ("Linux", re.compile(r"Linux|X11", _A)),
]

_TABLET = re.compile(r"iPad|Tablet|PlayBook|Kindle|Silk/", _AI)
_MOBILE = re.compile(r"Mobi|iPhone|iPod|Windows Phone|Opera Mini|BlackBerry", _AI)


class UA(NamedTuple):
    device: str
    browser: str
    os: str


def _first(table: list[tuple[str, re.Pattern[str]]], ua: str) -> str:
    return next((name for name, rx in table if rx.search(ua)), "Other")


def parse_ua(ua: str | None) -> UA:
    ua = (ua or "").strip()
    if not ua:
        return UA("other", "Other", "Other")
    browser, os_ = _first(_BROWSERS, ua), _first(_OSES, ua)
    if _BOT.search(_NOT_BOT.sub(" ", ua)):
        device = "bot"
    elif _TABLET.search(ua) or (os_ == "Android" and "Mobile" not in ua):
        device = "tablet"
    elif _MOBILE.search(ua) or os_ in ("Android", "iOS"):
        device = "mobile"
    elif os_ in ("Windows", "macOS", "Linux", "ChromeOS"):
        device = "desktop"
    else:
        device = "other"
    return UA(device, browser, os_)
