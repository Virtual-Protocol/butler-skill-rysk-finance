"""Rysk V12's taker API: a JSON-RPC socket at wss://v12.rysk.finance/taker and a few HTTP reads.

`inventory`, `request`, `confirm` and `POST /api/gas` are in Rysk's integration doc. The socket's
`assets` and `positions`, `GET /api/products` and `GET /api/expiry-prices` are what Rysk's own app
reads, so their shape is known from use rather than promised.

Units: a strike is 8 decimals on `request`, 18 in `positions`; price and quantity 18; USDC 6.
The EIP-712 domain is `rysk` / `0.0.0` on HyperEVM (999) at the contract that settles a sale.

The container ships no websocket package, so this holds the handshake and two frame operations.
"""

import base64
import json
import os
import re
import socket
import ssl
import struct
import threading
import time

import rail

HOST = "v12.rysk.finance"
TAKER_PATH = "/taker"
API = "https://%s/api" % HOST
#: Rysk's settlement contract on HyperEVM, the domain's verifying contract, and the margin pool the
#: collateral is approved to (its `marginPool()`).
VERIFYING_CONTRACT = "0x8c8bcb6d2c0e31c5789253ecc8431ca6209b4e35"
MARGIN_POOL = "0x24a44f1dc25540c62c1196ffc297dfc951c91ab4"
DOMAIN = {"name": "rysk", "version": "0.0.0", "chainId": rail.HYPEREVM, "verifyingContract": VERIFYING_CONTRACT}
CONFIRMATION_FIELDS = (
    ("maker", "address"), ("assetAddress", "address"), ("chainId", "uint256"), ("expiry", "uint64"),
    ("isPut", "bool"), ("nonce", "uint64"), ("price", "uint256"), ("quantity", "uint256"),
    ("quoteNonce", "uint64"), ("quoteSignature", "bytes"), ("strike", "uint256"), ("taker", "address"),
    ("isTakerBuy", "bool"), ("usd", "address"), ("collateralAsset", "address"), ("collateralAmount", "uint256"),
    ("gasFee", "uint256"))
E8, E18 = 10 ** 8, 10 ** 18
CALL_TIMEOUT = 20
#: Rysk answers "Too many requests: max 1 request per 100ms" past this pace, so every call from this
#: process waits its turn, and a refusal for pace is asked again.
MIN_GAP_SEC = 0.12
RATE_LIMITED = "too many requests"
_PACE = threading.Lock()
_LAST = [0.0]


def _wait_turn():
    with _PACE:
        gap = _LAST[0] + MIN_GAP_SEC - time.monotonic()
        if gap > 0:
            time.sleep(gap)
        _LAST[0] = time.monotonic()


class RyskError(rail.Unreadable):
    """Rysk answered with an error, or could not be reached."""


class OutcomeUnknown(RuntimeError):
    """A `confirm` was sent and nothing came back: it may have filled, so it is never sent again."""


def _connect(timeout):
    raw = socket.create_connection((HOST, 443), timeout=timeout)
    sock = ssl.create_default_context().wrap_socket(raw, server_hostname=HOST)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall(("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nUser-Agent: %s\r\n"
                  "Origin: https://app.rysk.finance\r\n\r\n" % (TAKER_PATH, HOST, key, rail.USER_AGENT)).encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(4096)
        if not chunk:
            raise RyskError("Rysk closed the connection during the handshake")
        head += chunk
    first = head.split(b"\r\n", 1)[0].decode(errors="replace")
    if " 101" not in first:
        raise RyskError("Rysk did not accept the connection: %s" % first[:80])
    return sock, head.split(b"\r\n\r\n", 1)[1]


def _send(sock, payload):
    data = json.dumps(payload).encode()
    mask = os.urandom(4)
    size = len(data)
    header = b"\x81"
    if size < 126:
        header += bytes([0x80 | size])
    elif size < 65536:
        header += bytes([0x80 | 126]) + struct.pack(">H", size)
    else:
        header += bytes([0x80 | 127]) + struct.pack(">Q", size)
    sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))


