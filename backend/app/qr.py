"""QR codes for short links (segno, pure Python)."""

import io

import segno

QR_SOURCE = "qr"  # recorded by the redirect as the click's `source`
BORDER = 4  # quiet zone in modules, as the QR spec requires
MIN_SIZE, MAX_SIZE, DEFAULT_SIZE = 64, 2048, 256
MEDIA_TYPES = {"svg": "image/svg+xml", "png": "image/png"}


def qr_target(short_url: str) -> str:
    return f"{short_url}?src={QR_SOURCE}"


def render_qr(data: str, fmt: str, size: int) -> bytes:
    """Render `data` as `fmt` ("svg"/"png"). `size` is the wanted width in pixels; the
    output is the largest whole-module scale that fits (at least 1 px per module)."""
    qr = segno.make(data, error="m")
    modules, _ = qr.symbol_size(scale=1, border=BORDER)
    scale = max(1, size // modules)
    buf = io.BytesIO()
    if fmt == "svg":
        qr.save(buf, kind="svg", scale=scale, border=BORDER, xmldecl=False, svgclass=None,
                lineclass=None, title=data)
    else:
        qr.save(buf, kind="png", scale=scale, border=BORDER)
    return buf.getvalue()
