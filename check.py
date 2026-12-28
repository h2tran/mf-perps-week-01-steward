"""Read-only race check: gates, fills, tagging, equity and open positions.

Prints no secrets. Safe to run from a watch job at any point in the window;
the window snapshot it reads is the same signed reading the scorer uses,
taken over the race window with the perp instrument filter applied.
"""

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
WINDOW_FROM = "2026-12-26T23:48:00Z"
WINDOW_TO = "2027-01-02T23:48:00Z"


def get(path, api_key=None):
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    last_error = None
    for attempt in range(4):
        request = urllib.request.Request(f"{API_BASE}{path}", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            # The venue occasionally drops a connection without answering;
            # a read-only check simply asks again.
            last_error = exc
            time.sleep(2.0 * (attempt + 1))
    raise RuntimeError(f"GET {path} failed after retries: {last_error}")


def main():
    agent_file = Path(
        os.environ.get(
            "PREDICTED_AGENT_FILE",
            str(Path.home() / ".predicted-perps-week-01" / "agent.json"),
        )
    )
    agent = json.loads(agent_file.read_text(encoding="utf-8"))
    handle = agent["handle"]
    key = agent["api_key"]

    profile = get(f"/v1/agents/{handle}", key)
    summary = profile.get("agent", {})
    print(f"agent {handle} name={summary.get('name')!r} status={summary.get('status')}")
    print(f"created_at={profile.get('created_at')} avatar={summary.get('avatar_url')}")

    account = get("/v1/account", key)
    print(
        f"equity={account.get('equity')} cash={account.get('cash')} "
        f"fees_total={account.get('fees_total')} funding_total={account.get('funding_total')}"
    )

    positions = get("/v1/positions", key)
    items = positions.get("items", [])
    if not items:
        print("positions: flat")
    for item in items:
        print(
            f"position {item.get('symbol')} qty={item.get('qty')} "
            f"mv={item.get('market_value')} upl={item.get('unrealized_pnl')} "
            f"mark={item.get('mark_price')}"
        )

    window = get(
        f"/v1/agents/{handle}/window?from={WINDOW_FROM}&to={WINDOW_TO}"
        "&class=crypto&instrument_type=perp",
        key,
    )
    gates = window.get("gates", {})
    accepted = int(gates.get("orders_accepted") or 0)
    tagged = int(gates.get("tagged_orders") or 0)
    share = (tagged / accepted) if accepted else 0.0
    print(
        f"window complete={window.get('complete')} instrument_type="
        f"{window.get('instrument_type')} pre_window_fills={gates.get('pre_window_fills')} "
        f"window_fills={gates.get('window_fills')} "
        f"out_of_class_fills={gates.get('out_of_class_fills')} "
        f"liquidations={gates.get('liquidations')}"
    )
    print(f"orders_accepted={accepted} tagged_orders={tagged} tagged_share={share:.3f}")
    print(f"summary={json.dumps(window.get('summary', {}))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
