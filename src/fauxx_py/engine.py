"""The engine loop (Fauxx PoisonEngine): pick a topic from the targeting weights, pick an enabled module, act, log,
pay for the action from the budget, and wait as the session scheduler says."""
from __future__ import annotations

import asyncio
import collections
import datetime as dt
import logging
import random
import time
from pathlib import Path

from . import adversarial, assets, dns, personas, targeting, trackers
from .blocklist import DomainBlocklist, QueryBlocklist
from .browser import Browser, short
from .crawl import CrawlList
from .extension_link import ExtensionBrowser, ExtensionLink
from .health import Health
from .modules import pages
from .modules.dns_noise import DnsNoiseModule
from .modules.pages import PageModule
from .modules.search import SearchModule
from .pacing import Budget, DailyRhythm, Scheduler
from .queries import GrammarGenerator, MarkovGenerator, QueryBank
from .store import INTENSITIES, MODULES, Store

log = logging.getLogger("fauxx")
ACTION_TIMEOUT_S = 180
ROTATION_CHECK_S = 1800
BROWSER_MODULES = {"search", "ad_pollution", "cookie_saturation"}


def loop_error_handler(loop, context: dict) -> None:
    """Cancelling an action mid-navigation (the action timeout, or a shutdown) abandons Playwright's own future, which
    asyncio later reports as "Future exception was never retrieved". The action is already logged as failed, so the
    browser library's leftovers are not errors; everything else goes to asyncio's default handler."""
    exc = context.get("exception")
    if exc is not None and type(exc).__module__.startswith("playwright"):
        log.debug("abandoned browser future: %s", type(exc).__name__)
        return
    loop.default_exception_handler(context)


def reason(result: dict) -> str:
    """Why an action failed, in a few words. Without a code, the module's own sentence says it (nothing left to visit, every
    engine backing off...); those never carry the search or the address."""
    meta = result.get("meta") or {}
    return ": ".join(str(x) for x in (meta.get("failure"), meta.get("why")) if x) or short(result["detail"])


