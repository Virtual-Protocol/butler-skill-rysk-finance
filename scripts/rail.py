"""What every rysk.py command shares: Butler's own commands, HyperEVM reads, EIP-712 hashing and
signature checks, the cards the owner signs and the background run that finishes them, and the
Platforms refresh.

Rysk has no account. The taker is the wallet's own HyperEVM smart account (an Alchemy Modular
Account v2 the wallet owns, the address Butler shows for HyperEVM): Rysk's contract draws the
collateral from it and pays the premium into it. So a deposit moves the wallet's USDC from Base
into that account (`acp trade`), a withdrawal moves it back, and nothing in between is fenced off
for Rysk until a sale locks it.

A sale from chat is one card: Rysk's own `Confirmation`, signed as the HyperEVM account. A duty's
own wallet approves its sale with typed data (`VenueAction`) it signs hands-free, which nothing
on-chain reads; this skill checks the signature recovers to the wallet over exactly the action it
stored, then carries the action out itself.
"""

import hashlib
import hmac
import http.client
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "butler-rysk-finance/0.1"
BASE, HYPEREVM = 8453, 999
HYPEREVM_RPC = "https://rpc.hyperliquid.xyz/evm"
#: Circle's USDC on HyperEVM: the one collateral this skill sells puts on.
USDC_HYPEREVM = "0xb88339CB7199b77E23DB6E890353E22632Ba630f"
USDC_DECIMALS = 6
#: The trade bot refuses a move under this, either way between Base and HyperEVM.
MIN_MOVE_USD = 2
#: A USDC-to-USDC move: anything wider is a bad route, not slippage.
SLIPPAGE_PCT = 0.5
#: Gathering keeps this much headroom; under it the bot cuts the trade to what the chains fund.
GATHER_HEADROOM_USD = 0.5
ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
#: Set by --auto-execute: a duty's own wallet signs its cards hands-free.
AUTO_EXECUTE = False


class Unreadable(RuntimeError):
    """A read failed; nothing was filed."""


class Refused(RuntimeError):
    """It cannot be done as asked; nothing was filed."""


class Unsigned(Refused):
    """The owner's card was rejected or expired unsigned: nothing was done, and nobody needs telling."""


_URLOPEN = urllib.request.urlopen
_IDLE = {}
_IDLE_LOCK = threading.Lock()
#: A connection idle longer than this is not reused for a request that is not a GET: the server may
#: have dropped it, and a request that fails on a dropped connection is never sent twice.
REUSE_SEND_SEC = 5


class _Answer(io.BytesIO):
    def __init__(self, body, status, headers):
        super().__init__(body)
        self.status, self.headers = status, headers


def urlopen(req, timeout=20):
    """`urllib.request.urlopen` over kept-alive HTTPS connections: one TLS handshake a run, not one a call."""
    if urllib.request.urlopen is not _URLOPEN or not req.full_url.startswith("https://"):
        return urllib.request.urlopen(req, timeout=timeout)
    parts = urllib.parse.urlsplit(req.full_url)
    path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    method = req.get_method()
    headers = dict(req.header_items())
    for attempt in (0, 1):
        with _IDLE_LOCK:
            idle = _IDLE.setdefault(parts.netloc, [])
            conn, used = idle.pop() if idle else (None, 0)
        if conn is not None and method != "GET" and time.time() - used > REUSE_SEND_SEC:
            conn.close()
            conn = None
        reused = conn is not None
        if conn is None:
            conn = http.client.HTTPSConnection(parts.netloc, timeout=timeout, context=ssl.create_default_context())
        try:
            conn.timeout = timeout
            conn.request(method, path, body=req.data, headers=headers)
            answer = conn.getresponse()
            body = answer.read()
        except (http.client.HTTPException, OSError) as exc:
            conn.close()
            if reused and method == "GET":
                continue
            raise urllib.error.URLError(exc)
        if answer.will_close:
            conn.close()
        else:
            with _IDLE_LOCK:
                _IDLE[parts.netloc].append((conn, time.time()))
        if answer.status >= 400:
            raise urllib.error.HTTPError(req.full_url, answer.status, answer.reason, answer.headers, io.BytesIO(body))
        return _Answer(body, answer.status, answer.headers)


def run_json(argv, what):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable("could not run %s: %s" % (what, exc))
    if done.returncode != 0:
        raise Unreadable("%s failed: %s" % (what, (done.stderr or done.stdout).strip()[:300]))
    body = first_json(done.stdout)
    if body is None:
        raise Unreadable("%s did not answer JSON" % what)
    return body


def first_json(text):
    """The first JSON object in a command's output, or None. `bevo-read request` prints a status line
    ("approval 7: approved and done") before its JSON, and `bevo-read assets` a note after it."""
    start = (text or "").find("{")
    if start < 0:
        return None
    try:
        body = json.JSONDecoder().raw_decode(text[start:])[0]
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def http_json(url, body=None, headers=None, not_found=None):
    """One keyless call: GET, or POST `body` as JSON."""
    sent = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    if body is not None:
        sent["Content-Type"] = "application/json"
    request = urllib.request.Request(url, headers=sent, data=None if body is None else json.dumps(body).encode())
    host = urllib.parse.urlsplit(url).netloc
    try:
        with urlopen(request, timeout=20) as response:
            text = response.read().decode()
            return json.loads(text) if text.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        exc.close()
        if exc.code == 404 and not_found is not None:
            return not_found
        raise Unreadable("%s answered HTTP %d: %s" % (host, exc.code, detail))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise Unreadable("could not reach %s: %s" % (host, exc))


# --- keccak, secp256k1 recovery, EIP-712 -------------------------------------------------------

_RC = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
       0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
       0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
       0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
       0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
       0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_M = (1 << 64) - 1


def _rol(v, n):
    return ((v << n) | (v >> (64 - n))) & _M if n else v


