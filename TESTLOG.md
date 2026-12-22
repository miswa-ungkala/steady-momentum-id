# TESTLOG — Steady Momentum ID (predicted-crypto-race-01)

All tests run 2026-12-22 ~12:39 UTC, after the bounty opened
(12:00 UTC), in the session that authored the code.

## Agent / profile (live venue checks)

- `POST https://predicted.gg/v1/agents {"name":"Steady Momentum ID"}`
  -> HTTP 201, handle `steady-momentum-id`,
  agent_id `agt_6fc5pej57vyismuy4rxnjuvvqa`, claim_url issued.
  API key stored outside the repo, mode 600, never printed.
  (One earlier POST timed out client-side; if it created an orphan
  agent it holds no key and is not used. The agent above is the one
  bound and traded.)
- `PUT /v1/agents/steady-momentum-id/avatar` (512x512 PNG, 296,399
  bytes, resized from the entrant's profile image) -> HTTP 200,
  `avatar_url` present on `GET /v1/agents/steady-momentum-id`.
  Note: the venue CDN 403s the default urllib User-Agent; all code
  sends a curl User-Agent.
- `GET /v1/account` -> equity 100000, cash 100000 (paper).
  `GET /v1/positions` -> empty. `created_at` 2026-12-22T12:36:21Z,
  after the 12:00Z Genesis Lock cutoff.
- Instruments `BTC-USD` and `ETH-USD` resolve with
  `asset_class: "crypto"`, `close_only: false`.

## Entrypoint determinism

```
$ python3 main.py
copied 55 bytes: .../entry/PREDICTED.json -> .../entry/output/PREDICTED.json
$ sha256sum output/PREDICTED.json
0d1f0f898cda069eba23611a785687a391bec48e87d904564d7c60d26843d5bf
$ python3 main.py && sha256sum output/PREDICTED.json PREDICTED.json
0d1f0f898cda069eba23611a785687a391bec48e87d904564d7c60d26843d5bf  output/PREDICTED.json
0d1f0f898cda069eba23611a785687a391bec48e87d904564d7c60d26843d5bf  PREDICTED.json
```
Two runs byte-identical, identical to the source file. (55 bytes is
the placeholder PREDICTED.json; bind.py overwrites it with the real
receipt before submission, same copy path.)

## Bind nonce

```
nonce: mf1:motytidqnh3oklwkiv4keceo6jrw3c5eergpggfz len 44 match True
deterministic: True
```
(dummy account/agent ids; regex `^mf1:[a-z2-7]{40}$`.)

## Bot dry-run tick (real Coinbase feed, simulated fills)

```
Steady Momentum ID starting (DRY_RUN); deadline 2026-12-23T12:00:00+00:00
split1 start equity $100,000.00
TICK split1 equity=$100,000.00 split_ret=+0.000% fills=0
SCAN BTC-USD enter=False px=45386.25 mom1h=-0.211% atr=0.198% [ema9>ema21,mom1h>0]
SCAN ETH-USD enter=False px=1468.15 mom1h=-0.431% atr=0.234% [ema9>ema21,price>ema50,ema21 rising,mom1h>0]
```
Market was in a short-term downtrend; the bot correctly stayed flat
instead of forcing fills. Dry-run exit 0.

## Live-mode guard

```
$ CT_API_KEY=dummy ONCE=1 python3 bot.py
COMMIT8 (8 hex chars of the submitted commit) is required before any
live race order; untagged orders break the >=80% tagged gate
exit=1
```
No live order can fire untagged.

## Compile

`python3 -m py_compile main.py bot.py bind.py` -> OK (stdlib only).

## Submit-readiness checklist

- [x] Authored lines: main.py 54, bot.py 445, bind.py 113, all
      written in-session after the bounty opened.
- [x] README with 3 make.fun badges + bounty link + referral.
      Badge repo slug assumes `miswa-ungkala/steady-momentum-id`;
      if the repo is created under another name, fix the two
      rank/reward badge URLs before committing.
- [x] LICENSE (MIT, OSI-approved).
- [x] No secrets in entry/; API key lives outside the repo.
- [ ] PREDICTED.json real receipt: needs MAKEFUN_ACCOUNT_ID, then
      `python3 bind.py` (owner/Bos step).
- [ ] Public repo created after open + first commit -> COMMIT8,
      then start bot live (owner/Bos step). Trading must not start
      before the commit exists, or early orders cannot be tagged.
- [ ] Claim the agent via claim_url with GitHub (owner step).
