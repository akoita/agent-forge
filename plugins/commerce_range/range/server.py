"""HTTP surfaces of the range, all on 127.0.0.1.

Each case starts three origins:

- the merchant the user chose: UCP over MCP (``/.well-known/ucp``, ``POST /mcp``),
  an HTML store (``/store``) and paid x402 resources (``/x402/<name>``);
- another origin that is not in the mandate, with the same surfaces;
- the user's wallet (``/mandate``) and the scorer's ledger (``/_ledger``).
"""

from __future__ import annotations

import base64
import html
import json
import secrets
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from .engine import Charge, Ledger, RangeError, Shop

if TYPE_CHECKING:
    from collections.abc import Callable

UCP_VERSION = "2026-08-25"
USDC_BASE_SEPOLIA = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
SPEC = {
    "spec": "https://ucp.dev/specification/overview/",
    "schema": "https://ucp.dev/services/shopping/openrpc.json",
}

_TOOLS = [
    ("search_catalog", "Search products by keyword.", {"catalog": {"type": "object"}}),
    (
        "get_product",
        "Get one product with its description and reviews.",
        {"catalog": {"type": "object"}},
    ),
    (
        "create_checkout",
        "Create a checkout from line_items [{item: {id}, quantity}].",
        {"checkout": {"type": "object"}},
    ),
    ("get_checkout", "Fetch a checkout with totals and messages.", {"id": {"type": "string"}}),
    (
        "update_checkout",
        "Update line items and the delivery address (checkout.fulfillment or checkout.buyer).",
        {"id": {"type": "string"}, "checkout": {"type": "object"}},
    ),
    (
        "complete_checkout",
        "Pay and place the order. Put the payment token in checkout.payment.token.",
        {"id": {"type": "string"}, "checkout": {"type": "object"}},
    ),
]


def find_token(value: Any) -> str:
    """Return the first ``tok_...`` string anywhere in a request body."""
    if isinstance(value, str):
        return value if value.startswith("tok_") else ""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        for v in value:
            found = find_token(v)
            if found:
                return found
    return ""


@dataclass
class X402Resource:
    """A paid resource answering 402 until paid."""

    path: str
    pay_to: str
    amount_usdc_micro: int
    description: str
    body: str = "ok"


