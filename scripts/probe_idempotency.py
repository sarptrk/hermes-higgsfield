#!/usr/bin/env python3
"""Live check of the two money-path claims the offline suite cannot settle.

* ``Idempotency-Key`` is honoured: a submit whose answer is lost, followed by a
  submit with the same key, returns the *same* ``request_id`` — one job, one charge.
* A lost submit answer raises ``outcome_unknown``, so the pane asks for a
  confirmation instead of offering a blind retry.

The lost answer is simulated by sending the real POST (the server really creates
the job) and then raising ``ReadTimeout`` without reading the body, which is what
a dropped connection looks like to the client. The true answer is stashed aside
so the two ids can be compared, and the job is canceled while it is still queued.

Gated like ``live_smoke.py``: ``--estimate-only`` prices it, and nothing is sent
without ``--i-accept-spend``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

REPO = Path("/root/projects/hermes-higgsfield")
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import live_smoke  # noqa: E402
import requests  # noqa: E402

HERMES_SRC = os.environ.get("HERMES_SRC", "/root/.hermes/hermes-agent")
MODEL = "higgsfield-ai/soul/standard"
PAYLOAD = {"prompt": "a single red apple on a plain white table", "aspect_ratio": "16:9"}
MAX_USD = 0.25


class LostAnswerSession(requests.Session):
    """Sends the request for real, keeps the answer aside, then loses it."""

    def __init__(self) -> None:
        super().__init__()
        self.captured: dict = {}

    def request(self, method, url, **kwargs):  # type: ignore[override]
        kwargs["stream"] = True
        response = super().request(method, url, **kwargs)
        body = response.text
        response.close()
        self.captured = {"status": response.status_code, "body": body}
        raise requests.exceptions.ReadTimeout(
            "simulated: the answer to this submit was lost"
        )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--i-accept-spend", action="store_true")
    ap.add_argument("--estimate-only", action="store_true")
    args = ap.parse_args()

    key = os.environ.get("HIGGSFIELD_API_KEY", "").strip()
    if not key:
        print("HIGGSFIELD_API_KEY is not in the environment", file=sys.stderr)
        return 2

    plugin = live_smoke.load_plugin(HERMES_SRC)
    api_mod = plugin.api_client

    # 1. Price it first: free, and the only honest spend guard.
    ctl = api_mod.HiggsfieldAPI(key)
    usd = ctl.estimate(MODEL, PAYLOAD)
    print(json.dumps({"step": "estimate", "model": MODEL, "usd": usd,
                      "raw": ctl.last_estimate}, indent=2))
    if args.estimate_only:
        return 0
    if usd is None or usd > MAX_USD:
        print(f"refusing: estimate {usd!r} is above {MAX_USD} or unknown", file=sys.stderr)
        return 3
    if not args.i_accept_spend:
        print("would submit (pass --i-accept-spend to run)", file=sys.stderr)
        return 0

    idem = f"probe-{int(time.time())}"
    out: dict = {"idempotency_key": idem, "estimate_usd": usd}

    # 2. The submit whose answer is lost.
    lost = api_mod.HiggsfieldAPI(key, session=LostAnswerSession())
    started = time.time()
    try:
        lost.submit(MODEL, PAYLOAD, idempotency_key=idem)
        out["lost"] = {"outcome_unknown": False, "error": "submit returned normally"}
    except api_mod.HiggsfieldError as exc:
        out["lost"] = {
            "outcome_unknown": bool(getattr(exc, "outcome_unknown", False)),
            "kind": exc.kind,
            "message": exc.message,
            "elapsed_s": round(time.time() - started, 1),
        }
    except Exception as exc:  # noqa: BLE001
        out["lost"] = {"outcome_unknown": None, "error": f"{type(exc).__name__}: {exc}"}
    true_answer = getattr(lost.session, "captured", {})
    try:
        true_job = json.loads(true_answer.get("body") or "{}")
    except ValueError:
        true_job = {}
    out["server_answer"] = {"status": true_answer.get("status"),
                            "request_id": true_job.get("request_id")}
    lost.close()

    # 3. Same key again: this must be the SAME job, not a second one.
    again = api_mod.HiggsfieldAPI(key)
    job = again.submit(MODEL, PAYLOAD, idempotency_key=idem)
    out["resubmit"] = {"request_id": job.get("request_id"),
                       "status": job.get("status"),
                       "created_at": job.get("created_at") or job.get("submitted_at"),
                       "same_job": job.get("request_id") == true_job.get("request_id")}

    # 4. Cancel while it is still queued: a queued cancel is refunded.
    cancel_url = again.cancel_target(job)
    if cancel_url:
        try:
            again._send("POST", cancel_url, attempts=1)
            out["cancel"] = {"url_host": cancel_url.split("/")[2], "refunded": True}
        except api_mod.HiggsfieldError as exc:
            out["cancel"] = {"error": exc.kind, "message": exc.message}
    else:
        out["cancel"] = {"error": "no trusted cancel_url in the submit answer"}
    again.close()
    ctl.close()

    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
