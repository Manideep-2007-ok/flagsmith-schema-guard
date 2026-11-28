"""Acme Coffee checkout: a small shop that reads its checkout settings from Flagsmith.

It is written the way most app code is: it trusts the remote config. When a value has the wrong
shape (an unknown currency, a string where a number belongs, broken JSON) the checkout breaks.
"""

import html
import json
import os
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from flagsmith import Flagsmith

flagsmith = Flagsmith(environment_key=os.environ.get("SHOP_ENVIRONMENT_KEY", ""),
                      api_url=os.environ.get("FLAGSMITH_API_URL", "http://localhost:8000/api/v1/"))

SYMBOLS = {"USD": "$", "EUR": "€", "INR": "₹"}
RATES = {"USD": 1.0, "EUR": 0.92, "INR": 84.0}
PAY = {"card": "Card", "upi": "UPI", "paypal": "PayPal"}
CART = [("Ethiopia Yirgacheffe, 250 g", 14.0, 2), ("Pour-over kettle", 38.0, 1), ("Paper filters ×100", 6.5, 3)]

STYLE = """
:root{--ink:#1d1b19;--muted:#6f6a63;--line:#e7e2da;--bg:#faf7f2;--card:#fff;--accent:#2f6b4f;--bad:#b3261e}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:720px;margin:0 auto;padding:32px 16px}
.brand{font-weight:700;letter-spacing:.02em;font-size:20px;margin-bottom:20px}
.banner{background:var(--accent);color:#fff;padding:10px 14px;border-radius:10px;margin-bottom:18px;font-weight:600}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px}
h1{font-size:22px;margin:0 0 14px}
.row{display:flex;justify-content:space-between;gap:16px;padding:10px 0;border-bottom:1px solid var(--line)}
.row:last-child{border-bottom:0}.muted{color:var(--muted)}.total{font-size:20px;font-weight:700}
.pay{display:flex;gap:10px;margin-top:18px;flex-wrap:wrap}
.pay button{flex:1;min-width:120px;padding:12px;border-radius:10px;border:1px solid var(--ink);background:var(--ink);color:#fff;font:inherit;font-weight:600}
.note{font-size:13px;color:var(--muted);margin-top:16px}
pre{white-space:pre-wrap;word-break:break-word;background:#fff4f2;border:1px solid #f2c9c4;border-radius:10px;padding:14px;font-size:13px;color:#5b1610}
.down h1{color:var(--bad)}
"""


def page(body: str, title: str) -> bytes:
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<meta http-equiv=refresh content=2><title>{title}</title><style>{STYLE}</style></head>"
            f"<body><main><div class=brand>Acme Coffee</div>{body}</main></body></html>").encode()


def render(user: str | None) -> bytes:
    flags = flagsmith.get_identity_flags(user) if user else flagsmith.get_environment_flags()
    raw = flags.get_feature_value("checkout_config")
    banner = flags.get_feature_value("promo_banner")
    discount = flags.get_feature_value("discount_percent") or 0

    config = json.loads(raw)                       # trusts the value is JSON
    currency = config["currency"]
    symbol, rate = SYMBOLS[currency], RATES[currency]
    lines = CART[: config["max_items"]]            # trusts max_items is a number
    methods = [PAY[m] for m in config["payment_methods"]]

    subtotal = sum(price * qty for _, price, qty in lines) * rate
    off = subtotal * discount / 100
    shipping = 0 if subtotal >= config.get("free_shipping_over", 0) * rate else 4.9 * rate
    total = subtotal - off + shipping
    money = lambda x: f"{symbol}{x:,.2f}"

    rows = "".join(f"<div class=row><span>{html.escape(n)} <span class=muted>×{q}</span></span>"
                   f"<span>{money(p * q * rate)}</span></div>" for n, p, q in lines)
    body = (f"<div class=banner>{html.escape(str(banner))}</div>" if banner else "") + f"""
<div class=card><h1>Your order</h1>{rows}
<div class=row><span class=muted>Discount ({discount}%)</span><span>−{money(off)}</span></div>
<div class=row><span class=muted>Shipping</span><span>{money(shipping) if shipping else "Free"}</span></div>
<div class=row><span class=total>Total</span><span class=total>{money(total)}</span></div>
<div class=pay>{"".join(f"<button>Pay with {m}</button>" for m in methods)}</div></div>
<p class=note>Config from Flagsmith{f" for {html.escape(user)}" if user else ""}: <code>{html.escape(str(raw))}</code></p>"""
    return page(body, "Checkout")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/health":
            return self._send(200, b"ok", "text/plain")
        user = (parse_qs(url.query).get("user") or [None])[0]
        try:
            self._send(200, render(user))
        except Exception:
            tb = traceback.format_exc(limit=3)
            print(tb, flush=True)
            self._send(500, page(f"<div class='card down'><h1>Checkout is down</h1>"
                                 f"<p>Customers cannot pay right now.</p><pre>{html.escape(tb)}</pre></div>",
                                 "Checkout is down"))

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print("Acme Coffee checkout on :8090", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8090), Handler).serve_forever()
