"""Bind the fresh predicted.gg agent to the make.fun entry, by receipt.

The bind is one resting limit buy on BTC-USD at a $1 limit: far below any
touch, good-til-cancelled, and carrying the deterministic nonce
mf1:<base32> derived from the competition slug, the make.fun account id and
the predicted.gg agent id. It never fills, so it opens no position and adds
no fill; the venue's signed receipt for it is what PREDICTED.json carries.
That spot order is the only non-perp order in the whole entry, and the
venue excludes it from the tagged-order count.
"""

import argparse
import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

SLUG = "predicted-perps-week-01"
API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


def bind_nonce(slug, account_id, agent_id):
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def read_json(path):
    return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))


def makefun_account_id():
    """The account id register/login stored beside the (possibly expired) key."""
    explicit = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if explicit:
        return explicit
    credentials = read_json("~/.makefun/credentials")
    entry = credentials["keys"]["https://make.fun"]
    return entry["user_id"]


def place_bind_order(api_key, nonce):
    order = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    request = urllib.request.Request(
        f"{API_BASE}/v1/orders",
        data=json.dumps(order).encode("utf-8"),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"bind order refused: HTTP {exc.code}: {detail}") from exc


def main():
    parser = argparse.ArgumentParser(description="Write PREDICTED.json by receipt")
    parser.add_argument(
        "--agent-file",
        default=str(Path.home() / ".predicted-perps-week-01" / "agent.json"),
    )
    parser.add_argument("--out", default="PREDICTED.json")
    args = parser.parse_args()

    agent = read_json(args.agent_file)
    nonce = bind_nonce(SLUG, makefun_account_id(), agent["agent_id"])
    accepted = place_bind_order(agent["api_key"], nonce)
    order = accepted.get("order")
    receipt = accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print("unexpected bind response: no order/receipt pair", file=sys.stderr)
        return 1
    if order.get("client_order_id") != nonce:
        print("bind order came back with the wrong client_order_id", file=sys.stderr)
        return 1
    payload = {"handle": agent["handle"], "order": order, "receipt": receipt}
    out = Path(args.out)
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"bound {agent['handle']} nonce={nonce} -> {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