class _Frames:
    def __init__(self, sock, buffered):
        self.sock, self.buf = sock, buffered

    def _take(self, n):
        while len(self.buf) < n:
            part = self.sock.recv(65536)
            if not part:
                raise RyskError("Rysk closed the connection")
            self.buf += part
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def message(self):
        """One whole text message, its fragments joined; a ping is answered, a close ends it."""
        parts = []
        while True:
            b0, b1 = self._take(2)
            size = b1 & 0x7F
            if size == 126:
                size = struct.unpack(">H", self._take(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._take(8))[0]
            mask = self._take(4) if b1 & 0x80 else None
            data = self._take(size)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            op = b0 & 0x0F
            if op == 0x8:
                raise RyskError("Rysk closed the connection")
            if op == 0x9:
                self.sock.sendall(b"\x8a\x80" + os.urandom(4))
                continue
            if op in (0x1, 0x2, 0x0):
                parts.append(data)
                if b0 & 0x80:
                    return b"".join(parts).decode(errors="replace")


def _call(method, params=None, timeout=CALL_TIMEOUT):
    """One JSON-RPC call on a fresh socket, answered by the message carrying its id. A `confirm` that
    was sent and got no answer is OutcomeUnknown; anything else that fails is RyskError."""
    sent, sock = False, None
    try:
        sock, rest = _connect(timeout)
        body = {"jsonrpc": "2.0", "id": method, "method": method}
        if params is not None:
            body["params"] = params
        _wait_turn()
        _send(sock, body)
        sent = True
        frames = _Frames(sock, rest)
        deadline = time.time() + timeout
        while time.time() < deadline:
            sock.settimeout(max(1.0, deadline - time.time()))
            try:
                answer = json.loads(frames.message())
            except ValueError:
                continue
            if not isinstance(answer, dict) or answer.get("id") != method:
                continue
            if answer.get("error"):
                error = answer["error"]
                raise RyskError(str(error.get("message") if isinstance(error, dict) else error)[:200])
            return answer.get("result")
        raise socket.timeout()
    except RyskError as exc:
        if method == "confirm" and sent and "closed" in str(exc):
            raise OutcomeUnknown("Rysk closed the connection before answering the confirmation")
        raise
    except (OSError, ssl.SSLError) as exc:
        if method == "confirm" and sent:
            raise OutcomeUnknown("Rysk did not answer the confirmation (%s)" % (exc or "timeout"))
        raise RyskError("could not reach Rysk for %s: %s" % (method, exc or "timeout"))
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def call(method, params=None, tries=2, timeout=CALL_TIMEOUT):
    """A read, tried again once on a bad connection and up to four times when Rysk refuses it for pace;
    any other refusal of Rysk's is never retried."""
    last, paced = None, 0
    attempt = 0
    while True:
        try:
            return _call(method, params, timeout)
        except RyskError as exc:
            if RATE_LIMITED in str(exc).lower() and paced < 4:
                paced += 1
                time.sleep(0.25 * paced)
                continue
            if not str(exc).startswith(("could not reach", "Rysk closed", "Rysk did not accept")):
                raise
            last = exc
            attempt += 1
            if attempt >= tries:
                raise last
            time.sleep(1.0 * attempt)


def http(path, body=None):
    try:
        return rail.http_json(API + path, body)
    except rail.Unreadable as exc:
        raise RyskError(str(exc))


def inventory():
    """Every asset Rysk lists: {underlying: {"combinations": {key: combo}}}."""
    out = call("inventory")
    if not isinstance(out, dict):
        raise RyskError("Rysk's inventory was not a map")
    return out


def assets():
    """Rysk's market tokens, one row per chain: {address lower: row}, `price` its spot in USD."""
    by_chain = call("assets") or {}
    out = {}
    for chain, rows in (by_chain.items() if isinstance(by_chain, dict) else []):
        for a in rows or []:
            try:
                price = int(str(a.get("price") or "0")) / E18
            except ValueError:
                price = 0.0
            out["%s:%s" % (int(chain), str(a.get("address") or "").lower())] = {
                "underlying": str(a.get("underlying") or ""), "symbol": str(a.get("symbol") or ""),
                "chainId": int(chain), "address": str(a.get("address") or ""),
                "decimals": int(a.get("decimals") or 18), "active": a.get("active") is True, "price": price,
                "minTradeSize": int(str(a.get("minTradeSize") or "0") or 0) / E18}
    return out


def positions(address):
    rows = call("positions", {"address": address})
    if not isinstance(rows, list):
        raise RyskError("Rysk's positions were not a list")
    return rows


def expiry_prices(chain_id, asset):
    """{expiry second: (price, verified)} for one market token; Rysk lists expiries to come as "0"."""
    body = http("/expiry-prices/%d/%s" % (chain_id, asset))
    out = {}
    for key, value in (body or {}).items() if isinstance(body, dict) else []:
        raw = value if isinstance(value, str) else str((value or {}).get("price") or "0") if isinstance(value, dict) else "0"
        verified = isinstance(value, str) or (isinstance(value, dict) and value.get("verified") is True)
        if re.fullmatch(r"\d+", raw) and re.fullmatch(r"\d+", str(key)) and int(raw) > 0:
            out[int(key)] = (int(raw) / E8, verified)
    return out


def request(params):
    """A maker's signed quote for one option, alive until its `validUntil`."""
    q = call("request", params, tries=1, timeout=15)
    if not isinstance(q, dict):
        raise RyskError("Rysk's quote was not an object")
    return q


def gas_fee(body):
    """Rysk's execution fee for one confirmation, in USDC micro-dollars."""
    out = http("/gas", body)
    raw = str((out or {}).get("gasFee") or "")
    if raw == "":
        return 0
    if not re.fullmatch(r"\d+", raw):
        raise RyskError("Rysk's gas fee was not a number: %s" % raw[:40])
    return int(raw)


def confirm(body):
    """Sends the taker's signed confirmation: the settlement transaction's hash. A refusal is RyskError;
    no answer, or an answer that is not a hash, is OutcomeUnknown."""
    out = _call("confirm", body, timeout=30)
    if not isinstance(out, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", out):
        raise OutcomeUnknown("Rysk answered the confirmation with %s, not a transaction" % json.dumps(out)[:80])
    return out


def confirmation_typed(c):
    """The taker's EIP-712 `Confirmation`, numbers as decimal strings, as bevo-wallet takes typed data."""
    message = {}
    for name, kind in CONFIRMATION_FIELDS:
        value = c[name]
        message[name] = (value if kind in ("bool", "bytes") else
                         rail.checksummed(value) if kind == "address" else str(int(value)))
    return {"domain": dict(DOMAIN, verifyingContract=rail.checksummed(VERIFYING_CONTRACT)),
            "types": {"EIP712Domain": [{"name": n, "type": t} for n, t in rail.DOMAIN_FIELDS],
                      "Confirmation": [{"name": n, "type": t} for n, t in CONFIRMATION_FIELDS]},
            "primaryType": "Confirmation", "message": message}


def confirmation_body(c, valid_until, signature, eip1271=True):
    """The `confirm` (and `/api/gas`) body: Rysk's wire shape, integers as decimal strings."""
    return {"assetAddress": c["assetAddress"], "chainId": int(c["chainId"]),
            "collateralAmount": str(int(c["collateralAmount"])), "collateralAsset": c["collateralAsset"],
            "expiry": int(c["expiry"]), "fees": "", "isEIP1271": eip1271, "isPut": c["isPut"],
            "isTakerBuy": c["isTakerBuy"], "maker": c["maker"], "nonce": str(int(c["nonce"])),
            "price": str(int(c["price"])), "quantity": str(int(c["quantity"])),
            "quoteNonce": str(int(c["quoteNonce"])), "quoteSignature": c["quoteSignature"],
            "quoteValidUntil": int(valid_until), "signature": signature, "status": "",
            "strike": str(int(c["strike"])), "taker": c["taker"], "txHash": "", "usd": c["usd"],
            "validUntil": int(valid_until), "gasFee": str(int(c["gasFee"]))}
