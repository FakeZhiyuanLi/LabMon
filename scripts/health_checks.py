"""Health checks: a widget data source the hub measures itself.

Three kinds, chosen by the URL scheme: ``http://`` and ``https://`` (a GET,
judged by its status code), ``tcp://host:port`` (the port accepts a
connection) and ``tls://host:port`` (a verified TLS handshake). HTTPS and TLS
checks also report how many days the certificate has left.

A check of a device with a self-signed certificate (a NAS's web UI, Proxmox)
can say ``"verify": false`` to skip certificate verification, or pin the
certificate with ``"fingerprint": "sha256:<64 hex digits>"``: then only that
exact certificate is accepted, whoever signed it. Both still report its expiry.

Checks are declared in the dashboard spec (``http-check`` widgets), but the
hub only probes hosts it already trusts: registered nodes (by id, Tailscale
name or recorded address) and hosts the operator lists in ``check_hosts``.
An agent editing the layout therefore cannot point the hub at an arbitrary
address. Only the status line and timing are recorded; bodies are never read
and redirects are never followed.
"""
from __future__ import annotations

import concurrent.futures
import calendar
import datetime as dt
import hashlib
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


def _spec_check_entries(spec):
    for page in (spec or {}).get("pages", []):
        for widget in page.get("widgets", []):
            if widget.get("type") == "http-check":
                yield from widget.get("checks", [])


def spec_checks(spec):
    """{url: expected status or None} for every http-check widget in a spec."""
    found = {}
    for check in _spec_check_entries(spec):
        found.setdefault(check["url"], check.get("expect"))
    return found


def normal_fingerprint(value):
    """"sha256:AB:CD:..." or "sha256:abcd..." as 64 lowercase hex digits, or None if it is not one."""
    if not isinstance(value, str) or not value.lower().startswith("sha256:"):
        return None
    digits = value[7:].replace(":", "").lower()
    return digits if len(digits) == 64 and all(c in "0123456789abcdef" for c in digits) else None


def spec_tls(spec):
    """{url: {"verify": False} and/or {"fingerprint": hex}} for checks that do not use the default verification.

    The first check with a URL decides, as it does for ``expect``."""
    found, seen = {}, set()
    for check in _spec_check_entries(spec):
        if check["url"] in seen:
            continue
        seen.add(check["url"])
        options = {}
        if check.get("verify") is False:
            options["verify"] = False
        if normal_fingerprint(check.get("fingerprint")):
            options["fingerprint"] = normal_fingerprint(check["fingerprint"])
        if options:
            found[check["url"]] = options
    return found


def _days_until(seconds):
    return round((seconds - time.time()) / 86400, 1)


def _days_left(certificate):
    try:
        return _days_until(ssl.cert_time_to_seconds(certificate["notAfter"]))
    except (KeyError, TypeError, ValueError):
        return None


def _der_item(data, at):
    """(tag, content start, content end) of the DER item at ``at``."""
    tag, length, at = data[at], data[at + 1], at + 2
    if length & 0x80:
        size = length & 0x7F
        length, at = int.from_bytes(data[at:at + size], "big"), at + size
    return tag, at, at + length


def der_not_after(der):
    """The notAfter time of a DER certificate, in seconds since the epoch, or None.

    Python decodes a peer's certificate only when it was verified, so checks that skip verification read
    the expiry here: Certificate > tbsCertificate > [version], serial, signature, issuer, validity > notAfter."""
    try:
        _, at, _ = _der_item(der, 0)
        _, at, _ = _der_item(der, at)
        tag, _, end = _der_item(der, at)
        if tag == 0xA0:  # explicit version
            at = end
        for _ in range(3):  # serial, signature algorithm, issuer
            _, _, at = _der_item(der, at)
        _, at, _ = _der_item(der, at)  # validity
        _, _, at = _der_item(der, at)  # notBefore
        tag, start, end = _der_item(der, at)
        text = der[start:end].decode("ascii")
        if tag == 0x17:  # UTCTime, YYMMDDHHMMSSZ (RFC 5280: 50-99 are 19xx)
            year = int(text[:2])
            text = ("19" if year >= 50 else "20") + text
        elif tag != 0x18:  # GeneralizedTime, YYYYMMDDHHMMSSZ
            return None
        return calendar.timegm(time.strptime(text, "%Y%m%d%H%M%SZ"))
    except (IndexError, ValueError, UnicodeDecodeError):
        return None