def _keccak_f(a):
    for rc in _RC:
        c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
        a = [[a[x][y] ^ d[x] for y in range(5)] for x in range(5)]
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                b[y][(2 * x + 3 * y) % 5] = _rol(a[x][y], _ROT[x][y])
        a = [[b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
        a[0][0] ^= rc
    return a


def keccak256(data):
    rate = 136
    msg = bytearray(data) + b"\x01"
    msg += b"\x00" * ((-len(msg)) % rate)
    msg[-1] |= 0x80
    a = [[0] * 5 for _ in range(5)]
    for off in range(0, len(msg), rate):
        block = msg[off:off + rate]
        for i in range(rate // 8):
            x, y = i % 5, i // 5
            a[x][y] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        a = _keccak_f(a)
    return b"".join(a[i % 5][i // 5].to_bytes(8, "little") for i in range(4))


P = 2 ** 256 - 2 ** 32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0] and (p[1] + q[1]) % P == 0:
        return None
    if p == q:
        lam = 3 * p[0] * p[0] * pow(2 * p[1], P - 2, P) % P
    else:
        lam = (q[1] - p[1]) * pow(q[0] - p[0], P - 2, P) % P
    x = (lam * lam - p[0] - q[0]) % P
    return x, (lam * (p[0] - x) - p[1]) % P


def _jdouble(p):
    x, y, z = p
    if not y:
        return (0, 0, 0)
    ysq = y * y % P
    s = 4 * x * ysq % P
    m = 3 * x * x % P
    nx = (m * m - 2 * s) % P
    return nx, (m * (s - nx) - 8 * ysq * ysq) % P, 2 * y * z % P


def _jadd(p, q):
    if not p[2]:
        return q
    if not q[2]:
        return p
    z1z1, z2z2 = p[2] * p[2] % P, q[2] * q[2] % P
    u1, u2 = p[0] * z2z2 % P, q[0] * z1z1 % P
    s1, s2 = p[1] * q[2] * z2z2 % P, q[1] * p[2] * z1z1 % P
    if u1 == u2:
        return _jdouble(p) if s1 == s2 else (0, 0, 0)
    h, r = (u2 - u1) % P, (s2 - s1) % P
    h2 = h * h % P
    h3 = h * h2 % P
    nx = (r * r - h3 - 2 * u1 * h2) % P
    return nx, (r * (u1 * h2 - nx) - s1 * h3) % P, h * p[2] * q[2] % P


def _mul(k, point=G):
    """k x point, in Jacobian coordinates (one inversion, not one per step); None at infinity."""
    out, add = (0, 0, 0), (point[0], point[1], 1)
    while k:
        if k & 1:
            out = _jadd(out, add)
        add = _jdouble(add)
        k >>= 1
    if not out[2]:
        return None
    zinv = pow(out[2], P - 2, P)
    return out[0] * zinv * zinv % P, out[1] * zinv * zinv * zinv % P


def checksummed(address):
    raw = address[2:].lower()
    digest = keccak256(raw.encode()).hex()
    return "0x" + "".join(c.upper() if c.isalpha() and int(digest[i], 16) >= 8 else c for i, c in enumerate(raw))


def address_of(key):
    """The checksummed address of a private key (int). Tests sign with it; the skill never holds one."""
    x, y = _mul(key)
    return checksummed("0x" + keccak256(x.to_bytes(32, "big") + y.to_bytes(32, "big"))[-20:].hex())


def _nonce(key, digest):
    """RFC 6979 with HMAC-SHA256."""
    x = key.to_bytes(32, "big")
    h = (int.from_bytes(digest, "big") % N).to_bytes(32, "big")
    k, v = b"\x00" * 32, b"\x01" * 32
    k = hmac.new(k, v + b"\x00" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        n = int.from_bytes(v, "big")
        if 1 <= n < N:
            return n
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign_digest(key, digest):
    """ECDSA over a 32-byte digest by a private key (int): 0x + r, s, v (27/28), low-s."""
    k = _nonce(key, digest)
    rx, ry = _mul(k)
    r = rx % N
    s = pow(k, N - 2, N) * (int.from_bytes(digest, "big") + r * key) % N
    recid = (ry & 1) | (2 if rx >= N else 0)
    if s > N // 2:
        s, recid = N - s, recid ^ 1
    return "0x" + r.to_bytes(32, "big").hex() + s.to_bytes(32, "big").hex() + "%02x" % (27 + recid)


def recover_address(digest, signature):
    """The checksummed address that made `signature` over `digest`, or None when it recovers nothing."""
    raw = str(signature or "")
    if not re.match(r"^0x[0-9a-fA-F]{130}$", raw):
        return None
    r, s, v = int(raw[2:66], 16), int(raw[66:130], 16), int(raw[130:], 16)
    v = v - 27 if v >= 27 else v
    if not (0 < r < N and 0 < s < N) or v not in (0, 1):
        return None
    y2 = (pow(r, 3, P) + 7) % P
    y = pow(y2, (P + 1) // 4, P)
    if y * y % P != y2:
        return None
    if y & 1 != v:
        y = P - y
    e = int.from_bytes(digest, "big") % N
    r_inv = pow(r, N - 2, N)
    point = _add(_mul(s * r_inv % N, (r, y)), _mul((-e * r_inv) % N))
    if point is None:
        return None
    x, y = point
    return checksummed("0x" + keccak256(x.to_bytes(32, "big") + y.to_bytes(32, "big"))[-20:].hex())


def _word(value):
    return (value % (1 << 256)).to_bytes(32, "big")


def _field_word(kind, value):
    """One flat EIP-712 field, encoded: the types this skill signs and checks."""
    if kind == "string":
        return keccak256(str(value).encode())
    if kind == "bytes":
        return keccak256(bytes.fromhex(str(value)[2:]))
    if kind == "bytes32":
        return bytes.fromhex(str(value)[2:])
    if kind == "address":
        return _word(int(str(value), 16))
    if kind == "bool":
        return _word(1 if value is True or str(value).lower() == "true" else 0)
    if re.fullmatch(r"u?int\d*", kind):
        return _word(int(value))
    raise ValueError("cannot hash an EIP-712 %s" % kind)


DOMAIN_FIELDS = (("name", "string"), ("version", "string"), ("chainId", "uint256"),
                 ("verifyingContract", "address"))


def typed_digest(typed):
    """The EIP-712 digest of flat typed data (no nested structs), as viem's hashTypedData."""
    domain = typed["domain"]
    present = [(n, t) for n, t in DOMAIN_FIELDS if n in domain]
    separator = keccak256(keccak256(("EIP712Domain(%s)" % ",".join("%s %s" % (t, n) for n, t in present)).encode())
                          + b"".join(_field_word(t, domain[n]) for n, t in present))
    primary = typed["primaryType"]
    fields = [(f["name"], f["type"]) for f in typed["types"][primary]]
    kind = keccak256(("%s(%s)" % (primary, ",".join("%s %s" % (t, n) for n, t in fields))).encode())
    struct = keccak256(kind + b"".join(_field_word(t, typed["message"][n]) for n, t in fields))
    return keccak256(b"\x19\x01" + separator + struct)


# --- the wallet and its HyperEVM smart account --------------------------------------------------

#: Alchemy's Modular Account v2 factory and the SemiModular implementation it clones: the account is
#: the factory's `getAddressSemiModular(owner, 0)`.
MAV2_FACTORY = "0x00000000000017c61b5bEe81050EC8eFc9c6fecd"
MAV2_SMA_IMPLEMENTATION = "0x000000000000c5A9089039570Dd36455b5C07383"
SMA_PROXY_PREFIX = ("6100513d8160233d3973" + MAV2_SMA_IMPLEMENTATION[2:].lower()
                    + "60095155f3363d3d373d3d363d7f360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc5"
                      "45af43d6000803e6038573d6000fd5b3d6000f3")


def smart_account(owner):
    """The wallet's HyperEVM smart account, Rysk's taker for it: pure, permanent, no RPC."""
    if not ADDRESS.match(str(owner)):
        raise Refused("not an EVM wallet: %s" % owner)
    owner_bytes = bytes.fromhex(owner[2:])
    salt = keccak256(owner_bytes + (0).to_bytes(32, "big") + (0xFFFFFFFF).to_bytes(4, "big"))
    init_hash = keccak256(bytes.fromhex(SMA_PROXY_PREFIX + owner[2:].lower()))
    raw = keccak256(b"\xff" + bytes.fromhex(MAV2_FACTORY[2:]) + salt + init_hash)[-20:]
    return checksummed("0x" + raw.hex())


#: A Butler wallet other than the owner's main one (a duty's own), set by --wallet.
WALLET = {"override": None}
#: How long the owner's wallet, read once from `bevo-read me`, is reused.
OWNER_TTL_SEC = 24 * 3600


def owner_profile():
    """`bevo-read me`'s wallet and locale, kept a day: a stale one fails safe, since every approval
    is checked against the wallet that signed it."""
    path = os.path.join(STATE_DIR, "owner.json")
    try:
        with open(path) as fh:
            kept = json.load(fh)
        if time.time() - kept["at"] < OWNER_TTL_SEC and ADDRESS.match(kept["wallet"]):
            return kept
    except (OSError, ValueError, KeyError, TypeError):
        pass
    body = run_json(["bevo-read", "me"], "bevo-read me")
    user = body.get("user") or {}
    wallet = str(user.get("agentWalletAddress") or "")
    if not ADDRESS.match(wallet):
        raise Unreadable("bevo-read me named no wallet")
    named = str(user.get("smartAccountAddress") or "")
    if named and named.lower() != smart_account(wallet).lower():
        raise Refused("Butler names %s as your HyperEVM account, not %s as this skill works it out; nothing was "
                      "done" % (named, smart_account(wallet)))
    kept = {"wallet": wallet, "locale": user.get("locale"), "at": time.time()}
    try:
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        with open(path, "w") as fh:
            json.dump(kept, fh)
    except OSError:
        pass
    return kept


def wallet_of_owner():
    """The wallet whose HyperEVM account trades: the owner's main wallet, or --wallet's."""
    if WALLET["override"]:
        return checksummed(WALLET["override"])
    return checksummed(owner_profile()["wallet"])


def locale():
    """en, ko or zh for the card's own words; English when unknown."""
    try:
        code = str(owner_profile().get("locale") or "en").lower()
    except (Unreadable, Refused):
        code = "en"
    return code[:2] if code[:2] in ("ko", "zh") else "en"


def parallel(*calls):
    """Each zero-argument call at once, in threads; their answers in order. The first to raise
    raises here, after all have finished."""
    import concurrent.futures
    if len(calls) < 2:
        return [c() for c in calls]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(calls))) as pool:
        futures = [pool.submit(c) for c in calls]
    return [f.result() for f in futures]


def rpc(method, params):
    body = http_json(HYPEREVM_RPC, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if body.get("error"):
        raise Unreadable("HyperEVM %s: %s" % (method, (body["error"] or {}).get("message")))
    return body.get("result")


def eth_call(to, data):
    out = rpc("eth_call", [{"to": to, "data": data}, "latest"])
    if not isinstance(out, str) or not out.startswith("0x"):
        raise Unreadable("HyperEVM answered %r" % (out,))
    return out


def _addr_word(address):
    return address[2:].lower().rjust(64, "0")


def usdc_balance(account):
    """USDC held by `account` on HyperEVM, in micro-dollars."""
    return int(eth_call(USDC_HYPEREVM, "0x70a08231" + _addr_word(account)) or "0x0", 16)


def usdc_allowance(account, spender):
    return int(eth_call(USDC_HYPEREVM, "0xdd62ed3e" + _addr_word(account) + _addr_word(spender)) or "0x0", 16)


def approve_data(spender, amount):
    return "0x095ea7b3" + _addr_word(spender) + "%064x" % amount


ERC1271_MAGIC = "0x1626ba7e"


def accepts_signature(account, digest, signature):
    """Whether the account's own ERC-1271 check takes `signature` over `digest`: asked of the account
    before anything reaches Rysk, so a signature it would refuse never leaves the container."""
    sig = bytes.fromhex(str(signature)[2:])
    data = ("0x1626ba7e" + digest.hex() + "%064x" % 64 + "%064x" % len(sig)
            + sig.hex() + "00" * ((-len(sig)) % 32))
    try:
        return eth_call(account, data)[:10].lower() == ERC1271_MAGIC
    except Unreadable:
        return False


def micro(amount):
    """USDC in micro-dollars as a plain decimal string at the token's own 6 decimals."""
    whole, frac = divmod(int(amount), 10 ** USDC_DECIMALS)
    text = "%d.%06d" % (whole, frac)
    return text.rstrip("0").rstrip(".")


# --- Butler's ledger and the wallet's signer ----------------------------------------------------

def read_request(key, route):
    """The ledger's answer for one idempotency key. `bevo-read request` exits non-zero for a key
    nothing was filed under, with `{"state": "not_found"}` as its answer: that is an answer (a card
    the server refused to file), not an unreadable ledger."""
    try:
        done = subprocess.run(["bevo-read", "request", key, "--route", route], capture_output=True, text=True,
                              timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable("could not run bevo-read request: %s" % exc)
    for text in (done.stdout or "", done.stderr or ""):
        start = text.find("{")
        try:
            body = json.loads(text[start:]) if start >= 0 else None
        except ValueError:
            continue
        if isinstance(body, dict) and (done.returncode == 0 or body.get("state") == "not_found"):
            return body
    raise Unreadable("bevo-read request failed: %s" % (done.stderr or done.stdout).strip()[:300])


def card_result(key):
    """("signed", outcome), ("waiting", None), ("refused", why) for a card turned down or lapsed, or
    ("failed", why) for one approved that the Butler could not sign."""
    for attempt in range(16):
        read = read_request(key, "execute")
        outcome = read.get("approvalOutcome") or {}
        if outcome.get("signature"):
            return "signed", outcome
        status = read.get("approvalStatus")
        # Approved but not yet signed: the signature lands a moment after the tap.
        if status not in ("approved", "signing", "executing") or attempt == 15:
            break
        time.sleep(0.5)
    if status == "failed":
        return "failed", read.get("approvalFailureReason") or status
    if read.get("state") == "not_found" or status in ("rejected", "expired"):
        return "refused", read.get("approvalFailureReason") or status or "not found"
    return "waiting", None


def tx_result(key):
    """("sent", hash or None), ("waiting", None) or ("refused", why) for one transaction card."""
    read = read_request(key, "execute")
    response = read.get("response") or {}
    outcome = read.get("approvalOutcome") or {}
    tx = response.get("txHash") or outcome.get("txHash")
    status = read.get("approvalStatus") or read.get("state") or response.get("status")
    if tx or status in ("executed", "confirmed"):
        return "sent", tx
    if read.get("state") == "not_found" or status in ("rejected", "failed", "expired", "refused"):
        return "refused", read.get("approvalFailureReason") or status or "not found"
    return "waiting", None


def wallet_flag():
    """Which wallet signs, said to bevo-wallet: the duty's own when --wallet named one, else the main."""
    return ["--sign-by-duty-wallet"] if WALLET["override"] else ["--main-wallet"]


def file_signature(argv, what):
    """File one sign card (or sign hands-free in a duty); its JSON answer."""
    return run_json(argv + (["--auto-execute"] if AUTO_EXECUTE else []) + ["--json"], what)


#: Asks the Butler to sign as the wallet's own HyperEVM smart account (ERC-1271), not as the wallet.
SMART_ACCOUNT_FLAG = "--smart-account"
#: Asks it to sign only at once: where it would file a card it answers SIGN_WOULD_ASK, nothing filed.
HANDS_FREE_FLAG = "--hands-free-only"


#: The owner already has this many sign cards waiting, and the Butler files no more.
PENDING_LIMIT = "SIGN_PENDING_LIMIT"


def sign_as_smart_account(typed, key, purpose):
    """Rysk's taker is the smart account, so its signature is the account's (ERC-1271): the Butler signs
    `typed` as that account, hands-free; the skill sends the typed data as it is, never an envelope.
    ("signed", signature); ("would_ask", reason code) when it would ask on a card first, nothing filed;
    ("card", why) when a server without the hands-free-only answer filed a card anyway; ("refused",
    why) when it will not sign as the account at all (a Butler without the feature, the feature off,
    or one that refuses the request). Raises Unreadable for a failure that may pass (the server
    unreachable)."""
    argv = (["bevo-wallet", "sign-typed-data", "--data", json.dumps(typed), "--chain-id", str(HYPEREVM),
             "--purpose", purpose[:140], "--idempotency-key", key, "--auto-execute", SMART_ACCOUNT_FLAG,
             HANDS_FREE_FLAG] + wallet_flag() + ["--json"])
    return _account_answer(argv)


def file_account_card(typed, key, purpose, reading):
    """The owner's card to sign `typed` as the wallet's smart account, `reading` shown beside its fields.
    ("card", approval id) once filed; ("signed", signature) where the Butler signed at once; ("busy",
    why) when the owner already has as many sign cards waiting as the Butler allows; ("refused", why)
    when it will not sign as the account (as `sign_as_smart_account`). Raises Unreadable likewise."""
    argv = (["bevo-wallet", "sign-typed-data", "--data", json.dumps(typed), "--chain-id", str(HYPEREVM),
             "--purpose", purpose[:140], "--reading", json.dumps(reading, ensure_ascii=False),
             "--idempotency-key", key, SMART_ACCOUNT_FLAG] + wallet_flag() + ["--json"])
    return _account_answer(argv)


def _account_answer(argv):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable("could not run bevo-wallet sign-typed-data: %s" % exc)
    body = first_json(done.stdout) or first_json(done.stderr)
    text = (done.stderr or done.stdout or "").strip()
    if body is None:
        if done.returncode != 0 and (SMART_ACCOUNT_FLAG in text or HANDS_FREE_FLAG in text):
            return "refused", text[:200]
        raise Unreadable("bevo-wallet sign-typed-data failed: %s" % (text[:300] or "no answer"))
    status = body.get("status")
    if done.returncode == 0 and body.get("signature") and status in ("signed", "executed"):
        return "signed", body["signature"]
    if body.get("code") == "SIGN_WOULD_ASK":
        if isinstance(body.get("reasonCode"), str) and body["reasonCode"]:
            return "would_ask", body["reasonCode"]
        # An older runtime drops reasonCode from its JSON; the server's error names it in brackets.
        found = re.search(r"\((\w+)\)", str(body.get("error") or ""))
        return "would_ask", found.group(1) if found else "it would ask first"
    if status in ("manual_signing_required", "pending_approval", "manual") or body.get("asked"):
        return "card", body.get("approvalId")
    if body.get("code") == PENDING_LIMIT:
        return "busy", str(body.get("error") or PENDING_LIMIT)[:200]
    http = body.get("httpStatus")
    if status in ("unknown_outcome", "conflict") or (isinstance(http, int) and (http >= 500 or http == 429)):
        raise Unreadable("bevo-wallet sign-typed-data: %s" % (body.get("error") or status))
    return "refused", ("%s: %s" % (body.get("code") or status or "refused", body.get("error") or "")).strip(": ")[:200]


#: What the last try to sign as a wallet's smart account found, kept this long for `account`.
SIGNING_KEEP_SEC = 24 * 3600


def _signing_path():
    return os.path.join(STATE_DIR, "signing.json")


def note_signing(wallet, ok, why=None):
    """Keep whether `wallet`'s smart account could be signed for, so `account` can say so before a
    sale is tried. Best effort; entries older than SIGNING_KEEP_SEC are dropped."""
    now = time.time()
    try:
        kept = signing_notes()
        kept[wallet.lower()] = {"ok": bool(ok), "why": why, "at": now}
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        tmp = "%s.%d.tmp" % (_signing_path(), os.getpid())
        with open(tmp, "w") as fh:
            json.dump(kept, fh)
        os.replace(tmp, _signing_path())
    except (OSError, TypeError, ValueError):
        pass


def signing_notes():
    try:
        with open(_signing_path()) as fh:
            kept = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(kept, dict):
        return {}
    now = time.time()
    return {w: e for w, e in kept.items()
            if isinstance(e, dict) and isinstance(e.get("at"), (int, float)) and now - e["at"] < SIGNING_KEEP_SEC}


def signing_note(wallet):
    return signing_notes().get(wallet.lower())


def signer_view():
    """`bevo-wallet signer`'s prediction for typed data from the wallet in play: who signs, and whether
    it would sign at once ("auto") or file a card."""
    return run_json(["bevo-wallet", "signer"] + wallet_flag() + ["--json"], "bevo-wallet signer")


# --- funding: the wallet's USDC between Base and HyperEVM ---------------------------------------

STABLECOINS = {
    1: {"0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", "0xdac17f958d2ee523a2206206994597c13d831ec7"},
    8453: {"0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"},
    42161: {"0xaf88d065e77c8cc2239327c5edb3a432268e5831", "0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9"},
    10: {"0x0b2c639c533813f4aa9d7837caf62653d097ff85", "0x94b008aa00579c1307b0ef2c499ad98a8ce58e58"},
    137: {"0x3c499c542cef5e3811e1192ce70d8cc03d5c3359", "0xc2132d05d31c914a87c6611c10748aeb04b58e8f"},
    56: {"0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d", "0x55d398326f99059ff775485246999027b3197955"},
}
#: Like Butler's cash line: a stablecoin off Base under $2 cannot pay for its own move.
OFF_BASE_DUST_USD = 2.0


def wallet_stablecoins():
    """The owner's spendable stablecoins on every chain but HyperEVM (`cashUsd`): what a deposit gathers
    from. When the registry lookup reads $0 with money there, the wallet's own USDC and USDT rows count."""
    body = run_json(["bevo-read", "assets"], "bevo-read assets")
    cash = body.get("cashUsd")
    if isinstance(cash, bool) or not isinstance(cash, (int, float)):
        raise Unreadable("bevo-read assets gave no cashUsd")
    tokens = (body.get("spot") or {}).get("tokens") or []
    on_hyperevm = 0.0
    held = 0.0
    for t in tokens:
        chain, address = t.get("chainId"), str(t.get("tokenAddress") or "").lower()
        try:
            balance = float(t.get("balance") or 0)
        except (TypeError, ValueError):
            continue
        if chain == HYPEREVM and address == USDC_HYPEREVM.lower():
            on_hyperevm += balance
        if address in STABLECOINS.get(chain, ()) and (chain == BASE or balance >= OFF_BASE_DUST_USD):
            held += balance
    # The cash line counts HyperEVM USDC too, which a deposit to HyperEVM cannot gather from.
    return max(float(cash) - on_hyperevm, held)


def trade_argv(amount, chain_in, chain_out, key):
    return ["acp", "trade", "--token-in", "usdc", "--chain-in", str(chain_in), "--amount-in", amount,
            "--token-out", "usdc", "--chain-out", str(chain_out), "--slippage", str(SLIPPAGE_PCT),
            "--idempotency-key", key]


def preview(argv):
    """The trade's dry run, and the least it lands: a route the bot would refuse is never filed."""
    body = run_json(argv[:-2] + ["--dry-run", "--json"], "acp trade --dry-run")
    summary = str(body.get("summary") or "")
    if "would fail" in summary.lower():
        raise Refused("the move would fail, so nothing was filed: %s" % summary.strip()[:300])
    guaranteed = re.search(r"receive ~?\s*([\d,.]+)\s+USDC\s*\(min ([\d,.]+)", summary, re.I)
    if guaranteed:
        return summary, float(guaranteed.group(2).replace(",", ""))
    estimate = re.search(r"receive ~?\s*([\d,.]+)\s+USDC", summary, re.I)
    if estimate:
        return summary, float(estimate.group(1).replace(",", "")) * (1 - SLIPPAGE_PCT / 100)
    return summary, None


def file_trade(argv):
    """File the move; a card filed for the owner answers in plain text, so the ledger says what was filed."""
    try:
        return run_json(argv + ["--json"], "acp trade")
    except Unreadable:
        key = argv[argv.index("--idempotency-key") + 1]
        read = read_request(key, "trade")
        if not read.get("approvalId"):
            raise
        return {"status": "pending_approval", "approvalId": read["approvalId"]}


# --- the owner's approval card: their signed yes to one action the skill then carries out ---------
# Typed data no contract ever executes (Butler's "skill's own off-chain action"): the card is titled
# "Rysk asks: {summary}" and shows every signed row.

APPROVAL_TYPE = "VenueAction"
APPROVAL_CHAIN = BASE
APPROVAL_DOMAIN = {"name": "Rysk", "version": "1", "chainId": APPROVAL_CHAIN}
#: 16 zero bytes, where no contract can be deployed, then this skill's own tag ("rysk"): how
#: Butler tells a skill's own action from a contract's.
APPROVAL_ADDRESS = "0x" + "0" * 32 + "7279736b"
APPROVAL_ROW = re.compile(r"^[A-Z][A-Za-z0-9 ()%.,'/-]{0,39}$")
#: The card holds at most 12 fields: the summary, these rows, and the three that bind it.
APPROVAL_ROWS = (2, 8)
APPROVAL_BINDING = (("key", "string"), ("detailsHash", "bytes32"), ("deadline", "uint64"))
#: A Rysk card is good for this long: the sale is quoted afresh at approval, so a card approved long
#: after it was filed would sell into a market the owner never saw.
APPROVAL_TTL_SEC = 10 * 60


def _field_name(label):
    words = re.findall(r"[A-Za-z0-9]+", label)
    return words[0].lower() + "".join(w[:1].upper() + w[1:].lower() for w in words[1:])


def approval_fields(rows):
    """The typed data's fields for `rows` [(label, value)]: the first row, "Action", is the summary."""
    return [("summary", "string")] + [(_field_name(label), "string") for label, _ in rows[1:]] + list(APPROVAL_BINDING)


def approval_typed(rows, key, details_hash, deadline):
    """The card's typed data, refused unless Butler would file it."""
    if not APPROVAL_ROWS[0] <= len(rows) <= APPROVAL_ROWS[1] or rows[0][0] != "Action":
        raise Refused("an approval has %d to %d rows, Action first, not %d"
                      % (APPROVAL_ROWS[0], APPROVAL_ROWS[1], len(rows)))
    seen = set()
    for label, value in rows:
        value = str(value)
        if not APPROVAL_ROW.match(label) or not 0 < len(value) <= 80 or "\n" in value or "\r" in value:
            raise Refused("approval row %r is not one the card can show" % ("%s: %s" % (label, value))[:60])
        name = _field_name(label)
        if name in seen or name in ("summary", "key", "detailsHash", "deadline"):
            raise Refused("approval row %r appears twice" % label)
        seen.add(name)
    if re.search(r"https?://|butler|bevo|virtuals", str(rows[0][1]), re.I):
        raise Refused("the card's summary may not hold a link or name Butler")
    message = {"summary": str(rows[0][1])}
    message.update({_field_name(label): str(value) for label, value in rows[1:]})
    message.update(key=key, detailsHash=details_hash, deadline=str(deadline))
    return {"domain": {**APPROVAL_DOMAIN, "verifyingContract": APPROVAL_ADDRESS},
            "types": {"EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                                       {"name": "chainId", "type": "uint256"},
                                       {"name": "verifyingContract", "type": "address"}],
                      APPROVAL_TYPE: [{"name": n, "type": t} for n, t in approval_fields(rows)]},
            "primaryType": APPROVAL_TYPE, "message": message}


#: The check a sale asks the Butler to sign as the smart account before filing any card.
CHECK_TYPE = "SigningCheck"
CHECK_TTL_SEC = 10 * 60


def signing_check_typed(summary, account, key, now=None):
    """Typed data that approves nothing: chain HyperEVM, this skill's placeholder contract, the
    account and a key, so the Butler's answer shows whether it signs as the account at once."""
    deadline = int(time.time() if now is None else now) + CHECK_TTL_SEC
    return {"domain": {"name": APPROVAL_DOMAIN["name"], "version": APPROVAL_DOMAIN["version"], "chainId": HYPEREVM,
                       "verifyingContract": APPROVAL_ADDRESS},
            "types": {"EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                                       {"name": "chainId", "type": "uint256"},
                                       {"name": "verifyingContract", "type": "address"}],
                      CHECK_TYPE: [{"name": "summary", "type": "string"}, {"name": "account", "type": "address"},
                                   {"name": "key", "type": "string"}, {"name": "deadline", "type": "uint64"}]},
            "primaryType": CHECK_TYPE,
            "message": {"summary": summary, "account": account, "key": key, "deadline": str(deadline)}}


def approval_digest(typed):
    return typed_digest(typed)


def details_hash(rows, payload):
    """Binds the signature to the exact action stored beside it, not only to what the card shows."""
    return "0x" + keccak256(json.dumps({"rows": rows, "payload": payload}, sort_keys=True,
                                       separators=(",", ":")).encode()).hex()


PLACED_FROM_CAP = 2000
DUTY_SESSION = re.compile(r"^agent:main:bevo:duty:([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$")


def placed_from():
    """Where this run was started from, read only from the environment: a duty's run is
    {"dutyId": uuid}, a chat's {"sessionKey": key}, anything else None."""
    duty = DUTY_SESSION.match(os.environ.get("BEVO_SESSION_ID") or "")
    if duty:
        return {"dutyId": duty.group(1).lower()}
    key = (os.environ.get("BEVO_TURN_SESSION_KEY") or "").strip()
    return {"sessionKey": key} if key and len(key) <= 200 else None


def _placed_dir():
    base = os.environ.get("BEVO_SKILL_DATA_DIR")
    return os.path.join(base, "rysk-finance", "placed-from") if base else None


def _placed_path(directory, wallet, instrument):
    name = hashlib.sha256(("%s|%s" % (str(wallet).lower(), instrument)).encode()).hexdigest()[:32]
    return os.path.join(directory, name + ".json")


def remember_placed_from(wallet, instrument, until):
    """Keep where an order for `instrument` came from, one file per wallet and instrument, until
    `until` (unix seconds). Expired files are pruned and at most PLACED_FROM_CAP are kept. Nothing
    happens without BEVO_SKILL_DATA_DIR or a known source; a failure to write never fails the trade."""
    directory, source = _placed_dir(), placed_from()
    if not directory or not source:
        return
    now = time.time()
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        path = _placed_path(directory, wallet, instrument)
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w") as f:
            json.dump({"placedFrom": source, "at": now, "until": until}, f)
        os.replace(tmp, path)
        kept = []
        for entry in os.listdir(directory):
            if not entry.endswith(".json"):
                continue
            full = os.path.join(directory, entry)
            try:
                with open(full) as f:
                    row = json.load(f)
                if float(row["until"]) < now:
                    os.remove(full)
                else:
                    kept.append((float(row["at"]), full))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        for _, full in sorted(kept)[:max(0, len(kept) - PLACED_FROM_CAP)]:
            os.remove(full)
    except OSError:
        return


def placed_from_of(wallet, instrument):
    directory = _placed_dir()
    if not directory:
        return None
    try:
        with open(_placed_path(directory, wallet, instrument)) as f:
            row = json.load(f)
        source = row["placedFrom"]
        if float(row["until"]) >= time.time() and isinstance(source, dict) and len(source) == 1:
            return source
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


#: What this skill keeps on disk: approvals waiting for the owner, their locks, the Platforms marks.
STATE_DIR = os.environ.get("RYSK_FINANCE_HOME") or os.path.expanduser("~/.rysk-finance")


def approval_path(key):
    return os.path.join(STATE_DIR, "approval-%s.json" % hashlib.sha256(key.encode()).hexdigest()[:32])


def load_approval(key):
    try:
        with open(approval_path(key)) as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return None
    return state if state.get("key") == key else None


#: A key's state file nobody touched for this long is dropped: a container runs one duty after another.
STATE_KEEP_SEC = 90 * 86400


def prune_state(now=None):
    """Drops approval and lock files unused for STATE_KEEP_SEC; never one still executing."""
    now = time.time() if now is None else now
    try:
        names = os.listdir(STATE_DIR)
    except OSError:
        return
    for name in names:
        if not name.startswith("approval-"):
            continue
        path = os.path.join(STATE_DIR, name)
        try:
            if now - os.path.getmtime(path) < STATE_KEEP_SEC:
                continue
            if name.endswith(".json"):
                with open(path) as fh:
                    if json.load(fh).get("status") == "executing":
                        continue
            os.remove(path)
        except (OSError, ValueError, AttributeError):
            pass


def save_approval(state):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    prune_state()
    path = approval_path(state["key"])
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w") as fh:
        json.dump(state, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def request_approval(key, rows, payload, purpose, reading=None, now=None):
    """File the owner's approval card for `rows`, keeping `payload`, the exact action it approves,
    beside it. The waiting answer."""
    now = time.time() if now is None else now
    expires = int(now) + APPROVAL_TTL_SEC
    rows = [[label, str(value)] for label, value in rows]
    typed = approval_typed(rows, key, details_hash(rows, payload), expires)
    card_key = "%s:approve:%s" % (key, os.urandom(4).hex())
    shown = reading if reading is not None else {label: value for label, value in rows[1:]}
    filed = file_signature(["bevo-wallet", "sign-typed-data", "--data", json.dumps(typed),
                            "--chain-id", str(APPROVAL_CHAIN), "--purpose", purpose[:140],
                            "--reading", json.dumps(shown), "--idempotency-key", card_key] + wallet_flag(),
                           "bevo-wallet sign-typed-data")
    state = {"key": key, "card_key": card_key, "rows": rows, "typed": typed, "expires_sec": expires,
             "payload": payload, "status": "filed",
             "filed": filed if filed.get("status") == "signed" or filed.get("signature") else None}
    save_approval(state)
    return approval_waiting(state, filed.get("approvalId"))


def approval_waiting(state, approval_id=None):
    rows = ["%s: %s" % (label, value) for label, value in state["rows"]]
    return {"ready": False, "waiting_for": "approval", "sign_key": state["card_key"], "approval_id": approval_id,
            "approval": rows,
            "card_line": "An approval card shows exactly what I will do: %s. Approve it before %s and run the same "
                         "command again; nothing happens until then."
                         % (state["rows"][0][1], time.strftime("%H:%M UTC", time.gmtime(state["expires_sec"])))}


def verify_approval(state, wallet, outcome, now=None):
    """Refused unless `outcome` is `wallet`'s signature of exactly the typed data built, binding exactly
    the stored action, still in time."""
    now = time.time() if now is None else now
    typed = state["typed"]
    if typed["message"].get("detailsHash") != details_hash(state["rows"], state["payload"]):
        raise Refused("the stored action is not the one the card showed; nothing was done")
    signer = recover_address(approval_digest(typed), outcome.get("signature"))
    if signer is None or signer.lower() != wallet.lower():
        raise Refused("the approval was not signed by your wallet %s; nothing was done" % wallet)
    if now >= state["expires_sec"]:
        raise Refused("the approval expired at %s before it was used; nothing was done"
                      % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(state["expires_sec"])))


def approve(rows, key, wallet, payload=None, purpose="Approve this action", reading=None, now=None):
    """The owner's yes to one action. ("waiting", answer) until the card is signed; then
    ("approved", state) with the stored payload, verified to be `wallet`'s signature of exactly this
    message and unexpired. ("done" | "executing", state) once it ran or started to."""
    state = load_approval(key)
    if state is None:
        return "waiting", request_approval(key, rows, payload, purpose, reading, now)
    raise_if_ended(state)
    if state["status"] in ("done", "executing"):
        return state["status"], state
    if state.get("filed"):
        result, value = "signed", state["filed"]
    else:
        result, value = card_result(state["card_key"])
    if result == "waiting":
        if (time.time() if now is None else now) >= state["expires_sec"]:
            why = "the approval card expired unsigned; nothing was done"
            end_approval(key, why, unsigned=True)
            raise Unsigned(why)
        return "waiting", approval_waiting(state)
    if result in ("refused", "failed"):
        why = "the approval card was not signed (%s); nothing was done" % value
        end_approval(key, why, unsigned=True)
        raise Unsigned(why)
    try:
        verify_approval(state, wallet, value, now)
    except Refused as exc:
        end_approval(key, exc)
        raise
    return "approved", state


ENDED_NOTE = ("this key already ended that way, and it is never filed again: a new attempt is a new quote, "
              "a new yes and a new key")


def end_approval(key, why, unsigned=False):
    """Keep how a key's approval ended (refused, unsigned, lapsed, not filled) instead of forgetting it,
    so running the same command again says so rather than filing a new card for the owner."""
    state = load_approval(key)
    if state is not None and state.get("status") != "done":
        mark_approval(state, "ended", why=str(why), unsigned=bool(unsigned))


def raise_if_ended(state):
    if state and state.get("status") == "ended":
        why = "%s (%s)" % (str(state.get("why") or "it ended").rstrip(". "), ENDED_NOTE)
        raise (Unsigned if state.get("unsigned") else Refused)(why)


def mark_approval(state, status, **extra):
    """Single use: "executing" before the action is sent (never sent twice), "done" with its outcome."""
    state.update(status=status, **extra)
    save_approval(state)
    return state


class key_lock:
    """One run at a time for one idempotency key, across processes: the background run that finishes an
    approved card and a run the owner asked for wait their turn, so the second reads the first's outcome."""

    def __init__(self, key):
        self.key, self.fh = key, None

    def __enter__(self):
        if self.key:
            import fcntl
            os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
            self.fh = open(approval_path(self.key)[:-5] + ".lock", "a")
            fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if self.fh:
            self.fh.close()


#: The background run's pace reading the card, (seconds since the card was filed, seconds between reads):
#: the status reads share 60 a minute with every other read Butler makes.
WATCH_PACE = ((90, 1.5), (600, 5), (None, 15))
#: The Butler expires a sign card left pending this long. Nothing can withdraw one sooner, so the
#: background run stays until then to refuse a signature that comes after the price died.
CARD_PENDING_SEC = 30 * 60
#: A sale card can wait for the allowance card first (10 minutes), then stand for CARD_PENDING_SEC.
WATCH_MAX_SEC = 10 * 60 + CARD_PENDING_SEC + 120
WATCH_ENV = "RYSK_FINANCE_WATCH"
#: Unreadable answers in a row before the background run gives up and says so.
WATCH_FAILS = 5


def _attempt(run, args, anomaly):
    """(exit code, JSON out, stderr line, whether the owner's card went unsigned, the note a refusal
    names for the owner or None)."""
    try:
        return 0, run(args), None, False, None
    except anomaly as exc:
        return 3, getattr(exc, "out", None), "anomaly: %s" % exc, False, None
    except (Refused, ValueError) as exc:
        return 2, None, "refused: %s" % exc, isinstance(exc, Unsigned), getattr(exc, "note", None)
    except Unreadable as exc:
        return 1, None, "error: %s" % exc, False, None


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def watch(out, key):
    """Start (once) the background run that finishes `out`'s card the moment the owner signs it and tells
    them the outcome, so nothing waits for Butler's next turn. `out` unchanged when it cannot start."""
    if AUTO_EXECUTE or os.environ.get(WATCH_ENV) or not shutil.which("bevo-notify"):
        return out
    pid_path = approval_path(key)[:-5] + ".watch"
    try:
        with open(pid_path) as fh:
            pid = int(fh.read().strip())
        if _alive(pid):
            return {**out, "watch_pid": pid}
    except (OSError, ValueError):
        pass
    try:
        log = open(approval_path(key)[:-5] + ".log", "a")
        child = subprocess.Popen([sys.executable, os.path.abspath(sys.argv[0]), *sys.argv[1:]],
                                 env={**os.environ, WATCH_ENV: "1"}, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, start_new_session=True, close_fds=True)
        with open(pid_path, "w") as fh:
            fh.write(str(child.pid))
    except (OSError, AttributeError, TypeError):
        return out
    line = re.sub(r",? *(and |then )?run the same command again(; nothing happens until then)?", "",
                  out.get("card_line") or "")
    if line:
        out = {**out, "card_line": line.rstrip(". ") + ". It goes through the moment you approve, and I will send "
                                                         "you the outcome."}
    return {**out, "watch_pid": child.pid}


def money_text(value):
    return "$%.2f" % value


#: The background run's notes to the owner, by app language: the skill speaks here, not the agent.
NOTES = {
    "en": {"sold": "Done: sold {size} {instrument} on Rysk at {price} each; you received {net} after Rysk's fee, "
                   "and {collateral} USDC is locked until it expires.",
           "done": "Done: what you approved on Rysk went through.",
           "maybe": "Stop: the sale you approved on Rysk may have gone through, but its outcome could not be "
                    "confirmed. Ask me to check your Rysk account before doing anything else.",
           "nothing": "Nothing was sold on Rysk: {why}",
           "unfinished": "I could not finish what you approved on Rysk yet ({why}). Ask me and I will try again.",
           "card": "Rysk's price is on a card: sell {size} {asset} of the {strike} put, you receive {net}. Approve "
                   "before {until} UTC (about {secs} s); later, nothing is sold.",
           "expired": "The price expired before approval; nothing sold — ask again for a new price."},
    "ko": {"sold": "완료: Rysk에서 {instrument} {size} 매도, 개당 {price}. Rysk 수수료 후 {net} 수령, "
                   "담보 {collateral} USDC는 만기까지 묶여 있어요.",
           "done": "완료: Rysk에서 승인한 작업이 처리되었어요.",
           "maybe": "중지: Rysk에서 승인한 매도가 처리되었을 수 있지만 결과를 확인하지 못했어요. 다른 작업 전에 "
                    "Rysk 계정 확인을 요청해 주세요.",
           "nothing": "Rysk에서 매도된 것은 없어요: {why}",
           "unfinished": "승인한 Rysk 작업을 아직 마치지 못했어요 ({why}). 요청하시면 다시 시도할게요.",
           "card": "Rysk 가격 카드가 올라왔어요: {asset} {strike} 풋 {size} 매도, {net} 수령. {until} UTC 전"
                   "(약 {secs}초)에 승인해 주세요. 늦으면 매도되지 않아요.",
           "expired": "승인 전에 가격이 만료되어 매도된 것은 없어요. 새 가격을 원하시면 다시 요청해 주세요."},
    "zh": {"sold": "完成：已在 Rysk 卖出 {size} {instrument}，每个 {price}；扣除 Rysk 费用后您收到 {net}，"
                   "{collateral} USDC 锁定至到期。",
           "done": "完成：您在 Rysk 批准的操作已执行。",
           "maybe": "请停止：您在 Rysk 批准的卖出可能已成交，但无法确认结果。请先让我核实您的 Rysk 账户，再做其他操作。",
           "nothing": "Rysk 上没有卖出任何东西：{why}",
           "unfinished": "我还没能完成您在 Rysk 批准的操作（{why}）。告诉我，我会再试。",
           "card": "Rysk 报价卡片已就绪：卖出 {size} {asset} 行权价 {strike} 的看跌期权，收到 {net}。请在 {until} UTC "
                   "前（约 {secs} 秒）批准，逾期不会卖出。",
           "expired": "批准前报价已过期，没有卖出任何东西。如需新价格，请重新询价。"},
}


def note(name, **values):
    """One note in the owner's language (English when it lacks one). `why` stays the helper's English."""
    words = NOTES.get(locale()) or NOTES["en"]
    return (words.get(name) or NOTES["en"][name]).format(**values)


def outcome_line(out):
    """One plain line for the owner, in their language: what the approved action did."""
    if out.get("op") == "open" and out.get("instrument"):
        return note("sold", size=out.get("filled_size"), instrument=out["instrument"],
                    price=money_text(out.get("avg_price") or 0), net=money_text(out.get("net_usd") or 0),
                    collateral=out.get("collateral_usdc"))
    return note("done")


def notify(line):
    try:
        subprocess.run(["bevo-notify", line], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pass


# --- the Platforms row ----------------------------------------------------------------------------
# The Butler refreshes the row itself 8 s after a chat command or a duty's note that runs this skill.
# What it cannot see happens after the command returned: the background run that carries out an
# approved sale, a deposit landing in the HyperEVM account, a put settling after its expiry. Only
# those are refreshed here.

#: The hub installs the skill under its name: the folder above scripts/.
HUB_NAME = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) or "rysk-finance"
#: Commands whose approved run (the background run that finishes the card) changes what Rysk holds.
BALANCE_OPS = ("open",)
#: Rysk's operator settles a sale on-chain after its confirm answers; its positions list it seconds later.
SETTLE_SEC = 15


def _platforms_here():
    """Only a Butler has a Platforms tab: elsewhere (a developer's shell, the tests) nothing is run."""
    return bool(shutil.which("bevo-platforms"))


def refresh_platforms(wallet, delay=0):
    """Re-read this venue for `wallet` into the owner's Platforms tab, in the background, `delay` seconds
    from now. Best effort: the hourly sync still covers a miss."""
    if not _platforms_here():
        return
    argv = ["bevo-platforms", "sync", "--venue", HUB_NAME, "--wallet", checksummed(wallet)]
    if delay:
        argv = [sys.executable, "-c", "import os, sys, time; time.sleep(float(sys.argv[1])); os.execvp(sys.argv[2], "
                "sys.argv[2:])", str(delay)] + argv
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
    except Exception:  # noqa: BLE001 - a refresh never fails the action that asked for it
        pass


def holdings_mark(account):
    """What a sync would show differently, from an account view: each put not yet settled, each settled
    one, and the HyperEVM USDC to the cent. Spot moves every read and is left out."""
    if not isinstance(account, dict):
        return "none"
    return json.dumps({
        "open": sorted("%s:%s" % (p.get("instrument"), p.get("size")) for p in account.get("positions") or []),
        "settled": sorted(str(s.get("instrument")) for s in account.get("settled") or []),
        "usdc": round(float(account.get("usdc") or 0), 2),
    }, sort_keys=True)


def note_expiries(wallet, account):
    """An account read: each held put's settlement is refreshed after its expiry, whoever sold it (the
    Butler sees no expiry)."""
    held = [p.get("expirySec") for p in (account or {}).get("positions") or [] if p.get("expirySec")]
    if held:
        watch_balance(wallet, expiries=held)


#: How long the watcher follows a deposit: the card may wait, then the bridge.
DEPOSIT_WATCH_SEC = 2 * 3600
#: Rysk settles an expired put some time after expiry: the row is refreshed this long after it, twice.
SETTLE_AFTER_SEC = (60 * 60, 6 * 3600)
#: (seconds since the watcher started, seconds between reads) while a deposit is followed.
BALANCE_PACE = ((600, 20), (3600, 60), (None, 300))
#: Unreadable reads in a row before the watcher stops; the hourly sync still covers it.
BALANCE_FAILS = 10


def _watch_path(wallet):
    return os.path.join(STATE_DIR, "balance-watch-%s.json" % wallet.lower())


def _read_watch(wallet):
    try:
        with open(_watch_path(wallet)) as fh:
            plan = json.load(fh)
        return plan if isinstance(plan, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_watch(wallet, plan):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    tmp = "%s.%d.tmp" % (_watch_path(wallet), os.getpid())
    with open(tmp, "w") as fh:
        json.dump(plan, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, _watch_path(wallet))


def watch_balance(wallet, deposit=False, usdc=None, deposit_key=None, expiries=()):
    """Follow what changes after the command has returned (a deposit landing, a put settling) in one
    background run per wallet, which refreshes the row when it happens. Best effort: never fails the command."""
    if not _platforms_here():
        return
    try:
        with key_lock("balance-watch:%s" % wallet.lower()):
            plan = _read_watch(wallet)
            now = time.time()
            if deposit:
                plan["deposit_until"] = max(plan.get("deposit_until") or 0, now + DEPOSIT_WATCH_SEC)
                if usdc is not None and "deposit_from" not in plan:
                    plan["deposit_from"] = round(float(usdc), 2)
                if deposit_key:
                    plan["deposit_key"] = deposit_key
            due = sorted({int(e) + after for e in expiries for after in SETTLE_AFTER_SEC if int(e) + after > now}
                         | {a for a in plan.get("at") or [] if a > now})
            if due:
                plan["at"] = due
            if not (plan.get("deposit_until") or plan.get("at")):
                return
            if plan.get("pid") and _alive(plan["pid"]):
                _write_watch(wallet, plan)
                return
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rysk.py")
            child = subprocess.Popen([sys.executable, script, "watch-balance", "--wallet", checksummed(wallet)],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True, close_fds=True)
            plan["pid"] = child.pid
            _write_watch(wallet, plan)
    except Exception:  # noqa: BLE001 - a refresh never fails the action that asked for it
        pass


def _deposit_unsent(key):
    """Whether the deposit's card was turned down, lapsed or failed: nothing is on its way."""
    try:
        read = read_request(key, "trade")
    except Unreadable:
        return False
    return read.get("approvalStatus") in ("rejected", "expired", "failed") or read.get("state") in ("failed",)


def balance_watch_loop(wallet, read, now=time.time, sleep=time.sleep):
    """The background run `watch_balance` starts. While a deposit is followed it reads the account
    (`read()`, the account view, its baseline kept in memory) and refreshes the row when the holdings
    change, and once the USDC rises above what it held when the deposit was filed (even before its
    first read). At each settlement time it refreshes once. It stops when nothing is left."""
    started, fails, last = now(), 0, None
    while True:
        following = _read_watch(wallet)
        view = None
        if following.get("deposit_until"):
            try:
                view = read()
                fails = 0
            except Exception:  # noqa: BLE001 - one unreadable read is retried
                fails += 1
        with key_lock("balance-watch:%s" % wallet.lower()):
            plan = _read_watch(wallet)
            t = now()
            if view is not None:
                mark = holdings_mark(view)
                changed = last is not None and mark != last
                last = mark
                usdc = round(float(view.get("usdc") or 0), 2)
                if plan.get("deposit_until") and plan.get("deposit_from") is not None and usdc > plan["deposit_from"]:
                    changed = True
                    for k in ("deposit_until", "deposit_from", "deposit_key"):
                        plan.pop(k, None)
                if changed:
                    refresh_platforms(wallet)
            if plan.get("deposit_until") and plan.get("deposit_key") and _deposit_unsent(plan["deposit_key"]):
                plan["deposit_until"] = 0
            if (plan.get("deposit_until") or 0) <= t:
                for k in ("deposit_until", "deposit_from", "deposit_key"):
                    plan.pop(k, None)
            if any(a <= t for a in plan.get("at") or []):
                plan["at"] = [a for a in plan["at"] if a > t]
                refresh_platforms(wallet)
            if (not plan.get("deposit_until") and not plan.get("at")) or fails >= BALANCE_FAILS:
                try:
                    os.remove(_watch_path(wallet))
                except OSError:
                    pass
                return
            _write_watch(wallet, plan)
        age = now() - started
        if plan.get("deposit_until"):
            pace = next(p for until, p in BALANCE_PACE if until is None or age < until)
        else:
            # Only settlements left: sleep to the next, waking each minute to pick up a later addition.
            pace = max(1, min(60, min(plan["at"]) - now()))
        sleep(pace)


def _after(args, code, out):
    """The background run's approved sale is final (or may have sold): refresh the row, which no chat
    command will. Never on a replay or while a card waits."""
    out = out or {}
    if getattr(args, "op", None) not in BALANCE_OPS or code not in (0, 3):
        return
    if out.get("waiting_for") or out.get("already_done") or (code == 0 and not out):
        return
    try:
        refresh_platforms(wallet_of_owner(), SETTLE_SEC)
    except (Refused, Unreadable, OSError, ValueError):
        pass


def await_card(run, args, anomaly, key):
    """The background run: the same command, again and again at `WATCH_PACE` while it waits on the owner,
    then once it has done (or refused) what they approved, a note saying so. An unsigned card ends quietly.
    A card it filed itself (`announce`) is said the moment it is filed."""
    start = paced_from = time.time()
    fails = 0
    while True:
        with key_lock(key):
            code, out, why, unsigned, named = _attempt(run, args, anomaly)
        if code == 0 and (out or {}).get("announce"):
            notify(out.pop("announce"))
            # A card filed now has a price that lives under a minute: read it at the quick pace again.
            paced_from = time.time()
        age = time.time() - start
        waiting = code == 0 and (out or {}).get("waiting_for")
        if (waiting or code == 1) and age < WATCH_MAX_SEC and fails < WATCH_FAILS:
            fails = fails + 1 if code == 1 else 0
            since = time.time() - paced_from
            time.sleep(next(pace for until, pace in WATCH_PACE if until is None or since < until))
            continue
        break
    print(json.dumps({"code": code, "out": out, "why": why}))
    _after(args, code, out)
    if waiting or unsigned or (out or {}).get("already_done"):
        return code
    if code == 0:
        notify(outcome_line(out))
    elif code == 3:
        notify(note("maybe"))
    elif code == 2:
        notify(note(named) if named else note("nothing", why=why.split(": ", 1)[-1]))
    else:
        notify(note("unfinished", why=why.split(": ", 1)[-1]))
    return code


ERROR_CODES = {1: "unreadable", 2: "refused", 3: "may_have_acted"}


def envelope(code, out, why):
    """What stdout carries, in the shape a duty's `bevo.run` reads: `ok` on every answer, and a refusal
    as `{ok: false, error}` too, not only on stderr."""
    if code == 0:
        return {"ok": True, **(out or {})}
    reason = (why or "").split(": ", 1)[-1]
    return {**(out or {}), "ok": False, "error": {"code": ERROR_CODES.get(code, "unexpected"), "message": reason}}


def serve(run, args, anomaly, show=None):
    """A command's main: JSON on stdout, the reason on stderr, and its exit code (0 done or waiting,
    1 a read failed, 2 refused, 3 may have acted). A card filed for the owner is finished by `watch`."""
    key = getattr(args, "idempotency_key", None)
    if key and os.environ.get(WATCH_ENV):
        return await_card(run, args, anomaly, key)
    with key_lock(key):
        code, out, why, _, _ = _attempt(run, args, anomaly)
    if code == 0 and out:
        out.pop("announce", None)
    if code == 0 and key and out.get("waiting_for"):
        out = watch(out, key)
    print((show or (lambda o: json.dumps(o, indent=2, ensure_ascii=False)))(envelope(code, out, why)))
    if why:
        print(why, file=sys.stderr)
    return code
