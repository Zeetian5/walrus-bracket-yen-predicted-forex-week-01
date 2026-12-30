#!/usr/bin/env python3
"""Walrus Bracket Yen — predicted-forex-week-01 live bot.

Bracket FX pattern (studied from the board leader): split long/short by
trend, one profit target a day, then bank flat. One agent, so the bracket
is: pick the major pair with the strongest venue trend, go one direction
all-in at 19.9x gross (full margin, venue cap 20x), bank +5% on the UTC
day and pause flat, wide day stop -2.2% flatten and pause. Brake tiers
shrink gross before the stop. Slices <=23.5% equity/order (venue cap 25%),
16s pacing, <=30 orders/cycle, seq persisted before every POST, every race
order tagged mf1.<commit8>.<n>.
"""
import argparse
import fcntl
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta

API = os.environ.get("PREDICTED_API_URL", "https://predicted.gg")
CRED_PATH = os.path.expanduser("~/.predicted/agent-forex-week3.json")
STATE_PATH = os.path.expanduser("~/.predicted/forex-week3-state.json")
DEADLINE = datetime(2027, 1, 4, 22, 0, tzinfo=timezone.utc)

# symbol, price slug, base-is-USD (qty == USD notional)
PAIRS = [
    ("USD-JPY.MASSIVE_FX", "usd-jpy", True),
    ("EUR-USD.MASSIVE_FX", "eur-usd", False),
    ("AUD-USD.MASSIVE_FX", "aud-usd", False),
    ("GBP-USD.MASSIVE_FX", "gbp-usd", False),
    ("USD-CAD.MASSIVE_FX", "usd-cad", True),
    ("USD-CHF.MASSIVE_FX", "usd-chf", True),
]
TARGET_GROSS_X = 19.9
SLICE_FRAC = 0.235
PACING_S = 16
MAX_ORDERS_CYCLE = 30
DAY_TARGET = 0.05
DAY_STOP = -0.022
BRAKE1, BRAKE1_X = -0.012, 15.0
BRAKE2, BRAKE2_X = -0.018, 10.0
PEAK_STOP, PEAK_HALT_H = -0.035, 6
FLIP_MIN = 0.05


def now_utc():
    return datetime.now(timezone.utc)


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_PATH)


def api_key():
    return load_json(CRED_PATH, {})["api_key"]


def http(method, path, body=None, auth=True, retries=4):
    """curl transport: venue chunked identity bodies truncate under urllib;
    --compressed is reliable. Returns (status, parsed_json_or_None)."""
    last = (0, None)
    for attempt in range(retries):
        cmd = ["curl", "-s", "--compressed", "-w", "\n%{http_code}",
               "-X", method, API + path]
        if auth:
            cmd += ["-H", "Authorization: Bearer " + api_key()]
        if body is not None:
            cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
        try:
            out = subprocess.check_output(cmd, timeout=40)
            raw, code = out.rsplit(b"\n", 1)
            status = int(code)
            try:
                parsed = json.loads(raw) if raw else None
            except Exception:
                parsed = None
            last = (status, parsed)
            if status < 500 and parsed is not None:
                return last
        except Exception:
            last = (0, None)
        if attempt < retries - 1:
            time.sleep(2 * (attempt + 1))
    return last


def prices(slug, window):
    status, data = http("GET", f"/v1/assets/fx/{slug}/prices?window={window}",
                        auth=False)
    if status != 200 or not data:
        return []
    pts = data.get("points") or data.get("prices") or data.get("items") or []
    out = []
    for p in pts:
        try:
            out.append(float(p.get("price") or p.get("close") or p.get("value")))
        except Exception:
            pass
    return [x for x in out if x > 0]


def ema(values, span):
    if not values:
        return 0.0
    k = 2.0 / (span + 1)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e


def trend_score(p7, p1):
    """Blend 7d return, 1d return and EMA12/48 gap, tanh-squashed."""
    if len(p7) < 10 or len(p1) < 10:
        return 0.0
    ret7 = p7[-1] / p7[0] - 1
    ret1 = p1[-1] / p1[0] - 1
    gap = ema(p1, 12) / ema(p1, 48) - 1 if ema(p1, 48) else 0.0
    return math.tanh((ret7 * 60 + ret1 * 120 + gap * 300) / 3)


def pick_pair(scores):
    """Strongest |score| major wins; USD-JPY is the home pair on ties."""
    best = max(PAIRS, key=lambda p: abs(scores.get(p[0], 0.0)))
    if abs(scores.get(best[0], 0.0)) < FLIP_MIN:
        return PAIRS[0], scores.get(PAIRS[0][0], 0.0)
    return best, scores[best[0]]