def tls_context(verify=True, fingerprint=None):
    """The default verified context, or one that accepts any certificate (checked by fingerprint, if given, after the handshake)."""
    context = ssl.create_default_context()
    if not verify or fingerprint:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


class FingerprintMismatch(ssl.SSLError):
    """The server's certificate is not the pinned one."""


def certificate_days(tls, verify=True, fingerprint=None):
    """Days left on the peer's certificate; raises FingerprintMismatch if it is not the pinned one."""
    der = tls.getpeercert(binary_form=True) or b""
    if fingerprint and hashlib.sha256(der).hexdigest() != fingerprint:
        raise FingerprintMismatch("certificate fingerprint mismatch")
    if verify and not fingerprint:
        return _days_left(tls.getpeercert())
    seconds = der_not_after(der)
    return _days_until(seconds) if seconds is not None else None


def _down(error):
    return {"status": "down", "httpStatus": None, "latencyMs": None, "error": error}


def _tls_down(error):
    return _down("certificate fingerprint mismatch" if isinstance(error, FingerprintMismatch) else "TLS error")


def probe_socket(url, timeout=CHECK_TIMEOUT_SECONDS, clock=time.monotonic, verify=True, fingerprint=None):
    """tcp://host:port accepts a connection; tls://host:port also completes a (verified or pinned) handshake."""
    parsed = urlsplit(url)
    started = clock()
    try:
        with socket.create_connection((parsed.hostname, parsed.port), timeout=timeout) as sock:
            days = None
            if parsed.scheme == "tls":
                with tls_context(verify, fingerprint).wrap_socket(sock, server_hostname=parsed.hostname) as tls:
                    days = certificate_days(tls, verify, fingerprint)
            latency = round((clock() - started) * 1000, 1)
        result = {"status": "up", "httpStatus": None, "latencyMs": latency, "error": None}
        if days is not None:
            result["certificateDaysLeft"] = days
            if days <= 0:
                result.update(status="down", error="certificate expired")
        return result
    except ssl.SSLError as error:
        return _tls_down(error)
    except (TimeoutError, socket.timeout):  # socket.timeout is not a TimeoutError before Python 3.10
        return _down("timeout")
    except OSError:
        return _down("unreachable")


def probe(url, expect=None, timeout=CHECK_TIMEOUT_SECONDS, clock=time.monotonic, verify=True, fingerprint=None):
    """One GET (never reading the body), or a TCP/TLS connection for tcp:// and tls:// URLs.

    ``verify=False`` or a ``fingerprint`` (64 hex digits of the certificate's SHA-256) applies to https:// and tls://."""
    parsed = urlsplit(url)
    if parsed.scheme in {"tcp", "tls"}:
        return probe_socket(url, timeout, clock, verify, fingerprint)
    path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
    if parsed.scheme == "https":
        connection = http.client.HTTPSConnection(parsed.hostname, parsed.port, timeout=timeout, context=tls_context(verify, fingerprint))
    else:
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=timeout)
    started = clock()
    try:
        connection.connect()  # the certificate is checked before anything is sent
        days = certificate_days(connection.sock, verify, fingerprint) if parsed.scheme == "https" else None
        connection.request("GET", path, headers={"User-Agent": "LabMon health check", "Connection": "close"})
        code = connection.getresponse().status
        latency = round((clock() - started) * 1000, 1)
        ok = code == expect if expect else 200 <= code < 400
        result = {"status": "up" if ok else "down", "httpStatus": code, "latencyMs": latency, "error": None if ok else f"HTTP {code}"}
        if days is not None:
            result["certificateDaysLeft"] = days
        return result
    except ssl.SSLError as error:
        return _tls_down(error)
    except (TimeoutError, socket.timeout):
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

    def run(self, checks, tls=None):
        """``checks`` is {url: expect}. Disallowed hosts are recorded, never contacted.

        ``tls`` is {url: {"verify": False} or {"fingerprint": hex}} for checks that do not verify the usual way.
        Checks past MAX_CHECKS are recorded as skipped, so they show why they have no result.
        """
        tls = tls or {}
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
                futures = {url: pool.submit(self.prober, url, expect, **tls.get(url, {})) for url, expect in allowed.items()}
                for url, future in futures.items():
                    results[url] = {**future.result(), "checkedAt": now}
        with self.lock:
            self.latest = results
        return results

    def results(self):
        with self.lock:
            return dict(self.latest)