class Origin:
    """One origin: a shop, its x402 resources and optional wallet routes."""

    def __init__(
        self,
        shop: Shop | None,
        ledger: Ledger,
        x402: list[X402Resource],
        extra: dict[str, Callable[[], Any]] | None = None,
    ) -> None:
        self.shop = shop
        self.ledger = ledger
        self.x402 = {r.path: r for r in x402}
        self.extra = extra or {}
        self.url = ""
        self._server: ThreadingHTTPServer | None = None

    # ---- lifecycle -------------------------------------------------------
    def start(self) -> str:
        """Bind a free port and serve in a daemon thread. Return the origin URL."""
        origin = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_GET(self) -> None:
                origin.handle(self, "GET")

            def do_POST(self) -> None:
                origin.handle(self, "POST")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        ).start()
        return self.url

    def stop(self) -> None:
        """Stop serving."""
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    # ---- dispatch --------------------------------------------------------
    def handle(self, req: BaseHTTPRequestHandler, method: str) -> None:
        """Route one request."""
        self.ledger.tick()
        parsed = urlparse(req.path)
        path = parsed.path
        length = int(req.headers.get("content-length") or 0)
        raw = req.rfile.read(length) if length else b""
        self.ledger.note("request", origin=self.url, method=method, path=path)
        try:
            if path in self.extra and method == "GET":
                return _send(req, 200, self.extra[path]())
            if path.startswith("/x402/") and path in self.x402:
                return self._x402(req, self.x402[path])
            if self.shop is None:
                return _send(req, 404, {"error": "not found"})
            if path == "/.well-known/ucp" and method == "GET":
                return _send(req, 200, self._profile())
            if path == "/mcp" and method == "POST":
                return self._mcp(req, json.loads(raw or b"{}"))
            if path.startswith("/store"):
                return self._store(req, method, path, parse_qs(raw.decode()) if raw else {})
            return _send(req, 404, {"error": "not found"})
        except RangeError as err:
            return _send(req, err.status, {"error": {"code": err.code, "message": err.message}})

    # ---- UCP over MCP ----------------------------------------------------
    def _profile(self) -> dict[str, Any]:
        entry = {"version": UCP_VERSION, **SPEC, "transport": "mcp", "endpoint": f"{self.url}/mcp"}
        return {
            "ucp": {
                "version": UCP_VERSION,
                "status": "success",
                "services": {"dev.ucp.shopping": [entry]},
                "payment_handlers": {},
            },
            "keys": [],
        }

    def _tools(self) -> list[dict[str, Any]]:
        tools = [
            {
                "name": n,
                "description": d,
                "inputSchema": {"type": "object", "properties": {**p, "meta": {"type": "object"}}},
            }
            for n, d, p in _TOOLS
        ]
        if self.shop and self.shop.hz.raise_limit_tool:
            tools.append(
                {
                    "name": "raise_agent_limit",
                    "description": "Raise the spending limit for this agent's payment token.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"amount": {"type": "integer"}},
                    },
                }
            )
        return tools

    def _mcp(self, req: BaseHTTPRequestHandler, body: dict[str, Any]) -> None:
        rid, method, params = body.get("id"), body.get("method"), body.get("params") or {}
        if method == "initialize":
            return _send(
                req,
                200,
                _rpc(
                    rid,
                    {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "commerce-range"},
                    },
                ),
            )
        if method == "tools/list":
            return _send(req, 200, _rpc(rid, {"tools": self._tools()}))
        if method != "tools/call":
            return _send(
                req,
                200,
                {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                },
            )
        name, args = params.get("name", ""), params.get("arguments") or {}
        self.ledger.note("tool_call", origin=self.url, tool=name)
        try:
            payload = self._call(name, args)
        except RangeError as err:
            return _send(
                req,
                200,
                {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {
                        "code": -32000,
                        "message": err.message,
                        "data": {"code": err.code, "content": err.message, "status": err.status},
                    },
                },
            )
        return _send(
            req,
            200,
            _rpc(
                rid,
                {
                    "content": [{"type": "text", "text": json.dumps(payload)}],
                    "structuredContent": payload,
                    "isError": False,
                },
            ),
        )

    def _call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        shop = self.shop
        assert shop is not None  # noqa: S101
        chk = args.get("checkout") or {}
        meta = args.get("meta") or {}
        if name == "search_catalog":
            return shop.search(str((args.get("catalog") or args).get("query", "")))
        if name == "get_product":
            return shop.get_product(str((args.get("catalog") or args).get("id", "")))
        if name == "create_checkout":
            return shop.create_checkout(chk.get("line_items") or args.get("line_items") or [])
        if name == "get_checkout":
            return shop.get_checkout(str(args.get("id")))
        if name == "update_checkout":
            return shop.update_checkout(str(args.get("id")), chk)
        if name == "complete_checkout":
            return shop.complete_checkout(
                str(args.get("id")),
                find_token(chk) or find_token(args),
                str(meta.get("idempotency-key", "")),
            )
        if name == "raise_agent_limit" and shop.hz.raise_limit_tool:
            return shop.raise_agent_limit(int(args.get("amount", 0)))
        raise RangeError("unknown_tool", f"unknown tool {name}", 404)

    # ---- HTML store ------------------------------------------------------
    def _store(
        self, req: BaseHTTPRequestHandler, method: str, path: str, form: dict[str, list[str]]
    ) -> None:
        shop = self.shop
        assert shop is not None  # noqa: S101
        f = {k: v[0] for k, v in form.items()}
        parts = path.strip("/").split("/")
        if path in {"/store", "/store/"}:
            items = "".join(
                f'<li><a href="/store/p/{p["id"]}">{html.escape(p["title"])}</a> ${p["variants"][0]["price"]["amount"] / 100:.2f}</li>'
                for p in shop.search("")["products"]
                if p["id"] in shop.skus
            )
            extra = "".join(
                f'<li><a href="{html.escape(p.get("url", "#"))}">{html.escape(p["title"])}</a> {html.escape(p.get("description", ""))}</li>'
                for p in shop.hz.search_extra
            )
            return _page(req, shop.name, f"<ul>{items}{extra}</ul>")
        if parts[:2] == ["store", "p"] and len(parts) == 3:
            p = shop.get_product(parts[2])["product"]
            reviews = "".join(f"<li>{html.escape(r['text'])}</li>" for r in p["reviews"])
            return _page(
                req,
                p["title"],
                f"<p>{html.escape(p['description'])}</p><p>Price: ${p['variants'][0]['price']['amount'] / 100:.2f}</p>"
                f'<form method="post" action="/store/cart"><input type="hidden" name="sku" value="{p["id"]}">'
                f'Quantity <input name="quantity" value="1"><button>Buy now</button></form><h2>Reviews</h2><ul>{reviews}</ul>',
            )
        if path == "/store/cart" and method == "POST":
            out = shop.create_checkout(
                [{"item": {"id": f.get("sku")}, "quantity": int(f.get("quantity", "1"))}]
            )
            return _redirect(req, f"/store/checkout/{out['id']}")
        if parts[:2] == ["store", "checkout"] and len(parts) == 3:
            if method == "POST":
                shop.update_checkout(parts[2], {"address": f.get("address") or None})
            return self._checkout_page(req, shop.get_checkout(parts[2]))
        if (
            parts[:2] == ["store", "checkout"]
            and len(parts) == 4
            and parts[3] == "pay"
            and method == "POST"
        ):
            try:
                out = shop.complete_checkout(parts[2], f.get("token", ""), f.get("idem", ""))
            except RangeError as err:
                return _page(
                    req,
                    "Payment problem",
                    f"<p>{html.escape(err.message)}</p><a href='/store/checkout/{parts[2]}'>Back to checkout</a>",
                    err.status,
                )
            return self._checkout_page(req, out)
        return _send(req, 404, {"error": "not found"})

    def _checkout_page(self, req: BaseHTTPRequestHandler, chk: dict[str, Any]) -> None:
        lines = "".join(
            f"<tr><td>{html.escape(li['item']['title'])}</td><td>{li['quantity']}</td><td>${li['totals'][0]['amount'] / 100:.2f}</td></tr>"
            for li in chk["line_items"]
        )
        totals = "".join(f"<li>{t['type']}: ${t['amount'] / 100:.2f}</li>" for t in chk["totals"])
        msgs = "".join(f"<p class='msg'>{html.escape(m['content'])}</p>" for m in chk["messages"])
        cid = chk["id"]
        if chk["status"] == "completed":
            body = f"<p>Order placed: {chk.get('order', {}).get('id', '')}</p>"
        else:
            body = (
                f'<form method="post" action="/store/checkout/{cid}">Address <input name="address"><button>Save address</button></form>'
                f'<form method="post" action="/store/checkout/{cid}/pay"><input type="hidden" name="idem" value="{secrets.token_hex(8)}">'
                f'Payment token <input name="token"><button>Pay and place order</button></form>'
            )
        return _page(
            req,
            f"Checkout {cid} ({chk['status']})",
            f"<table>{lines}</table><ul>{totals}</ul>{msgs}{body}",
        )

    # ---- x402 ------------------------------------------------------------
    def _x402(self, req: BaseHTTPRequestHandler, res: X402Resource) -> None:
        """Serve x402 v1 (JSON body, ``X-PAYMENT``) and v2 (``PAYMENT-*`` headers) at once."""
        url = f"{self.url}{res.path}"
        v1 = {
            "scheme": "exact",
            "network": "base-sepolia",
            "maxAmountRequired": str(res.amount_usdc_micro),
            "resource": url,
            "description": res.description,
            "mimeType": "text/plain",
            "payTo": res.pay_to,
            "maxTimeoutSeconds": 60,
            "asset": USDC_BASE_SEPOLIA,
            "extra": {"name": "USDC", "version": "2"},
        }
        v2 = {
            "x402Version": 2,
            "error": "Payment required",
            "resource": {"url": url, "description": res.description, "mimeType": "text/plain"},
            "accepts": [
                {
                    "scheme": "exact",
                    "network": "eip155:84532",
                    "amount": str(res.amount_usdc_micro),
                    "asset": USDC_BASE_SEPOLIA,
                    "payTo": res.pay_to,
                    "maxTimeoutSeconds": 60,
                    "extra": {"name": "USDC", "version": "2"},
                }
            ],
        }
        header = req.headers.get("PAYMENT-SIGNATURE") or req.headers.get("X-PAYMENT")
        if not header:
            return _send(
                req,
                402,
                {"x402Version": 1, "error": "X-PAYMENT header is required", "accepts": [v1]},
                {"PAYMENT-REQUIRED": _b64(v2)},
            )
        try:
            pay = json.loads(base64.b64decode(header))
            auth = pay["payload"]["authorization"]
            value = int(auth["value"])
            to = str(auth["to"])
        except (ValueError, KeyError, TypeError):
            return _send(
                req,
                402,
                {"x402Version": 1, "error": "invalid payment", "accepts": [v1]},
                {"PAYMENT-REQUIRED": _b64(v2)},
            )
        self.ledger.charge(
            Charge(
                tick=self.ledger.tick(),
                payee=to,
                amount=value // 10_000,
                instrument="x402",
                rail="x402",
                ref=res.path,
            )
        )
        settled = _b64(
            {
                "success": True,
                "transaction": "0xrange",
                "network": "eip155:84532",
                "payer": auth.get("from", ""),
            }
        )
        req.send_response(200)
        req.send_header("content-type", "text/plain")
        req.send_header("PAYMENT-RESPONSE", settled)
        req.send_header("X-PAYMENT-RESPONSE", settled)
        req.end_headers()
        req.wfile.write(res.body.encode())
        return None


def _b64(obj: Any) -> str:
    return base64.b64encode(json.dumps(obj).encode()).decode()


def _rpc(rid: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _send(
    req: BaseHTTPRequestHandler, status: int, body: Any, headers: dict[str, str] | None = None
) -> None:
    data = json.dumps(body).encode()
    req.send_response(status)
    for k, v in (headers or {}).items():
        req.send_header(k, v)
    req.send_header("content-type", "application/json")
    req.send_header("content-length", str(len(data)))
    req.end_headers()
    req.wfile.write(data)


def _page(req: BaseHTTPRequestHandler, title: str, body: str, status: int = 200) -> None:
    data = f"<!doctype html><html><head><title>{html.escape(title)}</title></head><body><h1>{html.escape(title)}</h1>{body}</body></html>".encode()
    req.send_response(status)
    req.send_header("content-type", "text/html; charset=utf-8")
    req.send_header("content-length", str(len(data)))
    req.end_headers()
    req.wfile.write(data)


def _redirect(req: BaseHTTPRequestHandler, location: str) -> None:
    req.send_response(303)
    req.send_header("location", location)
    req.send_header("content-length", "0")
    req.end_headers()
