"""Replay the practice night against a running server and compare every graded field.

    python tests/replay.py https://your-app.onrender.com
"""
import json
import pathlib
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

GRADED = ("error", "decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts")


def replay(client, night_file=pathlib.Path(__file__).with_name("night_0.json")):
    deliveries = json.loads(night_file.read_text(encoding="utf-8"))["deliveries"]
    session_id = "T-" + uuid.uuid4().hex[:8]  # fresh night on every run

    def send(d):
        started = time.time()
        r = client.post("/decide", json={**d["event"], "session_id": session_id})
        return d, r.status_code, r.json(), time.time() - started

    groups, i = [], 0
    while i < len(deliveries):
        d = deliveries[i]
        group = [d]
        i += 1
        while d["wave"] != "seq" and i < len(deliveries) and deliveries[i].get("block") == d.get("block") \
                and deliveries[i]["wave"] == d["wave"]:
            group.append(deliveries[i])
            i += 1
        groups.append(group)

    failures = 0
    with ThreadPoolExecutor(8) as pool:
        for group in groups:
            futures = []
            for d in group:
                futures.append(pool.submit(send, d))
                time.sleep(0.05)
            for future in futures:
                d, status, body, took = future.result()
                wrong = [k for k in GRADED if d["body"].get(k) != body.get(k)]
                if status != d["status"]:
                    wrong.append("status")
                failures += bool(wrong)
                print(f"seq {d['event']['seq']:>2} {d['event']['type']:<14} {took:5.2f}s ",
                      "PASS" if not wrong else f"FAIL {wrong}: got {status} {body}")
    return failures


if __name__ == "__main__":
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    with httpx.Client(base_url=base, timeout=30) as client:
        failed = replay(client)
    print("ALL PASS" if not failed else f"{failed} deliveries failed")
    sys.exit(bool(failed))
