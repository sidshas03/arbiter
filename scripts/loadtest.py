#!/usr/bin/env python3
"""Dependency-free load generator for the Arbiter HTTP API.

Drives POST /api/ask concurrently and reports throughput and a latency
distribution (p50/p95/p99). Standard library only, so it runs anywhere the
service does -- no locust/k6 to install.

    python scripts/loadtest.py --url http://127.0.0.1:8000 -n 500 -c 16
    python scripts/loadtest.py --key "$TOKEN" -n 2000 -c 32   # against an authed instance

Exit code is non-zero if any request errors or if the measured p95 exceeds
--slo-ms, so it can gate a deploy in CI.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def _one(url: str, payload: bytes, headers: dict[str, str]) -> tuple[float, int, str | None]:
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
            return (time.perf_counter() - t0) * 1000.0, r.getcode(), None
    except urllib.error.HTTPError as e:
        return (time.perf_counter() - t0) * 1000.0, e.code, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001 -- a load tool reports every failure mode
        return (time.perf_counter() - t0) * 1000.0, 0, type(e).__name__


def _pct(sorted_ms: list[float], p: float) -> float:
    if not sorted_ms:
        return 0.0
    k = max(0, min(len(sorted_ms) - 1, round(p / 100.0 * (len(sorted_ms) - 1))))
    return sorted_ms[k]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Concurrent load test for /api/ask")
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("-n", "--requests", type=int, default=500)
    ap.add_argument("-c", "--concurrency", type=int, default=16)
    ap.add_argument("--key", default=None, help="API key (Bearer) if the server requires auth")
    ap.add_argument("--entity", default="grs_3_2_020")
    ap.add_argument("--attribute", default="retention_window")
    ap.add_argument("--slo-ms", type=float, default=0.0, help="fail if p95 exceeds this (0 = off)")
    args = ap.parse_args(argv)

    url = args.url.rstrip("/") + "/api/ask"
    payload = json.dumps({"entity": args.entity, "attribute": args.attribute}).encode()
    headers = {"Content-Type": "application/json"}
    if args.key:
        headers["Authorization"] = "Bearer " + args.key

    wall0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        results = list(pool.map(lambda _: _one(url, payload, headers), range(args.requests)))
    wall = time.perf_counter() - wall0

    lat = sorted(r[0] for r in results)
    ok = [r for r in results if r[1] == 200 and r[2] is None]
    errors = [r for r in results if r not in ok]
    throughput = len(results) / wall if wall else 0.0

    print(f"url          {url}")
    print(f"requests     {len(results)} @ concurrency {args.concurrency}")
    print(f"wall         {wall:.2f}s")
    print(f"throughput   {throughput:.1f} req/s")
    print(f"success      {len(ok)}  errors {len(errors)}")
    print(f"latency ms   min {lat[0]:.1f}  p50 {_pct(lat,50):.1f}  "
          f"p95 {_pct(lat,95):.1f}  p99 {_pct(lat,99):.1f}  max {lat[-1]:.1f}")
    if errors:
        codes: dict[str, int] = {}
        for _, code, err in errors:
            key = err or f"HTTP {code}"
            codes[key] = codes.get(key, 0) + 1
        print(f"error detail {codes}")

    p95 = _pct(lat, 95)
    if errors:
        return 1
    if args.slo_ms and p95 > args.slo_ms:
        print(f"SLO FAIL: p95 {p95:.1f}ms > {args.slo_ms:.1f}ms")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
