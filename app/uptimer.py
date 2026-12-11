#!/usr/bin/env python3
"""uptimer: pings targets continuously, stores results in SQLite, serves a web UI + JSON API."""
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("UPTIMER_DB", os.path.join(BASE, "data", "uptimer.db"))
TARGETS = [t.strip() for t in os.environ.get("UPTIMER_TARGETS", "8.8.8.8,1.1.1.1,192.168.1.1,192.168.1.2,192.168.1.20,192.168.1.200").split(",") if t.strip()]
INTERVAL = float(os.environ.get("UPTIMER_INTERVAL", "5"))
RETENTION_DAYS = int(os.environ.get("UPTIMER_RETENTION_DAYS", "90"))
HOST = os.environ.get("UPTIMER_HOST", "127.0.0.1")
PORT = int(os.environ.get("UPTIMER_PORT", "8750"))
OUTAGE_MIN_LOSSES = 3  # consecutive losses that count as an outage (vs. minor packet loss)
RTT_RE = re.compile(r"time[=<]([\d.]+)\s*ms")


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with connect() as c:
        c.execute("CREATE TABLE IF NOT EXISTS ping (ts INTEGER NOT NULL, target TEXT NOT NULL, rtt REAL)")
        c.execute("CREATE INDEX IF NOT EXISTS ping_target_ts ON ping (target, ts)")


def ping_once(target):
    """Return RTT in ms, or None if the ping was lost."""
    try:
        out = subprocess.run(
            ["ping", "-n", "-c", "1", "-W", "2", target],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except (subprocess.TimeoutExpired, OSError):
        return None
    m = RTT_RE.search(out)
    return float(m.group(1)) if m else None


def collector(target):
    conn = connect()
    last_prune = 0
    nxt = time.time()
    while True:
        ts = int(time.time())
        rtt = ping_once(target)
        conn.execute("INSERT INTO ping (ts, target, rtt) VALUES (?, ?, ?)", (ts, target, rtt))
        conn.commit()
        if ts - last_prune > 3600:
            conn.execute("DELETE FROM ping WHERE ts < ?", (ts - RETENTION_DAYS * 86400,))
            conn.commit()
            last_prune = ts
        nxt += INTERVAL
        delay = nxt - time.time()
        if delay < 0:
            nxt = time.time()
            delay = 0
        time.sleep(delay)


def series(target, start, end, bucket, offset):
    with connect() as c:
        rows = c.execute(
            """SELECT ((ts + ?) / ?) * ? - ? AS b, COUNT(*), SUM(rtt IS NULL),
                      AVG(rtt), MIN(rtt), MAX(rtt)
               FROM ping WHERE target = ? AND ts >= ? AND ts < ?
               GROUP BY b ORDER BY b""",
            (offset, bucket, bucket, offset, target, start, end),
        ).fetchall()
    return [
        {"t": r[0], "n": r[1], "lost": r[2] or 0,
         "avg": None if r[3] is None else round(r[3], 2),
         "min": r[4], "max": r[5]}
        for r in rows
    ]


def events(target, start, end):
    """Group consecutive lost pings into events."""
    with connect() as c:
        rows = c.execute(
            "SELECT ts FROM ping WHERE target = ? AND rtt IS NULL AND ts >= ? AND ts < ? ORDER BY ts",
            (target, start, end),
        ).fetchall()
    out, cur = [], None
    gap = INTERVAL * 1.5
    for (ts,) in rows:
        if cur and ts - cur["last"] <= gap:
            cur["last"] = ts
            cur["lost"] += 1
        else:
            cur = {"start": ts, "last": ts, "lost": 1}
            out.append(cur)
    res = []
    for e in out:
        res.append({
            "start": e["start"],
            "end": e["last"] + int(INTERVAL),
            "duration": e["last"] - e["start"] + int(INTERVAL),
            "lost": e["lost"],
            "kind": "outage" if e["lost"] >= OUTAGE_MIN_LOSSES else "loss",
        })
    res.reverse()
    return res[:500]


def clamp_int(q, key, default, lo=None, hi=None):
    try:
        v = int(q.get(key, [default])[0])
    except (ValueError, TypeError):
        v = default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


class Handler(BaseHTTPRequestHandler):
    server_version = "uptimer"

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype, cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/config":
            with connect() as c:
                first = {t: c.execute("SELECT MIN(ts) FROM ping WHERE target = ?", (t,)).fetchone()[0] for t in TARGETS}
            return self.send(200, json.dumps({
                "targets": TARGETS, "interval": INTERVAL, "outageMinLosses": OUTAGE_MIN_LOSSES,
                "first": first, "now": int(time.time())}).encode(), "application/json")
        if u.path in ("/api/series", "/api/events"):
            target = q.get("target", [TARGETS[0]])[0]
            if target not in TARGETS:
                return self.send(400, b'{"error":"unknown target"}', "application/json")
            now = int(time.time())
            end = clamp_int(q, "end", now + 1)
            start = clamp_int(q, "start", end - 3600, lo=end - 400 * 86400)
            if u.path == "/api/events":
                data = events(target, start, end)
            else:
                bucket = clamp_int(q, "bucket", 60, lo=1, hi=86400)
                offset = clamp_int(q, "offset", 0, lo=-86400, hi=86400)
                if (end - start) / bucket > 5000:
                    return self.send(400, b'{"error":"too many buckets"}', "application/json")
                data = series(target, start, end, bucket, offset)
            return self.send(200, json.dumps(data).encode(), "application/json")
        if u.path in ("/favicon.svg", "/favicon.ico"):
            with open(os.path.join(BASE, "static", "favicon.svg"), "rb") as f:
                return self.send(200, f.read(), "image/svg+xml", cache="public, max-age=86400")
        if u.path in ("/", "/index.html"):
            with open(os.path.join(BASE, "static", "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        self.send(404, b"not found", "text/plain")


def main():
    init_db()
    for t in TARGETS:
        threading.Thread(target=collector, args=(t,), daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
