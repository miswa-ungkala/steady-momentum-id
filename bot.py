"""Steady Momentum ID — live paper-trading bot for predicted-crypto-race-01.

Scoring drives every choice here. Entries are ranked by annualized
MPPM(gamma=10) over two 12-hour UTC splits; gamma=10 punishes variance
and drawdown far harder than it rewards raw gain, a paid place needs
MPPM > 0 (beat cash), and a liquidation scores -100. So this bot is
built to make a small, steady, positive return in BOTH splits rather
than to swing:

- Long-only spot BTC-USD / ETH-USD, at most ONE position at a time
  (BTC and ETH are too correlated to count as diversification).
- Small sizing: 12% of equity in split 1, 10% in split 2. A full
  stop-out costs roughly 0.1% of equity, never a split.
- Trend-confirmed momentum only: EMA9 > EMA21, price above EMA50,
  EMA21 rising, positive 1-hour momentum, price not overextended
  above EMA21, and 5-minute ATR below a chaos ceiling. Sideways or
  whipsaw tape = flat. Cash scores exactly par; a bad trade scores
  below it.
- Hard exits: -0.9% price stop, +1.4% take-profit, 0.6% trailing
  stop once +0.6% is banked, 3-hour time stop, EMA trend flip.
- Kill switches: split drawdown > 1% of split-start equity halts the
  split flat; equity under $98,500 halts everything.
- Split hygiene: flatten before each split boundary (23:52Z and
  11:45Z) so each split's equity is realized, not a mark-to-market
  coin flip; no new entries in the last hour of a split.
- Fill floor: the gates need >= 10 window fills. If fills are short
  with under 5 hours left, entries relax to trend-aligned only at
  half size with tighter exits — still never counter-trend churn.
- Every race order is tagged client_order_id = mf1.<commit8>.<n>
  with a monotonic counter persisted in the state file; the id is
  the venue's idempotency key, so a restart never double-fires.
  The bot refuses to place live orders without COMMIT8 set, because
  untagged orders would break the >= 80% tagged gate.

Prices come from Coinbase Exchange public candles/ticker (the venue
serves no quotes). Orders go to https://api.predicted.gg.

Environment (never commit the key):
  CT_API_KEY     predicted.gg agent API key (live mode)
  COMMIT8        first 8 hex chars of the submitted commit SHA
  DRY_RUN=1      simulate fills at the Coinbase price, place nothing
  STATE_FILE     default bot-state.json next to this file
  LOG_FILE       default bot.log next to this file
  POLL_SECONDS   default 60
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL", "").strip() or "https://api.predicted.gg"
COINBASE = "https://api.exchange.coinbase.com"
USER_AGENT = "curl/8.5.0"  # venue CDN rejects the default urllib UA
SYMBOLS = ("BTC-USD", "ETH-USD")

RACE_START = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
SPLIT2_START = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)
DEADLINE = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)

SIZE_SPLIT1 = 0.12
SIZE_SPLIT2 = 0.10
SIZE_FLOOR_MODE = 0.06
STOP_PCT = 0.009
TAKE_PCT = 0.014
TRAIL_ARM_PCT = 0.006
TRAIL_PCT = 0.006
MAX_HOLD = timedelta(hours=3)
COOLDOWN = timedelta(minutes=20)
MAX_ENTRIES_PER_SPLIT = 8
SPLIT_KILL_DD = 0.01
GLOBAL_HALT_EQUITY = 98_500.0
START_EQUITY = 100_000.0


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def http_json(url: str, api_key: str | None = None, payload: dict | None = None,
              timeout: int = 25) -> tuple[int, dict, dict]:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    timeout = max(5, timeout)  # venue can be slow; never give up instantly
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if payload is not None else "GET")
    # Retry transient connection drops on reads only; order POSTs are
    # never retried blindly (a dropped response may still have filled).
    attempts = 3 if payload is None else 1
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = {"error": raw[:300]}
            return exc.code, body, dict(exc.headers)
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            if attempt + 1 >= attempts:
                if payload is None:
                    raise type(exc)(
                        f"GET {url} failed after {attempts} attempts: {exc}"
                    ) from exc
                raise
            time.sleep(2 * (attempt + 1))


class Venue:
    """predicted.gg account/orders, or a dry-run simulator."""

    def __init__(self, api_key: str | None, dry_run: bool, state: dict) -> None:
        self.api_key = api_key
        self.dry_run = dry_run
        self.state = state

    def equity(self) -> float:
        if self.dry_run:
            return float(self.state.get("dry_equity", START_EQUITY))
        status, body, _ = http_json(f"{API_BASE}/v1/account", self.api_key)
        if status != 200:
            raise RuntimeError(f"GET /v1/account -> {status}: {str(body)[:200]}")
        return float(body["equity"])

    def positions(self) -> list[dict]:
        if self.dry_run:
            pos = self.state.get("dry_position")
            return [pos] if pos else []
        status, body, _ = http_json(f"{API_BASE}/v1/positions", self.api_key)
        if status != 200:
            raise RuntimeError(f"GET /v1/positions -> {status}: {str(body)[:200]}")
        return [p for p in body.get("items", []) if float(p.get("qty", 0)) != 0]

    def fills_count(self) -> int:
        if self.dry_run:
            return int(self.state.get("dry_fills", 0))
        status, body, _ = http_json(f"{API_BASE}/v1/fills?limit=200", self.api_key)
        if status != 200:
            return int(self.state.get("fills_seen", 0))
        return len(body.get("items", []))

    def market_order(self, symbol: str, side: str, qty: float,
                     client_order_id: str, ref_price: float) -> dict:
        if self.dry_run:
            slip = 0.0002 if side == "buy" else -0.0002
            fill_price = ref_price * (1 + slip)
            self.state["dry_fills"] = int(self.state.get("dry_fills", 0)) + 1
            if side == "buy":
                self.state["dry_position"] = {
                    "symbol": symbol, "qty": str(qty), "avg_cost": str(fill_price)}
            else:
                pos = self.state.pop("dry_position", None)
                if pos:
                    pnl = (fill_price - float(pos["avg_cost"])) * float(pos["qty"])
                    self.state["dry_equity"] = float(
                        self.state.get("dry_equity", START_EQUITY)) + pnl
            return {"status": "filled", "avg_fill_price": str(fill_price),
                    "filled_qty": str(qty)}
        payload = {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "qty": f"{qty:.6f}",
            # Venue rejects "ioc" (400 invalid_request, seen live
            # 2026-12-23); market orders fill immediately under "day".
            "time_in_force": "day",
        }
        for attempt in range(4):
            status, body, headers = http_json(f"{API_BASE}/v1/orders", self.api_key, payload)
            if status == 429:
                wait = float(headers.get("Retry-After", "5") or 5)
                time.sleep(min(wait, 60))
                continue
            if status in (200, 201):
                return body.get("order", body)
            raise RuntimeError(f"POST /v1/orders -> {status}: {str(body)[:300]}")
        raise RuntimeError("POST /v1/orders: rate limited after retries")


def coinbase_candles(symbol: str, granularity: int = 300, limit: int = 120) -> list[dict]:
    """Oldest-first OHLCV dicts from Coinbase Exchange public candles."""
    end = now_utc()
    start = end - timedelta(seconds=granularity * limit)
    url = (f"{COINBASE}/products/{symbol}/candles?granularity={granularity}"
           f"&start={start.strftime('%Y-%m-%dT%H:%M:%SZ')}"
           f"&end={end.strftime('%Y-%m-%dT%H:%M:%SZ')}")
    status, body, _ = http_json(url)
    if status != 200 or not isinstance(body, list):
        raise RuntimeError(f"candles {symbol} -> {status}")
    rows = [{"t": r[0], "low": r[1], "high": r[2], "open": r[3],
             "close": r[4], "volume": r[5]} for r in body]
    rows.sort(key=lambda r: r["t"])
    return rows


def coinbase_price(symbol: str) -> float:
    status, body, _ = http_json(f"{COINBASE}/products/{symbol}/ticker")
    if status != 200:
        raise RuntimeError(f"ticker {symbol} -> {status}")
    return float(body["price"])


def ema(values: list[float], period: int) -> list[float]:
    k = 2.0 / (period + 1)
    out, cur = [], values[0]
    for v in values:
        cur = v * k + cur * (1 - k)
        out.append(cur)
    return out


def atr_pct(candles: list[dict], period: int = 14) -> float:
    ranges = []
    for i in range(1, len(candles)):
        c, prev = candles[i], candles[i - 1]
        ranges.append(max(c["high"] - c["low"],
                          abs(c["high"] - prev["close"]),
                          abs(c["low"] - prev["close"])))
    if not ranges:
        return 0.0
    window = ranges[-period:]
    return (sum(window) / len(window)) / candles[-1]["close"]


def signal(symbol: str, relaxed: bool) -> tuple[bool, float, str]:
    """(enter?, last_price, reason) from 5-minute trend/momentum."""
    candles = coinbase_candles(symbol)
    if len(candles) < 60:
        return False, 0.0, "not enough candles"
    closes = [c["close"] for c in candles]
    price = closes[-1]
    e9, e21, e50 = ema(closes, 9), ema(closes, 21), ema(closes, 50)
    mom_1h = price / closes[-13] - 1 if len(closes) >= 13 else 0.0
    vol = atr_pct(candles)
    checks = {
        "ema9>ema21": e9[-1] > e21[-1],
        "price>ema50": price > e50[-1],
        "ema21 rising": e21[-1] > e21[-4],
        "mom1h>0": mom_1h > 0,
        "not extended": price < e21[-1] * 1.010,
        "atr ok": vol < 0.006,
    }
    if relaxed:
        ok = checks["ema9>ema21"] and checks["price>ema50"] and checks["atr ok"]
    else:
        ok = all(checks.values())
    reason = ",".join(k for k, v in checks.items() if not v) or "all green"
    return ok, price, f"px={price:.2f} mom1h={mom_1h:+.3%} atr={vol:.3%} [{reason}]"


def trend_broken(symbol: str) -> bool:
    candles = coinbase_candles(symbol)
    closes = [c["close"] for c in candles]
    return ema(closes, 9)[-1] < ema(closes, 21)[-1]


class Bot:
    def __init__(self) -> None:
        here = Path(__file__).resolve().parent
        self.dry_run = os.environ.get("DRY_RUN", "") == "1"
        self.commit8 = os.environ.get("COMMIT8", "").strip().lower()
        self.api_key = os.environ.get("CT_API_KEY", "").strip() or None
        self.state_path = Path(os.environ.get("STATE_FILE", "") or here / "bot-state.json")
        self.log_path = Path(os.environ.get("LOG_FILE", "") or here / "bot.log")
        self.poll = int(os.environ.get("POLL_SECONDS", "60"))
        if not self.dry_run:
            if not self.api_key:
                raise SystemExit("CT_API_KEY is required in live mode")
            if len(self.commit8) != 8 or any(c not in "0123456789abcdef" for c in self.commit8):
                raise SystemExit(
                    "COMMIT8 (8 hex chars of the submitted commit) is required "
                    "before any live race order; untagged orders break the "
                    ">=80% tagged gate")
        self.state = self._load_state()
        self.venue = Venue(self.api_key, self.dry_run, self.state)

    def _load_state(self) -> dict:
        if self.state_path.is_file():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {"counter": 0, "entries": {}, "halted_splits": [],
                "split_start_equity": {}, "open": None, "cooldown_until": None,
                "dry_equity": START_EQUITY, "dry_fills": 0, "dry_position": None}

    def save(self) -> None:
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def log(self, msg: str) -> None:
        line = f"{now_utc().isoformat()} {msg}"
        print(line, flush=True)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def next_tag(self) -> str:
        self.state["counter"] = int(self.state.get("counter", 0)) + 1
        self.save()
        tag = self.commit8 or "dryrun00"
        return f"mf1.{tag}.{self.state['counter']}"

    @staticmethod
    def split_key(moment: datetime) -> str:
        return "split1" if moment < SPLIT2_START else "split2"

    def flatten(self, reason: str) -> None:
        for pos in self.venue.positions():
            symbol, qty = pos["symbol"], abs(float(pos["qty"]))
            side = "sell" if float(pos["qty"]) > 0 else "buy"
            price = coinbase_price(symbol)
            order = self.venue.market_order(symbol, side, qty, self.next_tag(), price)
            self.log(f"FLATTEN {reason} {side} {qty} {symbol} -> {order.get('status')} "
                     f"avg={order.get('avg_fill_price')}")
        self.state["open"] = None
        self.save()

    def manage_open(self, moment: datetime) -> None:
        opened = self.state.get("open")
        positions = self.venue.positions()
        if not positions:
            if opened:
                self.log("position gone at venue; clearing local open state")
                self.state["open"] = None
                self.save()
            return
        pos = positions[0]
        symbol = pos["symbol"]
        entry = float(pos.get("avg_cost") or (opened or {}).get("entry_price", 0))
        price = coinbase_price(symbol)
        pnl_pct = price / entry - 1 if entry else 0.0
        if opened:
            opened["peak_pct"] = max(float(opened.get("peak_pct", 0.0)), pnl_pct)
            self.save()
        peak = float((opened or {}).get("peak_pct", pnl_pct))
        held = moment - datetime.fromisoformat(opened["opened_at"]) if opened else timedelta(0)
        exit_reason = None
        if pnl_pct <= -STOP_PCT:
            exit_reason = f"stop {pnl_pct:+.3%}"
        elif pnl_pct >= TAKE_PCT:
            exit_reason = f"take-profit {pnl_pct:+.3%}"
        elif peak >= TRAIL_ARM_PCT and pnl_pct <= peak - TRAIL_PCT:
            exit_reason = f"trailing peak={peak:+.3%} now={pnl_pct:+.3%}"
        elif held > MAX_HOLD:
            exit_reason = f"time stop held={held}"
        elif trend_broken(symbol) and pnl_pct < 0.002:
            exit_reason = f"trend flip {pnl_pct:+.3%}"
        if exit_reason:
            self.flatten(exit_reason)
            self.state["cooldown_until"] = (moment + COOLDOWN).isoformat()
            self.save()
        else:
            self.log(f"HOLD {symbol} entry={entry:.2f} px={price:.2f} "
                     f"pnl={pnl_pct:+.3%} peak={peak:+.3%}")

    def maybe_enter(self, moment: datetime, equity: float) -> None:
        split = self.split_key(moment)
        if split in self.state.get("halted_splits", []):
            return
        if int(self.state.get("entries", {}).get(split, 0)) >= MAX_ENTRIES_PER_SPLIT:
            return
        cooldown = self.state.get("cooldown_until")
        if cooldown and moment < datetime.fromisoformat(cooldown):
            return
        # No new entries in the last hour of a split; flattening wins.
        split_end = SPLIT2_START if split == "split1" else DEADLINE
        if moment > split_end - timedelta(hours=1):
            return
        fills = self.venue.fills_count()
        self.state["fills_seen"] = fills
        floor_mode = fills < 10 and (DEADLINE - moment) < timedelta(hours=5)
        for symbol in SYMBOLS:
            ok, price, why = signal(symbol, relaxed=floor_mode)
            self.log(f"SCAN {symbol} enter={ok} floor_mode={floor_mode} {why}")
            if not ok:
                continue
            size_frac = SIZE_FLOOR_MODE if floor_mode else (
                SIZE_SPLIT1 if split == "split1" else SIZE_SPLIT2)
            qty = round(equity * size_frac / price, 6)
            if qty <= 0:
                continue
            order = self.venue.market_order(symbol, "buy", qty, self.next_tag(), price)
            fill_price = float(order.get("avg_fill_price") or price)
            self.state["open"] = {"symbol": symbol, "qty": qty,
                                  "entry_price": fill_price,
                                  "opened_at": moment.isoformat(), "peak_pct": 0.0}
            self.state.setdefault("entries", {})[split] = (
                int(self.state["entries"].get(split, 0)) + 1)
            self.save()
            self.log(f"ENTER {symbol} qty={qty} notional~${qty * fill_price:,.0f} "
                     f"({size_frac:.0%} equity) fill={fill_price:.2f} "
                     f"status={order.get('status')}")
            return

    def tick(self) -> None:
        moment = now_utc()
        if moment >= DEADLINE - timedelta(minutes=10):
            self.flatten("deadline")
            self.log("deadline reached; flat and stopping")
            raise SystemExit(0)
        if SPLIT2_START - timedelta(minutes=8) <= moment < SPLIT2_START:
            self.flatten("split1 boundary")
            return
        equity = self.venue.equity()
        split = self.split_key(moment)
        starts = self.state.setdefault("split_start_equity", {})
        if split not in starts:
            starts[split] = equity
            self.save()
            self.log(f"{split} start equity ${equity:,.2f}")
        split_dd = equity / float(starts[split]) - 1
        self.log(f"TICK {split} equity=${equity:,.2f} split_ret={split_dd:+.3%} "
                 f"fills={self.venue.fills_count()}")
        if equity < GLOBAL_HALT_EQUITY:
            self.flatten("global halt")
            self.log(f"equity ${equity:,.2f} under halt floor; stopping")
            raise SystemExit(0)
        if split_dd <= -SPLIT_KILL_DD and split not in self.state.get("halted_splits", []):
            self.flatten("split kill-switch")
            self.state.setdefault("halted_splits", []).append(split)
            self.save()
            self.log(f"{split} kill-switch at {split_dd:+.3%}; flat for the split")
            return
        if self.venue.positions():
            self.manage_open(moment)
        else:
            self.maybe_enter(moment, equity)
        self.save()

    def run(self) -> int:
        mode = "DRY_RUN" if self.dry_run else f"LIVE commit8={self.commit8}"
        self.log(f"Steady Momentum ID starting ({mode}); deadline {DEADLINE.isoformat()}")
        once = os.environ.get("ONCE", "") == "1"
        while True:
            try:
                self.tick()
            except SystemExit:
                raise
            except Exception as exc:  # noqa: BLE001 - keep the race bot alive
                self.log(f"ERROR {type(exc).__name__}: {exc}")
            if once:
                return 0
            time.sleep(self.poll)


if __name__ == "__main__":
    raise SystemExit(Bot().run())
