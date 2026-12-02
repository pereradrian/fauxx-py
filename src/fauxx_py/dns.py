"""Custom DNS for the decoy browser (Fauxx CustomDnsRouter, DohPresets, LoopbackProxy).

Modes: `system` (the machine's resolver), `doh` (encrypted DNS-over-HTTPS: a preset, or your own URL with an optional
server IP) and `plain` (an unencrypted DNS server you name, which your network and ISP can read). When it is not
`system`, the browser goes through a small proxy on 127.0.0.1 that looks every host up with your resolver and refuses
destinations that resolve to a private address. Off by default; "also use it for DNS noise" sends the noise lookups
there too. Unless "never fall back" (strict) is on, a slow or unreachable resolver hands lookups to the system
resolver for a minute at a time.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import ssl
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

PRESETS = {
    "quad9": ("Quad9", "https://dns.quad9.net/dns-query", ["9.9.9.9", "149.112.112.112"]),
    "cloudflare": ("Cloudflare", "https://cloudflare-dns.com/dns-query", ["1.1.1.1", "1.0.0.1"]),
    "mullvad": ("Mullvad", "https://dns.mullvad.net/dns-query", ["194.242.2.2"]),
    "google": ("Google", "https://dns.google/dns-query", ["8.8.8.8", "8.8.4.4"]),
}
LOCAL_SUFFIXES = (".lan", ".local", ".localhost", ".home.arpa", ".internal", ".intranet", ".corp", ".home", ".localdomain")
FALLBACK_HOLD_S = 60.0
LOOKUP_TIMEOUT_S = 5.0
CACHE_MAX_S = 300.0


# ---- wire format ------------------------------------------------------------------------------------------------
def build_query(name: str, qtype: int, ident: int = 0) -> bytes:
    labels = b"".join(bytes([len(p)]) + p.encode("idna") for p in name.rstrip(".").split("."))
    return struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 0) + labels + b"\x00" + struct.pack(">HH", qtype, 1)


def _skip_name(msg: bytes, i: int) -> int:
    while True:
        n = msg[i]
        if n == 0:
            return i + 1
        if n & 0xC0 == 0xC0:
            return i + 2
        i += 1 + n


def parse_addresses(msg: bytes) -> list[str]:
    """The A and AAAA addresses of a DNS response; ValueError on a malformed message or a failure code."""
    if len(msg) < 12:
        raise ValueError("short DNS message")
    _, flags, qd, an, _, _ = struct.unpack(">HHHHHH", msg[:12])
    if flags & 0x000F not in (0, 3):  # NOERROR, NXDOMAIN are answers; anything else is a resolver problem
        raise ValueError(f"DNS error code {flags & 0xF}")
    i = 12
    try:
        for _ in range(qd):
            i = _skip_name(msg, i) + 4
        out = []
        for _ in range(an):
            i = _skip_name(msg, i)
            rtype, _cls, _ttl, rdlen = struct.unpack(">HHIH", msg[i:i + 10])
            i += 10
            if rtype == 1 and rdlen == 4:
                out.append(socket.inet_ntoa(msg[i:i + 4]))
            elif rtype == 28 and rdlen == 16:
                out.append(socket.inet_ntop(socket.AF_INET6, msg[i:i + 16]))
            i += rdlen
        return out
    except (IndexError, struct.error):
        raise ValueError("malformed DNS message") from None


# ---- validation (what the settings page accepts) -----------------------------------------------------------------
def _private_host(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        return not ip.is_global
    except ValueError:
        return "." not in host or host.lower().endswith(LOCAL_SUFFIXES)


def valid_doh_url(url: str, server_ip: str = "") -> bool:
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        return False
    if parts.scheme == "https":
        return True
    ip = _parse_ip(server_ip)  # cleartext is only for a resolver on your own network
    return (ip is not None and not ip.is_global) or _private_host(host)


def _parse_ip(text: str):
    try:
        return ipaddress.ip_address(text.strip().strip("[]"))
    except ValueError:
        return None


def parse_plain_server(text: str) -> tuple[str, int] | None:
    """`1.2.3.4`, `1.2.3.4:5353`, `[2001:db8::1]:53` or a bare IPv6 address; None when it is not an IP address."""
    text = (text or "").strip()
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port = int(rest[1:]) if rest.startswith(":") and rest[1:].isdigit() else 53
    elif text.count(":") == 1:
        host, _, p = text.partition(":")
        port = int(p) if p.isdigit() else 0
    else:
        host, port = text, 53
    return (host, port) if _parse_ip(host) is not None and 0 < port < 65536 else None


# ---- resolvers ----------------------------------------------------------------------------------------------------
class DohResolver:
    def __init__(self, url: str, server_ip: str = "", skip_cert: bool = False, bootstrap: list[str] | None = None):
        self.url, self.server_ip, self.skip_cert = url, server_ip.strip(), skip_cert
        self.bootstrap = bootstrap or []

    def _post(self, wire: bytes) -> bytes:
        parts = urlsplit(self.url)
        host = parts.hostname
        pin = self.server_ip or (self.bootstrap[0] if self.bootstrap else "")
        ctx = ssl.create_default_context()
        if self.skip_cert:  # a self-hosted resolver with a self-signed certificate
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        url = self.url
        headers = {"Content-Type": "application/dns-message", "Accept": "application/dns-message"}
        if pin and parts.scheme == "http":  # connect to the given address, keep the name in Host
            url = self.url.replace(host, pin, 1)
            headers["Host"] = host
        req = urllib.request.Request(url, data=wire, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=LOOKUP_TIMEOUT_S, context=ctx) as r:
            return r.read()

    def lookup(self, host: str) -> list[str]:
        out: list[str] = []
        for qtype in (1, 28):
            out += parse_addresses(self._post(build_query(host, qtype)))
        return out


class PlainResolver:
    def __init__(self, server: tuple[str, int]):
        self.server = server

    def lookup(self, host: str) -> list[str]:
        out: list[str] = []
        family = socket.AF_INET6 if ":" in self.server[0] else socket.AF_INET
        for qtype in (1, 28):
            with socket.socket(family, socket.SOCK_DGRAM) as s:
                s.settimeout(LOOKUP_TIMEOUT_S)
                s.sendto(build_query(host, qtype), self.server)
                out += parse_addresses(s.recv(4096))
        return out


def system_lookup(host: str) -> list[str]:
    return sorted({i[4][0] for i in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)})


class Router:
    """Looks a host up with the configured resolver, with a short cache and the fall-back rule."""

    def __init__(self, cfg: dict, clock=time.monotonic, system=system_lookup):
        self.cfg, self.clock, self.system = cfg, clock, system
        self.mode = cfg.get("mode", "system")
        self.strict = bool(cfg.get("strict"))
        self.down_until = 0.0
        self.cache: dict[str, tuple[float, list[str]]] = {}
        self.resolver = self._build()

    @property
    def active(self) -> bool:
        return self.mode != "system" and self.resolver is not None

    def _build(self):
        if self.mode == "doh":
            provider = self.cfg.get("doh_provider", "quad9")
            if provider == "custom":
                url, ip = self.cfg.get("doh_url", "").strip(), self.cfg.get("doh_ip", "")
                if not valid_doh_url(url, ip):
                    return None
                return DohResolver(url, ip, bool(self.cfg.get("skip_cert_check")))
            label, url, boot = PRESETS.get(provider, PRESETS["quad9"])
            return DohResolver(url, bootstrap=boot)
        if self.mode == "plain":
            server = parse_plain_server(self.cfg.get("plain_server", ""))
            return PlainResolver(server) if server else None
        return None

    def lookup(self, host: str) -> list[str]:
        now = self.clock()
        hit = self.cache.get(host)
        if hit and now < hit[0]:
            return hit[1]
        if not self.active:
            return self.system(host)
        if now >= self.down_until:
            try:
                addrs = self.resolver.lookup(host)
                self.cache[host] = (now + CACHE_MAX_S, addrs)
                return addrs
            except (OSError, ValueError, urllib.error.URLError):
                self.down_until = now + FALLBACK_HOLD_S
        if self.strict:
            raise OSError("custom DNS is down and falling back to the system resolver is off")
        return self.system(host)


# ---- the loopback proxy the browser goes through ------------------------------------------------------------------
class Proxy:
    def __init__(self, router: Router, is_host_blocked):
        self.router, self.blocked = router, is_host_blocked
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _connect(self, host: str, port: int):
        if self.blocked(host):
            raise OSError("blocked host")
        loop = asyncio.get_running_loop()
        addrs = [host] if _parse_ip(host) else await loop.run_in_executor(None, self.router.lookup, host)
        last: Exception = OSError("no address")
        for a in addrs:
            ip = _parse_ip(a)
            if ip is None or not ip.is_global:
                last = OSError("resolves to a private address")
                continue
            try:
                return await asyncio.wait_for(asyncio.open_connection(a, port), 10)
            except (OSError, asyncio.TimeoutError) as e:
                last = e
        raise last

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream = None
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
            first, _, rest = head.partition(b"\r\n")
            method, target, version = first.decode("latin1").split(" ", 2)
            if method == "CONNECT":
                host, _, port = target.rpartition(":")
                ur, uw = upstream = await self._connect(host.strip("[]"), int(port or 443))
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
            else:
                parts = urlsplit(target)
                ur, uw = upstream = await self._connect(parts.hostname or "", parts.port or 80)
                path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                lines = [l for l in rest.split(b"\r\n") if l and not l.lower().startswith((b"proxy-", b"connection:"))]
                uw.write(f"{method} {path} {version}\r\n".encode("latin1") + b"\r\n".join(lines) + b"\r\nConnection: close\r\n\r\n")
                await uw.drain()
            await asyncio.gather(self._pipe(reader, uw), self._pipe(ur, writer))
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            try:
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                await writer.drain()
            except OSError:
                pass
        finally:
            for w in (writer, upstream[1] if upstream else None):
                if w:
                    w.close()

    @staticmethod
    async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while data := await src.read(65536):
                dst.write(data)
                await dst.drain()
        except OSError:
            pass
        finally:
            try:
                dst.close()
            except OSError:
                pass
