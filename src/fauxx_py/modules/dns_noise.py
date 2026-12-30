"""DNS noise (Fauxx DnsNoiseModule): resolve a decoy site, then the hosts its pages load (learned from our own
visits, or hosts pages commonly load), one after another within about a second, as a browser asks for them.
Lookups go to the system resolver, whose logs (the ISP's, the network's) are the point."""
from __future__ import annotations

import asyncio
import random
import socket

MAX_BURST_LOOKUPS = 15
PARSE_DELAY_S = (0.05, 0.25)
LOOKUP_GAP_S = (0.005, 0.12)


async def resolve(host: str) -> int | None:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return len({i[4][0] for i in infos})
    except OSError:
        return None


class DnsNoiseModule:
    name = "dns_noise"
    action_type = "DNS_LOOKUP"

    def __init__(self, ctx, resolver=None):
        self.ctx = ctx
        self.resolver = resolver or ctx.noise_resolve

    def held_back(self) -> bool:
        return False

    async def run(self, category: str, rng: random.Random) -> dict:
        c = self.ctx
        sites = c.store.get("custom_pool")["sites"]
        nxt = c.crawl.next(category, rng, c.persona_key("SITES"), c.persona_interests("SITES"), sites) or c.crawl.next(None, rng)
        if nxt is None:
            return {"detail": "No eligible domain", "success": False}
        entry, wait = nxt
        if wait:
            await asyncio.sleep(wait)
        c.crawl.mark_visited(entry.domain)
        ips = await self.resolver(entry.domain)
        lookups = 1
        if ips is not None:
            others = [h for h in c.crawl.dependencies(entry.domain, rng) if not c.domain_blocklist.is_blocked_host(h)]
            if others:
                await asyncio.sleep(rng.uniform(*PARSE_DELAY_S))
                for host in others[:MAX_BURST_LOOKUPS]:
                    await self.resolver(host)
                    lookups += 1
                    await asyncio.sleep(rng.uniform(*LOOKUP_GAP_S))
        meta = {"lookups": lookups} if ips is not None else {"lookups": lookups, "failure": "the name does not resolve"}
        return {"detail": entry.domain, "success": ips is not None, "meta": meta}
