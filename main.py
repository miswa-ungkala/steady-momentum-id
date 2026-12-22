"""Sandbox entrypoint for predicted-crypto-race-01.

Copies PREDICTED.json (the bind-by-receipt file at the repository root)
to /output/PREDICTED.json, byte for byte. Deterministic: no clock, no
randomness, no network. The live trading bot is bot.py and runs outside
the sandbox on the entrant's own machine.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def find_source() -> Path:
    here = Path(__file__).resolve().parent
    candidates = [here / "PREDICTED.json", Path("/bot/PREDICTED.json")]
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError("PREDICTED.json not found next to main.py or in /bot")


def find_dest() -> Path:
    override = os.environ.get("OUTPUT_DIR", "").strip()
    if override:
        return Path(override) / "PREDICTED.json"
    if Path("/output").is_dir():
        return Path("/output/PREDICTED.json")
    return Path(__file__).resolve().parent / "output" / "PREDICTED.json"


def main() -> int:
    src = find_source()
    dest = find_dest()
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = src.read_bytes()
    # Write via a temp file in the same directory, then rename, so a
    # crashed run never leaves a truncated PREDICTED.json behind.
    tmp = dest.with_suffix(".json.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    print(f"copied {len(data)} bytes: {src} -> {dest}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001 - entrypoint must report plainly
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
