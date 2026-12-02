"""The engine loop (Fauxx PoisonEngine): pick a topic from the targeting weights, pick an enabled module, act, log,
pay for the action from the budget, and wait as the session scheduler says."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import random
import time
from pathlib import Path

from . import assets, personas, targeting
from .blocklist import DomainBlocklist, QueryBlocklist
from .browser import Browser
from .crawl import CrawlList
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
        self.browser: Browser | None = None
        self._locale_tag = None
        self._budget: Budget | None = None
        self._scheduler: Scheduler | None = None
        self._habits_key = None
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
        if self.browser:
            asyncio.get_event_loop().create_task(self.browser.close())
            self.browser = None

    def rate(self) -> int:
        return INTENSITIES.get(self.store.get("intensity"), 60)

    def persona(self) -> dict | None:
        return self.store.active_persona() if self.store.get("layers").get("personas", True) else None

    def persona_key(self) -> str:
        p = self.persona()
        return p["id"] if p else f"install:{self.store.install_seed()}"

    def persona_interests(self) -> list[str]:
        p = self.persona()
        return p["interests"] if p else []

    def search_habits(self, allowed: list[str]) -> personas.SearchHabits:
        return personas.SearchHabits.derive(self.persona_key(), self.locale.tag, allowed)

    def session_habits(self) -> personas.SessionHabits:
        return personas.SessionHabits.derive(self.persona_key())

    async def browse_on(self, page, rng, deadline) -> int:
        return await pages.browse_on(self, page, rng, deadline)

    def weights(self) -> dict[str, float]:
        layers = self.store.get("layers")
        imported = sorted({c for cats in (self.store.get("imported") or {}).values() for c in cats})
        return targeting.weights(self.store.get("profile"), imported, self.persona_interests(), layers)

    # personas -------------------------------------------------------------------------------------------------
    def ensure_persona(self, force: bool = False) -> None:
        if not self.store.get("layers").get("personas", True):
            return
        current = self.store.active_persona()
        if current and not force and current["expires_at"] > time.time():
            return
        layers = dict(self.store.get("layers"), personas=False)
        base = targeting.weights(self.store.get("profile"), sorted({c for v in (self.store.get("imported") or {}).values()
                                                                    for c in v}), None, layers)
        recent = [p["archetype"] + p["age_range"] + p["profession"] for p in self.store.recent_personas()]
        p = personas.generate(self.locale.tag, self.rng, base, self.store.get("profile"), recent=recent)
        self.store.activate_persona(p.to_dict())
        self.store.log("PERSONA_ROTATE", None, f"New persona: {p.archetype}, {p.age_range}, {p.profession}, "
                       f"{p.region}; interests {', '.join(p.interests)}", True)

    # loop -----------------------------------------------------------------------------------------------------
    def _pacing(self, now: dt.datetime) -> tuple[Budget, Scheduler]:
        key = (self.persona_key(), tuple(self.store.get("active_hours")))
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

    def _choose_module(self):
        enabled = [m for m, on in self.store.get("modules").items() if on and m in MODULES]
        ready = [self.modules[m] for m in enabled if not self.modules[m].held_back()]
        return self.rng.choice(ready) if ready else None

    async def run_forever(self) -> None:
        last_rotation_check = 0.0
        while True:
            try:
                if not self.store.get("running"):
                    self.state = "paused"
                    await self._sleep(3600)
                    continue
                self._setup_locale()
                if time.time() - last_rotation_check > ROTATION_CHECK_S:
                    self.ensure_persona()
                    self.store.prune()
                    last_rotation_check = time.time()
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
        try:
            if module.name in BROWSER_MODULES:
                if self.browser is None:
                    self.browser = Browser(self.data_dir, self.domain_blocklist, self.locale.tag, self.locale.region,
                                           self.headless)
                await self.browser.use_persona(self.persona_key().replace(":", "-"))
            result = await asyncio.wait_for(module.run(self.topic, self.rng), ACTION_TIMEOUT_S)
        except asyncio.TimeoutError:
            result = {"detail": f"[{self.topic}] {module.name} timed out", "success": False}
        except Exception as e:  # noqa: BLE001
            log.warning("action %s failed: %s", module.name, e)
            result = {"detail": f"[{self.topic}] {module.name} failed: {type(e).__name__}", "success": False}
            if self.browser:
                await self.browser.close()
                self.browser = None
        meta = dict(result.get("meta") or {}, module=module.name)
        self.store.log(module.action_type, self.topic, result["detail"], bool(result["success"]), meta)
        print(f"STAT: action {module.name} {'ok' if result['success'] else 'fail'}", flush=True)
        self.current = None

    async def close(self) -> None:
        if self.browser:
            await self.browser.close()

    def status(self) -> dict:
        b = self._budget
        return {"state": self.state, "current": self.current, "topic": self.topic, "next_at": self.next_at,
                "rate": self.rate(), "budget": round(b.balance, 2) if b else None,
                "capacity": b.capacity if b else None, "persona": self.persona(),
                "holds": self.health.holds(), "locale": self.locale.tag,
                "blocklist_failed": self.query_blocklist.load_failed(self.locale.tag)}
