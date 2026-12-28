"""Meridian Perp Steward: a conservative live crypto-perps bot for predicted.gg.

Design, in one paragraph: gamma=10 MPPM punishes variance far more than it
rewards raw return, so this bot trades like a steward, not a gambler. It holds
small, diversified slices of the three deepest USD perpetuals (BTC, ETH, SOL),
sized by a volatility-normalised trend score with a funding tilt, never more
than about a fifth of equity in gross exposure. Entries are sliced into small
tranches so no single fill matters and the race minimum of ten fills is met
early with margin. Hard guards sit above the signal: a per-symbol stop, a
portfolio drawdown brake that flattens and pauses, a trailing-profit lock,
size tapering into the final day, and a full flatten well before the close.
Every race order is a crypto perpetual tagged mf1.<commit8>.<n>; the only
spot order this programme ever sends is the never-filling bind order in
bind.py, which the venue excludes from the tagged-order count.

Runs on the entrant's own machine with the Python standard library only.
The agent key is read from a mode-600 file outside the repository and is
never printed or committed.
"""

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
# Signal prices come from Coinbase spot candles and funding from OKX swaps:
# both answer promptly from this machine, while the Hyperliquid public API
# times out. They only inform the signal; every order is still a predicted.gg
# crypto perpetual, so asset-class purity is untouched.
CANDLE_BASE = "https://api.exchange.coinbase.com/products"
FUNDING_BASE = "https://www.okx.com/api/v5/public/funding-rate"
# predicted.gg sits behind a CDN that refuses the default Python user agent.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

COINS = ("BTC", "ETH", "SOL")
SYMBOL_OF = {coin: f"{coin}-PERP.HYPERLIQUID" for coin in COINS}

RACE_END = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc)
FLATTEN_AT = RACE_END - timedelta(hours=3, minutes=48)  # Jan 2, 20:00 UTC
TAPER_AT = datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)
DEEP_TAPER_AT = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)

MAX_SYMBOL_FRAC = 0.08      # per-symbol target cap, share of equity
MIN_SYMBOL_FRAC = 0.02      # always-in floor slice while the race is young
MAX_GROSS_FRAC = 0.20       # portfolio gross cap, share of equity
EARLY_TRANCHE_USD = 550.0   # small slices first: many fills, tiny impact
LATE_TRANCHE_USD = 3000.0   # after the opening hours, rebalance in fewer cuts
EARLY_HOURS = 6.0
MIN_TRADE_USD = 200.0
REBALANCE_BAND_USD = 600.0
SYMBOL_STOP_FRAC = 0.0035   # close a symbol losing 0.35% of equity
PORTFOLIO_BRAKE_FRAC = 0.01  # flatten + pause at 1% below starting equity
TRAILING_ARM_FRAC = 0.015   # arm the profit lock once up 1.5%
TRAILING_GIVEBACK_FRAC = 0.006
TICK_SECONDS = 300


def stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(message):
    print(f"[{stamp()}] {message}", flush=True)