def direction(score, current_sign):
    if score > FLIP_MIN:
        return 1
    if score < -FLIP_MIN:
        return -1
    return current_sign or 1


def gross_cap_x(day_ret, hours_to_deadline, margin_cap_x=None):
    cap = TARGET_GROSS_X
    if day_ret <= BRAKE2:
        cap = min(cap, BRAKE2_X)
    elif day_ret <= BRAKE1:
        cap = min(cap, BRAKE1_X)
    if hours_to_deadline <= 6:
        cap = min(cap, TARGET_GROSS_X / 2)
    if margin_cap_x:
        cap = min(cap, margin_cap_x)
    return cap


def bracket_action(day_ret, peak_ret, state, now):
    """Return 'bank', 'day_stop', 'peak_stop', 'paused' or None."""
    paused_until = state.get("paused_until")
    if paused_until and now < datetime.fromisoformat(paused_until):
        return "paused"
    if day_ret >= DAY_TARGET:
        return "bank"
    if day_ret <= DAY_STOP:
        return "day_stop"
    if peak_ret <= PEAK_STOP:
        return "peak_stop"
    return None


def slice_qty(notional_usd, price, base_is_usd):
    qty = notional_usd if base_is_usd else notional_usd / price
    return max(1, int(qty))


def fmt_qty(q):
    return str(int(q))


