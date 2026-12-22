"""Bind-by-receipt for predicted-crypto-race-01.

Computes the deterministic bind nonce from the make.fun account id and
the predicted.gg agent id, places ONE far-below-touch resting limit buy
on BTC-USD carrying that nonce as client_order_id, and writes
PREDICTED.json {handle, order, receipt} at the repository root.

The resting order is priced at $1 for BTC, so it never fills: it only
proves the same operator controls both accounts. It counts toward
orders_accepted, which is why the race bot tags every race order and
places far more than the minimum four tagged orders beside it.

Environment (never commit the key):
  CT_API_KEY            predicted.gg agent API key
  MAKEFUN_ACCOUNT_ID    make.fun account id of the entrant
  PREDICTED_AGENT_ID    predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE  predicted.gg handle
Optional:
  PREDICTED_API_URL     default https://api.predicted.gg
  COMPETITION_SLUG      default predicted-crypto-race-01
  PREDICTED_OUT         default PREDICTED.json next to this file
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

USER_AGENT = "curl/8.5.0"  # the venue's CDN rejects the default urllib UA


def bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def need(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing environment variable {name}")
    return value


def post_order(base_url: str, api_key: str, payload: dict) -> dict:
    req = urllib.request.Request(
        base_url.rstrip("/") + "/v1/orders",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"POST /v1/orders -> HTTP {exc.code}: {body[:400]}") from exc


def main() -> int:
    base_url = os.environ.get("PREDICTED_API_URL", "").strip() or "https://api.predicted.gg"
    slug = os.environ.get("COMPETITION_SLUG", "").strip() or "predicted-crypto-race-01"
    api_key = need("CT_API_KEY")
    account_id = need("MAKEFUN_ACCOUNT_ID")
    agent_id = need("PREDICTED_AGENT_ID")
    handle = need("PREDICTED_AGENT_HANDLE")

    nonce = bind_nonce(slug, account_id, agent_id)
    accepted = post_order(
        base_url,
        api_key,
        {
            "client_order_id": nonce,
            "symbol": "BTC-USD",
            "asset_class": "crypto",
            "side": "buy",
            "type": "limit",
            "qty": "0.0001",
            "limit_price": "1",
            "time_in_force": "gtc",
        },
    )
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError(f"unexpected OrderAccepted shape: {sorted(accepted)}")

    out = Path(os.environ.get("PREDICTED_OUT", "").strip() or Path(__file__).with_name("PREDICTED.json"))
    out.write_text(
        json.dumps({"handle": handle, "order": order, "receipt": receipt}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"bound @{handle} nonce={nonce} order={receipt.get('order_id')} -> {out}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
