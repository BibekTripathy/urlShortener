"""Small self-contained HTML pages served on short-link URLs (link disabled, unlock form,
link-preview placeholder). Shared by threats.py and protect.py so every such page gets the
same escaping and the same locked-down headers.

These pages are served on the short-link host (possibly a user's custom domain) to anyone,
so they are built to be inert:
- every interpolated value goes through `esc()` (html.escape, quotes too);
- CSP `default-src 'none'` allows nothing but inline <style>: no scripts, images, frames,
  fonts or fetches, even if something slipped past escaping;
- `frame-ancestors 'none'` stops clickjacking the unlock form; `base-uri 'none'` stops a
  <base> tag from re-pointing relative URLs.
- Deliberately NO `form-action 'self'`: Chrome applies form-action to the redirect that
  follows a form submission, so it would block the unlock form's 303 to the (external)
  target URL.
"""

import html

from fastapi.responses import HTMLResponse

CSP = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"

# Catppuccin Latte (light) / Mocha (dark), the same palette as the SPA.
BASE_CSS = """
:root { color-scheme: light dark; --bg: #eff1f5; --card: #ffffff; --text: #4c4f69;
  --muted: #6c6f85; --border: #ccd0da; --accent: #1e66f5; --danger: #d20f39; }
@media (prefers-color-scheme: dark) { :root { --bg: #1e1e2e; --card: #313244;
  --text: #cdd6f4; --muted: #a6adc8; --border: #45475a; --accent: #89b4fa;
  --danger: #f38ba8; } }
* { box-sizing: border-box; }
body { margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 16px;
  background: var(--bg); color: var(--text);
  font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { width: 100%; max-width: 420px; background: var(--card); border: 1px solid var(--border);
  border-radius: 12px; padding: 24px; }
h1 { font-size: 20px; margin: 0 0 8px; }
p { margin: 0 0 12px; color: var(--muted); }
"""


def esc(value: object) -> str:
    """HTML-escape for text and attribute values (quotes included)."""
    return html.escape(str(value), quote=True)


def security_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {
        "Content-Security-Policy": CSP,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",  # never leak the short code / target onwards
        "X-Robots-Tag": "noindex",
        "Cache-Control": "no-store",  # status of a link can change any moment
    }
    headers.update(extra or {})
    return headers


def html_page(
    status: int,
    title: str,
    body_html: str,
    *,
    css: str = "",
    extra_headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """A complete page. `title` is escaped here; `body_html` must already be safe HTML
    (build it with esc() around every dynamic value)."""
    doc = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<meta name=\"robots\" content=\"noindex\">"
        f"<title>{esc(title)}</title><style>{BASE_CSS}{css}</style></head>"
        f"<body><main>{body_html}</main></body></html>"
    )
    return HTMLResponse(doc, status_code=status, headers=security_headers(extra_headers))
