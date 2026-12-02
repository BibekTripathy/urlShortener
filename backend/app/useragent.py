"""Tiny user-agent bucketer for click analytics (no third-party UA database).

Only coarse buckets are kept; the raw user agent is never stored.
device: desktop | mobile | tablet | bot | other   (other = unknown non-browser client)
browser: Edge | Opera | Samsung Internet | Firefox | Chrome | Safari | Other
os: Windows | Android | iOS | macOS | ChromeOS | Linux | Other
"""

import re
from typing import NamedTuple

# Crawlers and link-preview fetchers (chat apps unfurling a pasted link).
_BOT = re.compile(
    r"bot\b|bot/|crawl|spider|slurp|facebookexternalhit|facebookcatalog|embedly|preview|"
    r"headlesschrome|lighthouse|pingdom|uptime|monitor|whatsapp/|bingpreview|"
    r"google-inspectiontool|feedfetcher|mediapartners",
    re.IGNORECASE,
)

_BROWSERS: list[tuple[str, re.Pattern[str]]] = [
    ("Edge", re.compile(r"\bEdg(e|A|iOS)?/")),
    ("Opera", re.compile(r"\bOPR/|\bOpera\b|\bOPT/")),
    ("Samsung Internet", re.compile(r"SamsungBrowser/")),
    ("Firefox", re.compile(r"\bFirefox/|\bFxiOS/")),
    ("Chrome", re.compile(r"Chrome/|\bCriOS/|\bChromium/")),
    ("Safari", re.compile(r"\bVersion/[\d.]+.*Safari/")),
]

_OSES: list[tuple[str, re.Pattern[str]]] = [
    ("Windows", re.compile(r"Windows")),
    ("Android", re.compile(r"Android")),
    ("iOS", re.compile(r"iPhone|iPad|iPod")),
    ("macOS", re.compile(r"Macintosh|Mac OS X")),
    ("ChromeOS", re.compile(r"\bCrOS\b")),
    ("Linux", re.compile(r"Linux|X11")),
]

_TABLET = re.compile(r"iPad|Tablet|PlayBook|Kindle|Silk/", re.IGNORECASE)
_MOBILE = re.compile(r"Mobi|iPhone|iPod|Windows Phone|Opera Mini|BlackBerry", re.IGNORECASE)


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
    if _BOT.search(ua):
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
