"""How much the hub writes, on a synthetic run: the numbers behind the sizing table in docs/operations.md.

Usage, from the repository: python3 tests/bench_writes.py NODES [POLLS]

Simulates NODES Glances nodes that each report 10 services, plus 10 health checks, for POLLS polls of 15 s
(240 polls = 1 hour; the table used 6000 = 25 hours), on a simulated clock in a temporary state folder. Each
poll is stored as one transaction, as the hub does when the nodes answer together. Prints the bytes SQLite
wrote to its log (WAL) per poll and per day, and the database size and rows at the end. Nothing outside the
temporary folder, removed at the end, is touched. Not a test: `unittest discover` does not run it.
"""
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "scripts"), str(HERE)]

from support import TAILNET, node, registry  # noqa: E402
from tracker_backend import TrackerApp, build_node_config  # noqa: E402

POLL_SECONDS = 15
SERVICES = "\n".join(f"svc{i}|active|running" for i in range(10))


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat(timespec="seconds")


def main(count, polls):
    clock = [1793242800.0 + 10]

    def fetch(url):
        now = clock[0]
        return {"cpu": {"total": 20 + now % 7, "cpucore": 8, "time_since_update": 5},
                "mem": {"used": 4e9, "total": 16e9, "percent": 25 + now % 3}, "load": {"min1": 1.2}, "uptime": "9 days, 1:46:09",
                "fs": [{"mnt_point": "/", "used": 30, "size": 100, "percent": 30}],
                "network": [{"interface_name": "eth0", "bytes_recv_rate_per_sec": now % 1000, "bytes_sent_rate_per_sec": 20,
                             "time_since_update": 5}],
                "sensors": [{"label": "CPU", "unit": "C", "value": 51}],
                "amps": [{"name": "Services", "result": f"checked_at|{iso(now)}\n{SERVICES}"}]}

    nodes = build_node_config(registry(*[node(f"n{i}", i % 250 + 1, tailscale_public_key="nodekey:" + format(i, "064x"))
                                         for i in range(count)]), TAILNET, 61208)
    temp = tempfile.mkdtemp()
    app = TrackerApp(temp, node_config=nodes, fetcher=fetch, clock=lambda: clock[0], tailnet_domain=TAILNET,
                     prober=lambda url, expect, **kw: {"status": "up", "httpStatus": 200, "latencyMs": 1.0, "error": None})
    db_path = str(app.store.path)
    probe = sqlite3.connect(db_path, isolation_level=None)
    page = probe.execute("PRAGMA page_size").fetchone()[0]
    checks = [f"http://n{i}:8080/" for i in range(10)]
    frames, started = 0.0, time.monotonic()
    for poll in range(polls):
        clock[0] += POLL_SECONDS
        app.collector.collect_once()
        app.run_checks()
        now = clock[0]
        app.store.record_checks({url: {"status": "up", "httpStatus": 200, "latencyMs": 1.0 + poll % 5, "error": None,
                                       "checkedAt": iso(now)} for url in checks}, now)
        wal = db_path + "-wal"
        frames += (os.path.getsize(wal) if os.path.exists(wal) else 0) / (page + 24)  # emptied below: this poll's log
        probe.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    written = frames * (page + 24)
    size = os.path.getsize(db_path)
    rows = probe.execute("SELECT COUNT(*) FROM history").fetchone()[0]
    print(json.dumps({"nodes": count, "polls": polls, "walBytesPerPoll": round(written / polls),
                      "walMBPerDay": round(written / polls * 86400 / POLL_SECONDS / 1e6), "dbBytes": size, "historyRows": rows,
                      "seconds": round(time.monotonic() - started, 1)}))
    for table, column in (("history", "document"), ("history_hourly", "document"), ("observed_hourly", "name")):
        print(table, probe.execute(f"SELECT COUNT(*), AVG(length({column})) FROM {table}").fetchone())
    print("pages", probe.execute("PRAGMA page_count").fetchone()[0], "free", probe.execute("PRAGMA freelist_count").fetchone()[0])
    probe.close()
    shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    main(int(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) == 3 else 240)