def http_json(url, payload=None, api_key=None, timeout=20, attempts=3):
    """One JSON call with a timeout and bounded retry.

    Retrying an order POST is safe here because client_order_id is the
    venue's idempotency key: a repeat with the same body replays the first
    acceptance instead of placing a second order.
    """
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    last_error = None
    for attempt in range(attempts):
        request = urllib.request.Request(
            url, data=body, headers=headers,
            method="POST" if body is not None else "GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
            if exc.code < 500 and exc.code != 429:
                raise RuntimeError(f"HTTP {exc.code} {url}: {detail}") from exc
            last_error = RuntimeError(f"HTTP {exc.code} {url}: {detail}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last_error = exc
        if attempt + 1 < attempts:
            time.sleep(2.0 * (attempt + 1))
    raise RuntimeError(f"call failed after {attempts} tries: {url}: {last_error}")


class Venue:
    """Thin predicted.gg client: account, positions, and tagged perp orders."""

    def __init__(self, api_key, commit8, state):
        self.api_key = api_key
        self.commit8 = commit8
        self.state = state

    def account(self):
        return http_json(f"{API_BASE}/v1/account", api_key=self.api_key)

    def positions(self):
        doc = http_json(f"{API_BASE}/v1/positions", api_key=self.api_key)
        held = {}
        for item in doc.get("items", []):
            symbol = str(item.get("symbol", ""))
            if symbol in SYMBOL_OF.values():
                held[symbol] = item
        return held

    def place(self, symbol, side, effect, notional=None, qty=None):
        # The counter is persisted before the call so a crash can never
        # reuse a client_order_id the venue has already seen.
        self.state["seq"] = int(self.state.get("seq", int(time.time()))) + 1
        save_state(self.state)
        client_id = f"mf1.{self.commit8}.{self.state['seq']}"
        order = {
            "client_order_id": client_id,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
            "position_effect": effect,
        }
        if notional is not None:
            order["notional"] = f"{notional:.2f}"
        else:
            order["qty"] = qty
        accepted = http_json(
            f"{API_BASE}/v1/orders", payload=order, api_key=self.api_key
        )
        placed = accepted.get("order", {}) if isinstance(accepted, dict) else {}
        size = order.get("notional") or order.get("qty")
        log(
            f"order {client_id} {side} {size} {symbol} ({effect}) "
            f"status={placed.get('status')} filled={placed.get('filled_qty')} "
            f"avg={placed.get('avg_fill_price')} fees={placed.get('fees')}"
        )
        return placed


def fetch_candles(coin, hours=96):
    """Hourly closes, oldest first, from Coinbase spot as the signal proxy.

    Rows arrive newest first as [time, low, high, open, close, volume].
    Only the most recent `hours` closes are kept.
    """
    url = f"{CANDLE_BASE}/{coin}-USD/candles?granularity=3600"
    rows = http_json(url, timeout=15)
    closes = []
    for row in rows or []:
        try:
            close = float(row[4])
        except (IndexError, TypeError, ValueError):
            continue
        if math.isfinite(close) and close > 0:
            closes.append(close)
    closes.reverse()
    return closes[-hours:]


def fetch_funding():
    """Hourly-equivalent funding per coin; positive means longs pay shorts.

    OKX quotes its swap funding per eight hours, so the rate is divided by
    eight to sit on the same hourly scale the tilt was tuned for.
    """
    funding = {}
    for coin in COINS:
        url = f"{FUNDING_BASE}?instId={coin}-USDT-SWAP"
        doc = http_json(url, timeout=15)
        rows = doc.get("data") or []
        if rows:
            funding[coin] = float(rows[0].get("fundingRate") or 0.0) / 8.0
    return funding


def trend_score(closes, funding_rate):
    """Volatility-normalised momentum in (-1, 1), tilted against funding."""
    if len(closes) < 30:
        return 0.0, 0.0
    last = closes[-1]
    momentum = 0.5 * math.log(last / closes[-7]) + 0.5 * math.log(last / closes[-25])
    hourly = [
        math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 48, len(closes))
    ]
    mean = sum(hourly) / len(hourly)
    variance = sum((r - mean) ** 2 for r in hourly) / max(1, len(hourly) - 1)
    hourly_vol = math.sqrt(variance)
    daily_vol = hourly_vol * math.sqrt(24)
    scale = max(hourly_vol * math.sqrt(6), 0.004)
    score = math.tanh(0.7 * momentum / scale)
    # Crowded longs paying rich funding are a headwind, and vice versa.
    score -= 0.15 * math.tanh(funding_rate / 0.0001)
    return max(-1.0, min(1.0, score)), daily_vol


def target_fractions(scores, vols, size_scale, young):
    targets = {}
    for coin in COINS:
        score = scores.get(coin, 0.0)
        frac = MAX_SYMBOL_FRAC * score
        if young:
            # Always-in floor: even a faint signal holds a small slice in
            # its direction, which also builds the fill count early.
            floor = MIN_SYMBOL_FRAC if score >= 0 else -MIN_SYMBOL_FRAC
            if abs(frac) < MIN_SYMBOL_FRAC:
                frac = floor
        elif abs(score) < 0.18:
            frac = 0.0
        if vols.get(coin, 0.0) > 0.06:
            frac *= 0.5
        targets[coin] = frac * size_scale
    gross = sum(abs(v) for v in targets.values())
    if gross > MAX_GROSS_FRAC:
        shrink = MAX_GROSS_FRAC / gross
        targets = {coin: frac * shrink for coin, frac in targets.items()}
    return targets


def state_path():
    return Path(
        os.environ.get(
            "STEWARD_STATE_FILE",
            str(Path.home() / ".predicted-perps-week-01" / "state.json"),
        )
    )


def load_state():
    path = state_path()
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log("state file unreadable; starting a fresh one")
    return {"seq": int(time.time()), "started_at": stamp()}


def save_state(state):
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def close_position(venue, symbol, held, reason):
    qty = float(held.get("qty") or 0.0)
    if qty == 0.0:
        return False
    side = "sell" if qty > 0 else "buy"
    venue.place(symbol, side, "close", qty=format(abs(qty), ".10g"))
    log(f"closed {symbol} ({reason})")
    return True


def flatten(venue, reason):
    held = venue.positions()
    if not held:
        log(f"flatten ({reason}): already flat")
        return
    for symbol, item in held.items():
        try:
            close_position(venue, symbol, item, reason)
        except Exception as exc:  # keep closing the rest of the book
            log(f"flatten {symbol} failed: {exc}")


def parse_time(text):
    if not text:
        return None
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def run_tick(venue, state):
    now = datetime.now(timezone.utc)
    account = venue.account()
    equity = float(account.get("equity") or 0.0)
    if equity <= 0:
        raise RuntimeError("account equity unavailable")
    state.setdefault("start_equity", equity)
    state["peak_equity"] = max(float(state.get("peak_equity", equity)), equity)
    state["last_equity"] = equity
    state["last_tick"] = stamp()
    save_state(state)
    log(
        f"tick equity={equity:.2f} start={state['start_equity']:.2f} "
        f"peak={state['peak_equity']:.2f} fees={account.get('fees_total')} "
        f"funding={account.get('funding_total')}"
    )

    if now >= FLATTEN_AT:
        flatten(venue, "pre-close flatten")
        state["done"] = True
        save_state(state)
        return

    paused_until = parse_time(state.get("paused_until"))
    if paused_until and now < paused_until:
        log(f"paused until {state['paused_until']}; holding flat")
        return

    start_equity = float(state["start_equity"])
    peak = float(state["peak_equity"])
    brake_hit = equity <= start_equity * (1 - PORTFOLIO_BRAKE_FRAC)
    lock_hit = (
        peak >= start_equity * (1 + TRAILING_ARM_FRAC)
        and equity <= peak * (1 - TRAILING_GIVEBACK_FRAC)
    )
    if brake_hit or lock_hit:
        reason = "drawdown brake" if brake_hit else "trailing profit lock"
        flatten(venue, reason)
        resume = now + timedelta(hours=24 if brake_hit else 12)
        state["paused_until"] = resume.strftime("%Y-%m-%dT%H:%M:%SZ")
        state["size_scale"] = float(state.get("size_scale", 1.0)) * 0.5
        # Re-arm from here so the same drawdown does not retrigger forever.
        state["start_equity"] = equity
        state["peak_equity"] = equity
        save_state(state)
        log(f"{reason}: flat, paused until {state['paused_until']}, size halved")
        return

    held = venue.positions()
    cooldowns = state.setdefault("cooldowns", {})
    for coin in COINS:
        symbol = SYMBOL_OF[coin]
        item = held.get(symbol)
        if not item:
            continue
        unrealised = item.get("unrealized_pnl")
        if unrealised is not None and float(unrealised) <= -SYMBOL_STOP_FRAC * equity:
            log(f"{symbol} stop: unrealised {unrealised} on equity {equity:.2f}")
            if close_position(venue, symbol, item, "symbol stop"):
                cooldowns[coin] = (now + timedelta(hours=12)).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                save_state(state)
                held.pop(symbol, None)

    scores, vols, prices = {}, {}, {}
    funding = {}
    try:
        funding = fetch_funding()
    except Exception as exc:
        log(f"funding feed failed, trading without the tilt: {exc}")
    for coin in COINS:
        closes = fetch_candles(coin)
        if not closes:
            raise RuntimeError(f"no candles for {coin}")
        prices[coin] = closes[-1]
        scores[coin], vols[coin] = trend_score(closes, funding.get(coin, 0.0))
    log(
        "scores "
        + " ".join(
            f"{coin}={scores[coin]:+.2f}@{prices[coin]:.4g}"
            f"(vol{vols[coin]:.1%},fund{funding.get(coin, 0.0):+.5f})"
            for coin in COINS
        )
    )

    started = parse_time(state.get("started_at")) or now
    age_hours = (now - started).total_seconds() / 3600.0
    young = age_hours < 48
    size_scale = float(state.get("size_scale", 1.0))
    if now >= DEEP_TAPER_AT:
        size_scale *= 0.25
    elif now >= TAPER_AT:
        size_scale *= 0.5
    targets = target_fractions(scores, vols, size_scale, young)
    tranche = EARLY_TRANCHE_USD if age_hours < EARLY_HOURS else LATE_TRANCHE_USD

    for coin in COINS:
        symbol = SYMBOL_OF[coin]
        item = held.get(symbol, {})
        current_mv = float(item.get("market_value") or 0.0)
        current_qty = float(item.get("qty") or 0.0)
        if current_mv == 0.0 and current_qty != 0.0:
            current_mv = current_qty * prices[coin]
        target_mv = targets[coin] * equity
        cool_until = parse_time(cooldowns.get(coin))
        if cool_until and now < cool_until:
            target_mv = 0.0
        delta = target_mv - current_mv
        log(
            f"{symbol} held_mv={current_mv:.2f} target_mv={target_mv:.2f} "
            f"delta={delta:.2f}"
        )
        flipping = current_mv != 0.0 and target_mv != 0.0 and (
            (current_mv > 0) != (target_mv > 0)
        )
        if flipping or (target_mv == 0.0 and current_mv != 0.0):
            if abs(current_mv) >= MIN_TRADE_USD or target_mv == 0.0:
                close_position(venue, symbol, item, "signal flip/exit")
            continue
        if abs(delta) < max(MIN_TRADE_USD, REBALANCE_BAND_USD if age_hours >= EARLY_HOURS else 0):
            continue
        growing = abs(target_mv) > abs(current_mv)
        if growing:
            notional = min(abs(delta), tranche)
            side = "buy" if target_mv > 0 else "sell"
            venue.place(symbol, side, "open", notional=notional)
        else:
            qty = abs(delta) / prices[coin]
            side = "sell" if current_mv > 0 else "buy"
            venue.place(symbol, side, "close", qty=format(qty, ".10g"))


def load_agent():
    path = Path(
        os.environ.get(
            "PREDICTED_AGENT_FILE",
            str(Path.home() / ".predicted-perps-week-01" / "agent.json"),
        )
    )
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not doc.get("api_key"):
        raise RuntimeError(f"no api_key in {path}")
    return doc


def main():
    parser = argparse.ArgumentParser(description="Meridian Perp Steward bot")
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    parser.add_argument("--flatten", action="store_true", help="close everything and exit")
    args = parser.parse_args()

    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        print("RACE_COMMIT8 must be the first 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    agent = load_agent()
    state = load_state()
    venue = Venue(agent["api_key"], commit8, state)
    log(f"steward starting for {agent.get('handle')} commit8={commit8}")
    if args.flatten:
        flatten(venue, "manual flatten")
        return 0
    while True:
        try:
            run_tick(venue, state)
        except Exception as exc:
            # A dead tick must never kill the race: log, back off, retry.
            log(f"tick error (will retry): {exc}")
        if args.once or state.get("done"):
            break
        time.sleep(TICK_SECONDS)
    log("steward exiting")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
