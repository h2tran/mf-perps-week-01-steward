"""Sandbox entrypoint for Meridian Perp Steward.

The grader runs this file offline. Its only job is to hand the signed
bind-by-receipt file to the scorer, byte for byte, at /output/PREDICTED.json.
All live trading happens outside the sandbox in bot.py.
"""

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path


def candidate_roots():
    """Places PREDICTED.json may sit, most specific first."""
    roots = []
    env_dir = os.environ.get("MAKEFUN_BOT_DIR", "").strip()
    if env_dir:
        roots.append(Path(env_dir))
    roots.append(Path(__file__).resolve().parent)
    roots.append(Path("/bot"))
    roots.append(Path.cwd())
    seen = []
    for root in roots:
        if root not in seen:
            seen.append(root)
    return seen


def find_bind_file():
    for root in candidate_roots():
        candidate = root / "PREDICTED.json"
        if candidate.is_file():
            return candidate
    return None


def main():
    source = find_bind_file()
    if source is None:
        print("PREDICTED.json not found beside main.py or under /bot", file=sys.stderr)
        return 1
    # Refuse to hand over a bind file that is not the shape the scorer reads:
    # a handle plus the resting order and its signed receipt.
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"PREDICTED.json is not readable JSON: {exc}", file=sys.stderr)
        return 1
    if not isinstance(payload, dict) or not payload.get("handle"):
        print("PREDICTED.json has no agent handle", file=sys.stderr)
        return 1
    if not isinstance(payload.get("order"), dict):
        print("PREDICTED.json has no bind order", file=sys.stderr)
        return 1
    receipt = payload.get("receipt")
    if not isinstance(receipt, dict) or not receipt.get("signature"):
        print("PREDICTED.json receipt is unsigned", file=sys.stderr)
        return 1

    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        destination = output_dir / "PREDICTED.json"
        shutil.copyfile(source, destination)
        # The grader reads /output as a different user than the one that
        # wrote it, so never let a tight umask make the bind file unreadable.
        os.chmod(destination, 0o644)
        # The scorer runs this twice and demands byte-identical output;
        # verify the copy really is identical before claiming success.
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        copy_hash = hashlib.sha256(destination.read_bytes()).hexdigest()
        if source_hash != copy_hash:
            print("copied PREDICTED.json differs from the source", file=sys.stderr)
            return 1
    except OSError as exc:
        print(f"could not write /output/PREDICTED.json: {exc}", file=sys.stderr)
        return 1
    print(f"bound agent {payload['handle']} -> {destination} sha256={copy_hash[:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