class Engine:
    def __init__(self, store: Store, data_dir: Path, headless: bool = True, seed: int | None = None):
        self.store, self.data_dir, self.headless = store, Path(data_dir), headless
        self.rng = random.Random(seed)
        self.health = Health(store)
        self.query_blocklist = QueryBlocklist()
        self.domain_blocklist = DomainBlocklist()
        self.wake = asyncio.Event()
        self.state = "starting"
        self.next_at: float | None = None
        self.current: str | None = None
        self.topic: str | None = None
        self.visits: collections.deque = collections.deque(maxlen=300)  # [start, end, topic, persona id] of browser actions
        self.browser: Browser | ExtensionBrowser | None = None
        self.link = ExtensionLink(store, on_connect=self.poke)
        self.tracker_state: dict | None = None
        self._tracker_at = 0.0
        self._locale_tag = None
        self._budget: Budget | None = None
        self._scheduler: Scheduler | None = None
        self._habits_key = None
        self._dns_key = None
        self.router = dns.Router({})
        self.proxy: dns.Proxy | None = None
        self._setup_locale()

    # context used by the modules ------------------------------------------------------------------------------
    def _setup_locale(self) -> None:
        tag = assets.locale(self.store.get("locale")).tag
        if tag == self._locale_tag:
            return
        self._locale_tag = tag
        self.locale = assets.locale(tag)
        self.bank = QueryBank(self.query_blocklist)
        self.grammar = GrammarGenerator(self.bank, MarkovGenerator(self.bank), self.store.install_seed())
        self.crawl = CrawlList(tag, self.domain_blocklist, self.health)
        self.modules = {"search": SearchModule(self), "ad_pollution": PageModule(self, "ad_pollution"),
                        "cookie_saturation": PageModule(self, "cookie_saturation"), "dns_noise": DnsNoiseModule(self)}
        self._drop_browser()

    def _drop_browser(self) -> None:
        if self.browser:
            old, self.browser = self.browser, None
            try:
                asyncio.get_running_loop().create_task(old.close())
            except RuntimeError:
                pass

    def rate(self) -> int:
        return INTENSITIES.get(self.store.get("intensity"), 60)

    # personas: each channel follows the active persona after its own adoption lag --------------------------------
    def persona(self, channel: str = "WEIGHTS") -> dict | None:
        if not self.store.get("layers").get("personas", True):
            return None
        return personas.persona_for_channel(self.store.active_persona(), self.store.previous_persona(), channel)

    def persona_key(self, channel: str = "RHYTHM") -> str:
        p = self.persona(channel)
        return p["id"] if p else f"install:{self.store.install_seed()}"

    def persona_interests(self, channel: str = "WEIGHTS") -> list[str]:
        p = self.persona(channel)
        return p["interests"] if p else []

    def search_habits(self, allowed: list[str]) -> personas.SearchHabits:
        return personas.SearchHabits.derive(self.persona_key("SEARCH"), self.locale.tag, allowed)

    def session_habits(self) -> personas.SessionHabits:
        return personas.SessionHabits.derive(self.persona_key("RHYTHM"))

    async def browse_on(self, page, rng, deadline) -> int:
        return await pages.browse_on(self, page, rng, deadline)

    def weights(self) -> dict[str, float]:
        snaps = self.store.snapshots()
        return targeting.weights(self.store.get("profile"), self.store.imported(), self.persona_interests("WEIGHTS"),
                                 self.store.get("layers"), adversarial.sticky_confirmed(snaps),
                                 bool(self.store.get("adversarial")))

    def ensure_persona(self, force: bool = False) -> None:
        if not self.store.get("layers").get("personas", True):
            return
        current = self.store.active_persona()
        if current and not force and current["expires_at"] > time.time():
            return
        layers = dict(self.store.get("layers"), personas=False)
        base = targeting.weights(self.store.get("profile"), self.store.imported(), None, layers)
        recent = self.store.recent_personas()
        p = personas.generate(self.locale.tag, self.rng, base, self.store.get("profile"),
                              recent=[r["archetype"] + r["age_range"] + r["profession"] for r in recent],
                              recent_interests=[r["interests"] for r in recent])
        p.immediate = force
        self.store.activate_persona(p.to_dict())
        self.store.log("PERSONA_ROTATE", None, f"New persona: {p.archetype}, {p.age_range}, {p.profession}, "
                       f"{p.region}; interests {', '.join(p.interests)}", True)

    # custom DNS ------------------------------------------------------------------------------------------------
    async def _sync_dns(self) -> None:
        cfg = self.store.get("dns")
        key = tuple(sorted(cfg.items()))
        if key == self._dns_key:
            return
        self._dns_key = key
        if self.proxy:
            await self.proxy.stop()
            self.proxy = None
        self.router = dns.Router(cfg)
        if self.router.active:
            self.proxy = dns.Proxy(self.router, self.domain_blocklist.is_blocked_host)
            await self.proxy.start()
        self._drop_browser()
        self._tracker_at = 0.0  # the path changed: look again for blocked trackers

    async def noise_resolve(self, host: str) -> int | None:
        loop = asyncio.get_running_loop()
        use_custom = self.router.active and self.store.get("dns").get("route_noise")
        lookup = self.router.lookup if use_custom else dns.system_lookup
        try:
            return len(await loop.run_in_executor(None, lookup, host)) or None
        except (OSError, ValueError):
            return None

    async def _probe_trackers(self) -> None:
        if time.time() - self._tracker_at < trackers.RECHECK_S:
            return
        self._tracker_at = time.time()
        loop = asyncio.get_running_loop()
        self.tracker_state = await loop.run_in_executor(None, trackers.probe, self.router.lookup, self.rng)

    # loop -----------------------------------------------------------------------------------------------------
    def _pacing(self, now: dt.datetime) -> tuple[Budget, Scheduler]:
        key = (self.persona_key("RHYTHM"), tuple(self.store.get("active_hours")))
        if key != self._habits_key or self._budget is None:
            self._habits_key = key
            rhythm = DailyRhythm(self.session_habits(), tuple(self.store.get("active_hours")))
            start, _ = rhythm.window(now.date())
            spent = self.store.count_since(start.timestamp()) if now >= start else 0
            self._budget = Budget(rhythm, self.rate(), now, spent)
            self._scheduler = Scheduler(self.session_habits(), self.rng)
        return self._budget, self._scheduler

    def poke(self) -> None:
        """Settings changed: re-plan now."""
        self._habits_key = None
        self.wake.set()

    async def _sleep(self, seconds: float) -> None:
        self.next_at = time.time() + seconds
        self.wake.clear()
        try:
            await asyncio.wait_for(self.wake.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
        self.next_at = None

    def uses_firefox(self) -> bool:
        return self.store.get("browser") == "firefox"

    def _choose_module(self):
        enabled = [m for m, on in self.store.get("modules").items() if on and m in MODULES]
        if self.uses_firefox() and not self.link.connected():  # never fall back to the other browser on its own
            enabled = [m for m in enabled if m not in BROWSER_MODULES]
        ready = [self.modules[m] for m in enabled if not self.modules[m].held_back()]
        return self.rng.choice(ready) if ready else None

    async def run_forever(self) -> None:
        asyncio.get_running_loop().set_exception_handler(loop_error_handler)
        last_rotation_check = 0.0
        while True:
            try:
                if not self.store.get("running"):
                    self.state = "paused"
                    await self._sleep(3600)
                    continue
                self._setup_locale()
                await self._sync_dns()
                if time.time() - last_rotation_check > ROTATION_CHECK_S:
                    self.ensure_persona()
                    self.store.prune()
                    last_rotation_check = time.time()
                await self._probe_trackers()
                now = dt.datetime.now()
                budget, scheduler = self._pacing(now)
                budget.update(now, self.rate())
                delay, new_topic = scheduler.next_delay(budget, now, self.store.count_since(time.time() - 3600))
                if delay > 0:
                    self.state = "waiting"
                    await self._sleep(delay)
                    now = dt.datetime.now()
                    budget.update(now, self.rate())
                    if not (self.store.get("running") and budget.rhythm.in_window(now) and budget.affordable()):
                        continue
                if new_topic or not self.topic:
                    self.topic = targeting.pick_category(self.weights(), self.rng)
                module = self._choose_module()
                if module is None:
                    self.state = "no module ready"
                    await self._sleep(300)
                    continue
                await self._act(module)
                budget.spend()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the loop must survive any single failure
                log.exception("ERROR engine loop")
                self.state = "error, retrying"
                await self._sleep(60)

    async def _act(self, module) -> None:
        self.state, self.current = "acting", module.name
        browses = module.name in BROWSER_MODULES
        if browses:
            visit = [time.time(), None, self.topic, (self.store.active_persona() or {}).get("id")]
            self.visits.append(visit)
        try:
            if browses:
                if isinstance(self.browser, ExtensionBrowser) != self.uses_firefox():
                    await self._reset_browser()
                if self.browser is None and self.uses_firefox():
                    self.browser = ExtensionBrowser(self.link, self.domain_blocklist)
                elif self.browser is None:
                    self.browser = Browser(self.data_dir, self.domain_blocklist, self.locale.tag, self.locale.region,
                                           self.headless, load_images=bool(self.store.get("load_images")),
                                           proxy_port=self.proxy.port if self.proxy else None)
                self.browser.load_images = bool(self.store.get("load_images"))
                if self.uses_firefox():
                    self.browser.accept_cookies, self.browser.accepted = bool(self.store.get("accept_cookies")), 0
                await self.browser.use_persona(self.persona_key("SITES").replace(":", "-"))
            result = await asyncio.wait_for(module.run(self.topic, self.rng), ACTION_TIMEOUT_S)
            if browses:
                await self.browser.finish()
        except asyncio.TimeoutError:
            result = {"detail": f"[{self.topic}] {module.name} timed out", "success": False,
                      "meta": {"failure": f"not finished after {ACTION_TIMEOUT_S} s"}}
            await self._reset_browser()  # a page stuck mid-load must not be handed to the next action
        except Exception as e:  # noqa: BLE001
            log.warning("action %s failed: %s", module.name, e)
            result = {"detail": f"[{self.topic}] {module.name} failed: {type(e).__name__}", "success": False,
                      "meta": {"failure": type(e).__name__, "why": short(e)}}
            await self._reset_browser()
        meta = dict(result.get("meta") or {}, module=module.name)
        if browses and self.uses_firefox():
            meta["browser"] = "firefox"
            if getattr(self.browser, "accepted", 0):
                meta["banners"] = self.browser.accepted
        self.store.log(module.action_type, self.topic, result["detail"], bool(result["success"]), meta)
        print(f"STAT: action {module.name} {'ok' if result['success'] else f'fail ({reason(result)})'}", flush=True)
        self.current = None
        if browses:
            visit[1] = time.time()

    def visit_at(self, at: float) -> tuple[str | None, str | None]:
        """Topic and persona of the decoy visit under way at that moment (the fork's clock may be a little off)."""
        for start, end, topic, persona in reversed(self.visits):
            if start - 3 <= at <= (end or at) + 3:
                return topic, persona
        return None, None

    async def _reset_browser(self) -> None:
        if self.browser:
            await self.browser.close()
            self.browser = None

    async def close(self) -> None:
        if self.browser:
            await self.browser.close()
        if self.proxy:
            await self.proxy.stop()

    # what the dashboard shows ------------------------------------------------------------------------------------
    def status(self) -> dict:
        b = self._budget
        snaps = self.store.snapshots()
        cfg = self.store.get("dns")
        return {"state": self.state, "current": self.current, "topic": self.topic, "next_at": self.next_at,
                "rate": self.rate(), "budget": round(b.balance, 2) if b else None,
                "capacity": b.capacity if b else None, "persona": self.persona("WEIGHTS"),
                "holds": self.health.holds(), "firefox": self.link.status(), "locale": self.locale.tag,
                "blocklist_failed": self.query_blocklist.load_failed(self.locale.tag),
                "drift": adversarial.drift(snaps), "control": adversarial.control_divergence(snaps),
                "last_import_at": self.store.last_import_at(), "trackers": self.tracker_state,
                "dns": {"mode": cfg["mode"], "active": self.router.active,
                        "incomplete": cfg["mode"] != "system" and not self.router.active,
                        "fallback": self.router.clock() < self.router.down_until}}
