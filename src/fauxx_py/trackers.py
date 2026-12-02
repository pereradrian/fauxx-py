"""Are the trackers being blocked at the DNS level? (Fauxx TrackerDnsProbe, issue #341.)

A DNS blocker (Pi-hole, NextDNS, AdGuard Home, a filtering router) answers tracker names with nothing, so the decoy
visits never reach the trackers and silently do no good. The probe looks up three well-known tracker hostnames and one
control hostname through the resolver the decoy browser uses. Trackers failing while the control resolves is a block.
DNS lookups only: nothing here ever connects to, or requests anything from, a tracker.
"""
from __future__ import annotations

import random
import time

from . import assets

CONTROL_HOST = "wikipedia.org"
SAMPLE = 3
RECHECK_S = 6 * 3600


def probe(lookup, rng: random.Random | None = None) -> dict:
    """`lookup(host)` returns addresses or raises OSError. Result: {state, blocked, checked, at}.
    state: BLOCKED | REACHABLE | UNKNOWN (the control host failed too: offline, or no verdict possible)."""
    rng = rng or random.Random()
    hosts = rng.sample(assets.load("tracker_hosts.json")["domains"], SAMPLE)

    def ok(host: str) -> bool:
        try:
            return bool(lookup(host))
        except (OSError, ValueError):
            return False

    control = ok(CONTROL_HOST)
    results = {h: ok(h) for h in hosts}
    failed = [h for h, good in results.items() if not good]
    if not control:
        state = "UNKNOWN"
    elif len(failed) == SAMPLE:
        state = "BLOCKED"
    else:
        state = "REACHABLE"
    return {"state": state, "blocked": failed if control else [], "checked": hosts, "at": time.time()}
