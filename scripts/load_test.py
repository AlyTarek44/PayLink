"""Load test: N requests per second for a fixed time (brief NFR: 100 payments/s for 1 minute).

    python scripts/load_test.py --scenario pay    --rate 100 --seconds 60   # real payments
    python scripts/load_test.py --scenario topup  --rate 100 --seconds 60   # works today
    python scripts/load_test.py --scenario health --rate 100 --seconds 10   # tool sanity check

Open-loop: requests start on a fixed schedule whether or not earlier ones finished, so a slow
server shows up as latency and errors instead of silently lowering the rate. Prints the achieved
rate and latency percentiles, and exits 1 when the target is missed (achieved < 95% of the rate,
or more than 1% errors). Uses only httpx, which is already a dependency.
"""

import argparse
import asyncio
import collections
import math
import statistics
import sys
import time
import uuid

import httpx


async def make_customers(client: httpx.AsyncClient, count: int, balance: str) -> list[int]:
    ids: list[int] = []
    run = uuid.uuid4().int % 10_000
    for n in range(count):
        phone = f"01{run:04d}{n:05d}"
        response = await client.post(
            "/api/v1/customers", json={"name": f"Load {n}", "phone": phone}
        )
        response.raise_for_status()
        customer_id = response.json()["id"]
        top_up = await client.post(
            f"/api/v1/wallets/{customer_id}/top-ups",
            json={"amount": balance, "method": "SIMULATED_CARD"},
        )
        top_up.raise_for_status()
        ids.append(customer_id)
    return ids


async def run(args: argparse.Namespace) -> int:
    limits = httpx.Limits(max_connections=args.connections)
    async with httpx.AsyncClient(base_url=args.url, timeout=args.timeout, limits=limits) as client:
        customers: list[int] = []
        if args.scenario in {"pay", "topup"}:
            count = args.customers
            if args.scenario == "pay":
                # Fraud rule: at most 10 payments per customer per hour, so spread the load.
                count = max(count, math.ceil(args.rate * args.seconds / 9))
            customers = await make_customers(client, count, "1000000.00")
        counter = 0
        run_id = uuid.uuid4().hex[:8]
        states: collections.Counter[str] = collections.Counter()

        async def one() -> tuple[bool, float]:
            nonlocal counter
            counter += 1
            started = time.perf_counter()
            try:
                if args.scenario == "health":
                    response = await client.get("/health")
                elif args.scenario == "topup":
                    cid = customers[counter % len(customers)]
                    response = await client.post(
                        f"/api/v1/wallets/{cid}/top-ups",
                        json={"amount": "1.00", "method": "SIMULATED_CARD"},
                    )
                else:
                    cid = customers[counter % len(customers)]
                    response = await client.post(
                        "/api/v1/payments",
                        json={
                            "idempotency_key": str(uuid.uuid4()),
                            "payment_reference": f"PAY-LT-{run_id}-{counter:07d}",
                            "customer_id": cid,
                            "service_code": args.service_code,
                            "input_values": {args.field: args.meter},
                            "amount": "100.00",
                        },
                    )
                    if response.status_code < 400:
                        states[response.json().get("state", "?")] += 1
                return response.status_code < 400, time.perf_counter() - started
            except httpx.HTTPError:
                return False, time.perf_counter() - started

        interval = 1.0 / args.rate
        total = int(args.rate * args.seconds)
        tasks = []
        start = time.perf_counter()
        for i in range(total):
            delay = start + i * interval - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            tasks.append(asyncio.create_task(one()))
        results = await asyncio.gather(*tasks)
        elapsed = time.perf_counter() - start

    ok = sum(1 for success, _ in results if success)
    latencies = sorted(latency for _, latency in results)
    achieved = len(results) / elapsed
    errors = len(results) - ok

    def pct(p: float) -> float:
        return latencies[min(len(latencies) - 1, int(len(latencies) * p))] * 1000

    print(f"scenario={args.scenario} target={args.rate}/s for {args.seconds}s")
    print(f"sent={len(results)} ok={ok} errors={errors} achieved={achieved:.1f}/s")
    if states:
        print("payment states:", dict(states))
    print(
        f"latency ms: mean={statistics.mean(latencies) * 1000:.1f} p50={pct(0.5):.1f} "
        f"p95={pct(0.95):.1f} p99={pct(0.99):.1f} max={latencies[-1] * 1000:.1f}"
    )
    passed = achieved >= 0.95 * args.rate and errors <= 0.01 * len(results)
    print("RESULT:", "PASS" if passed else "FAIL")
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--scenario", choices=["pay", "topup", "health"], default="pay")
    parser.add_argument("--rate", type=int, default=100, help="requests per second")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--customers", type=int, default=50)
    parser.add_argument("--connections", type=int, default=200)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--service-code", default="ELECTROCO")
    parser.add_argument("--field", default="meter_number")
    parser.add_argument("--meter", default="000000001", help="value for the input field")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
