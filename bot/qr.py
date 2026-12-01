"""QR code rendering for AmneziaWG configs.

The QR carries the raw `.conf` text (the Amnezia app scans it to import the
connection). We send the .conf file too, so either works.
"""
from __future__ import annotations

import io

import qrcode


def make_qr_png(data: str) -> bytes:
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