class Bot:
    def __init__(self, live, commit8, sleep=time.sleep):
        self.live = live
        self.commit8 = commit8
        self.sleep = sleep
        self.state = load_json(STATE_PATH, {})
        self.state.setdefault("seq", 0)
        self.orders_sent = 0
        self.stop_cycle = False

    def next_tag(self):
        self.state["seq"] += 1
        save_state(self.state)  # persisted before POST: no tag reuse on crash
        return f"mf1.{self.commit8}.{self.state['seq']}"

    def place(self, symbol, side, qty, effect):
        if self.orders_sent >= MAX_ORDERS_CYCLE or self.stop_cycle:
            return None
        if not self.live:
            self.orders_sent += 1
            return {"dry_run": {"symbol": symbol, "side": side,
                                "qty": fmt_qty(qty),
                                "position_effect": effect}}
        body = {"client_order_id": self.next_tag(), "symbol": symbol,
                "asset_class": "fx", "side": side, "qty": fmt_qty(qty),
                "type": "market", "time_in_force": "gtc",
                "position_effect": effect}
        status, data = http("POST", "/v1/orders", body, retries=1)
        self.orders_sent += 1
        if status == 429:
            self.stop_cycle = True
            print("429 rate_limited: stop cycle")
            return data
        order = (data or {}).get("order") or {}
        reason = order.get("reason") or (data or {}).get("code") or ""
        if reason == "volume_cap" or "volume" in str(reason):
            self.stop_cycle = True
            print("volume_cap: stop cycle")
        if reason in ("insufficient_margin", "margin") or "margin" in str(reason):
            self.stop_cycle = True
            gross = self.state.get("last_gross_x") or TARGET_GROSS_X
            self.state["margin_cap_x"] = max(5.0, gross * 0.9)
            self.state["margin_cap_until"] = (
                now_utc() + timedelta(minutes=65)).isoformat()
            save_state(self.state)
            print(f"margin refusal: cap gross {self.state['margin_cap_x']:.1f}x 65m")
        if self.orders_sent < MAX_ORDERS_CYCLE:
            self.sleep(PACING_S)
        return data

    def close_position(self, pos, equity):
        """Close one position in slice-sized chunks, exact qty on last chunk."""
        qty = float(pos["qty"])
        mv = abs(float(pos.get("market_value") or 0))
        side = "sell" if qty > 0 else "buy"
        remaining = abs(qty)
        per_unit = mv / remaining if remaining and mv else 0
        while remaining > 0 and not self.stop_cycle \
                and self.orders_sent < MAX_ORDERS_CYCLE:
            if per_unit:
                chunk = min(remaining, SLICE_FRAC * equity / per_unit)
            else:
                chunk = remaining
            chunk = max(1, int(chunk)) if chunk < remaining else remaining
            self.place(pos["symbol"], side, chunk, "close")
            remaining -= chunk
            if chunk <= 0:
                break

    def run_once(self):
        now = now_utc()
        status, account = http("GET", "/v1/account")
        if status != 200 or not account:
            print("account read failed: abort, no blind trading")
            return {"error": "account_read"}
        status, posdata = http("GET", "/v1/positions")
        if status != 200 or posdata is None:
            print("positions read failed: abort, no blind trading")
            return {"error": "positions_read"}
        equity = float(account["equity"])
        positions = [p for p in posdata.get("items", [])
                     if float(p.get("qty") or 0) != 0]
        fx = next((d for d in account.get("domains", [])
                   if d.get("domain") == "fx"), {})
        in_session = fx.get("in_session", True)

        day = now.strftime("%Y-%m-%d")
        if self.state.get("day") != day:
            self.state.update(day=day, day_anchor=equity, peak=equity)
            self.state.pop("paused_until", None)
            save_state(self.state)
        anchor = float(self.state.get("day_anchor") or equity)
        peak = max(float(self.state.get("peak") or equity), equity)
        self.state["peak"] = peak
        day_ret = equity / anchor - 1 if anchor else 0.0
        peak_ret = equity / peak - 1 if peak else 0.0
        hours_left = (DEADLINE - now).total_seconds() / 3600

        gross = sum(abs(float(p.get("market_value") or 0)) for p in positions)
        self.state["last_gross_x"] = gross / equity if equity else 0
        save_state(self.state)
        summary = {"equity": equity, "gross_x": round(gross / equity, 2),
                   "day_ret": round(day_ret, 4), "in_session": in_session,
                   "positions": [p["symbol"] for p in positions]}

        if not in_session:
            print("fx out of session: no orders", summary)
            return summary

        action = bracket_action(day_ret, peak_ret, self.state, now)
        if hours_left <= 2:
            action = action or "deadline_flat"
        if action:
            for pos in positions:
                self.close_position(pos, equity)
            if action == "bank" or action == "day_stop":
                tomorrow = (now + timedelta(days=1)).replace(
                    hour=0, minute=0, second=0, microsecond=0)
                self.state["paused_until"] = tomorrow.isoformat()
            elif action == "peak_stop":
                self.state["paused_until"] = (
                    now + timedelta(hours=PEAK_HALT_H)).isoformat()
                self.state["peak"] = equity
            save_state(self.state)
            summary.update(action=action, orders_sent=self.orders_sent)
            print(summary)
            return summary

        scores, last_price = {}, {}
        for symbol, slug, _ in PAIRS:
            p7, p1 = prices(slug, "7d"), prices(slug, "1d")
            scores[symbol] = trend_score(p7, p1)
            if p1:
                last_price[symbol] = p1[-1]
        (symbol, slug, base_usd), score = pick_pair(scores)
        current = next((p for p in positions if p["symbol"] == symbol), None)
        cur_sign = 0
        if current:
            cur_sign = 1 if float(current["qty"]) > 0 else -1
        want = direction(score, cur_sign)
        summary.update(pair=symbol, score=round(score, 3),
                       scores={k: round(v, 3) for k, v in scores.items()},
                       want=want)

        # Foreign pairs and wrong-side positions close first; open next cycle.
        wrong = [p for p in positions if p["symbol"] != symbol
                 or (1 if float(p["qty"]) > 0 else -1) != want]
        if wrong:
            for pos in wrong:
                self.close_position(pos, equity)
            summary.update(action="close_first", orders_sent=self.orders_sent)
            print(summary)
            return summary

        if hours_left <= 12:
            summary.update(action="no_opens_t12", orders_sent=0)
            print(summary)
            return summary
        price = last_price.get(symbol)
        if not price:
            summary.update(action="no_price_hold", orders_sent=0)
            print(summary)
            return summary

        margin_cap = None
        until = self.state.get("margin_cap_until")
        if until and now < datetime.fromisoformat(until):
            margin_cap = self.state.get("margin_cap_x")
        cap_x = gross_cap_x(day_ret, hours_left, margin_cap)
        desired = cap_x * equity
        summary.update(cap_x=cap_x, desired=round(desired))
        if gross >= desired * 0.98:
            summary.update(action="at_target", orders_sent=0)
            print(summary)
            return summary
        side = "buy" if want > 0 else "sell"
        remaining = desired - gross
        while remaining > equity * 0.01 and not self.stop_cycle \
                and self.orders_sent < MAX_ORDERS_CYCLE:
            notional = min(SLICE_FRAC * equity, remaining)
            qty = slice_qty(notional, price, base_usd)
            self.place(symbol, side, qty, "open")
            remaining -= notional
        summary.update(action="open", orders_sent=self.orders_sent)
        print(summary)
        return summary


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args(argv)
    commit8 = os.environ.get("COMMIT8", "")
    if args.live and len(commit8) != 8:
        print("COMMIT8 env (8 chars) required for --live", file=sys.stderr)
        return 2
    lock = open(STATE_PATH + ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another cycle running: skip")
        return 0
    bot = Bot(live=args.live, commit8=commit8 or "dryrun00")
    bot.run_once()
    return 0


if __name__ == "__main__":
    sys.exit(main())
