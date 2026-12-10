"""Health checks: a widget data source the hub measures itself.

Three kinds, chosen by the URL scheme: ``http://`` and ``https://`` (a GET,
judged by its status code), ``tcp://host:port`` (the port accepts a
connection) and ``tls://host:port`` (a verified TLS handshake). HTTPS and TLS
checks also report how many days the certificate has left.

Checks are declared in the dashboard spec (``http-check`` widgets), but the
hub only probes hosts it already trusts: registered nodes (by id, Tailscale
name or recorded address) and hosts the operator lists in ``check_hosts``.
An agent editing the layout therefore cannot point the hub at an arbitrary
address. Only the status line and timing are recorded; bodies are never read
and redirects are never followed.
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import http.client
import socket
import ssl
import sys
import threading
import time
from urllib.parse import urlsplit

CHECK_TIMEOUT_SECONDS = 4
# Per poll: a layout's checks (dashboard_spec.MAX_CHECKS_PER_LAYOUT) and the catalog's
# (catalog_store.MAX_HEALTH_CHECKS). Both are refused beyond their limit when they are
# proposed; this cap only guards what was saved before, and checks past it are
# reported as skipped, never dropped. 16 workers keep a poll where every check times
# out about as short as 80 checks with 8 workers were.
MAX_CHECKS = 130
MAX_WORKERS = 16


def check_hosts(node_config, tailnet_domain, extra_hosts=()):
    """Every host name or address a check may target, lowercase."""
    hosts = {host.lower() for host in extra_hosts}
    for node in node_config:
        hostname = urlsplit(node["url"]).hostname or ""
        address = urlsplit(node.get("collector_url") or node["url"]).hostname or ""
        hosts |= {node["id"].lower(), hostname.lower(), address.lower(), hostname.split(".")[0].lower()}
    if tailnet_domain:
        hosts |= {f"{host}.{tailnet_domain}".lower() for host in list(hosts) if "." not in host and ":" not in host}
    return frozenset(h for h in hosts if h)


def host_of(url):
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def spec_checks(spec):
    """{url: expected status or None} for every http-check widget in a spec."""
    found = {}
    for page in (spec or {}).get("pages", []):
        for widget in page.get("widgets", []):
            if widget.get("type") == "http-check":
                for check in widget.get("checks", []):
                    found.setdefault(check["url"], check.get("expect"))
    return found


def _days_left(certificate):
    try:
        return round((ssl.cert_time_to_seconds(certificate["notAfter"]) - time.time()) / 86400, 1)
    except (KeyError, TypeError, ValueError):
        return None


def _down(error):
    return {"status": "down", "httpStatus": None, "latencyMs": None, "error": error}


def probe_socket(url, timeout=CHECK_TIMEOUT_SECONDS, clock=time.monotonic):
    """tcp://host:port accepts a connection; tls://host:port also completes a verified handshake."""
    parsed = urlsplit(url)
    started = clock()
    try:
        with socket.create_connection((parsed.hostname, parsed.port), timeout=timeout) as sock:
            days = None
            if parsed.scheme == "tls":
                with ssl.create_default_context().wrap_socket(sock, server_hostname=parsed.hostname) as tls:
                    days = _days_left(tls.getpeercert())
            latency = round((clock() - started) * 1000, 1)
        result = {"status": "up", "httpStatus": None, "latencyMs": latency, "error": None}
        if days is not None:
            result["certificateDaysLeft"] = days
            if days <= 0:
                result.update(status="down", error="certificate expired")
        return result
    except ssl.SSLError:
        return _down("TLS error")
    except TimeoutError:
        return _down("timeout")
    except OSError:
        return _down("unreachable")


def probe(url, expect=None, timeout=CHECK_TIMEOUT_SECONDS, clock=time.monotonic):
    """One GET (never reading the body), or a TCP/TLS connection for tcp:// and tls:// URLs."""
    parsed = urlsplit(url)
    if parsed.scheme in {"tcp", "tls"}:
        return probe_socket(url, timeout, clock)
    path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
    if parsed.scheme == "https":
        connection = http.client.HTTPSConnection(parsed.hostname, parsed.port, timeout=timeout, context=ssl.create_default_context())
    else:
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=timeout)
    started = clock()
    try:
        connection.request("GET", path, headers={"User-Agent": "LabMon health check", "Connection": "close"})
        days = _days_left(connection.sock.getpeercert()) if parsed.scheme == "https" and connection.sock else None
        code = connection.getresponse().status
        latency = round((clock() - started) * 1000, 1)
        ok = code == expect if expect else 200 <= code < 400
        result = {"status": "up" if ok else "down", "httpStatus": code, "latencyMs": latency, "error": None if ok else f"HTTP {code}"}
        if days is not None:
            result["certificateDaysLeft"] = days
        return result
    except ssl.SSLError:
        return {"status": "down", "httpStatus": None, "latencyMs": None, "error": "TLS error"}
    except TimeoutError:
        return {"status": "down", "httpStatus": None, "latencyMs": None, "error": "timeout"}
    except OSError:
        return {"status": "down", "httpStatus": None, "latencyMs": None, "error": "unreachable"}
    except (http.client.HTTPException, ValueError):
        return {"status": "down", "httpStatus": None, "latencyMs": None, "error": "invalid response"}
    finally:
        connection.close()


class CheckRunner:
    """Runs the live layout's checks each poll and keeps the latest result per URL."""

    def __init__(self, allowed_hosts=frozenset(), prober=probe, clock=time.time):
        self.allowed_hosts = frozenset(allowed_hosts)
        self.prober, self.clock = prober, clock
        self.lock = threading.Lock()
        self.latest = {}
        self.skipped = 0

    def run(self, checks):
        """``checks`` is {url: expect}. Disallowed hosts are recorded, never contacted.

        Checks past MAX_CHECKS are recorded as skipped, so they show why they have no result.
        """
        now = dt.datetime.fromtimestamp(self.clock(), dt.timezone.utc).isoformat(timespec="seconds")
        urls = list(checks)
        skipped = {url: {"status": "skipped", "httpStatus": None, "latencyMs": None, "checkedAt": now,
                         "error": f"not checked: the hub runs at most {MAX_CHECKS} health checks"}
                   for url in urls[MAX_CHECKS:]}
        checks = {url: checks[url] for url in urls[:MAX_CHECKS]}
        if len(skipped) != self.skipped:  # say so in the hub log once, not every poll
            self.skipped = len(skipped)
            if skipped:
                print(f"labmon: {len(skipped)} health checks not run, the hub runs at most {MAX_CHECKS}; "
                      "remove checks from the layout or health URLs from catalog cards", file=sys.stderr, flush=True)
        allowed = {url: expect for url, expect in checks.items() if host_of(url) in self.allowed_hosts}
        results = {url: {"status": "blocked", "httpStatus": None, "latencyMs": None, "checkedAt": now,
                         "error": "host is not a registered node or in check_hosts"}
                   for url in checks if url not in allowed}
        results.update(skipped)
        if allowed:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(allowed)), thread_name_prefix="health-check") as pool:
                futures = {url: pool.submit(self.prober, url, expect) for url, expect in allowed.items()}
                for url, future in futures.items():
                    results[url] = {**future.result(), "checkedAt": now}
        with self.lock:
            self.latest = results
        return results

    def results(self):
        with self.lock:
            return dict(self.latest)
