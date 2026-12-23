"""The live dashboard and its JSON API (FastAPI). The engine runs in the same event loop.

Access: every route except /health and /api/extension/* (which needs the paired extension's key) answers only a request from this machine or one carrying the gateway token
(gateway_signin.py). Standalone it listens on 127.0.0.1 only, so the dashboard is for this computer alone.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import re
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response

from . import __version__, ads, assets, custompool, dns, extension_link, importers, logexport
from .engine import Engine
from .gateway_signin import came_through_gateway
from .mapper import map_interest
from .pairings import Pairings
from .queries import CATEGORIES
from .store import (BROWSERS, ENGINES, INTENSITIES, LOG_RETENTION_CHOICES, MIN_ACTIVE_ENGINES, MODULES, THEMES, UI_LANGUAGES,
                    Store)

MAX_UPLOAD = 20 * 1024 * 1024
MAX_CUSTOM_INTERESTS, MAX_INTEREST_LENGTH = 20, 60
ISSUES_URL = "https://github.com/pereradrian/fauxx-py/issues/new"
GITHUB_BODY_LIMIT = 6000


def options() -> dict:
    dims = assets.load("persona_distribution.json")["dimensions"]
    regions = set(dims["region"])
    for tag in ("es", "fr", "ru"):
        regions |= {t["region"] for t in assets.localized("persona_templates", tag)}
    return {"categories": CATEGORIES, "ages": dims["age"], "professions": dims["profession"], "regions": sorted(regions),
            "genders": ["", "MALE", "FEMALE", "PREFER_NOT_TO_SAY"], "intensities": INTENSITIES, "modules": MODULES,
            "engines": ENGINES, "browsers": BROWSERS, "min_engines": MIN_ACTIVE_ENGINES, "locales": list(assets.LOCALES), "themes": THEMES,
            "ui_languages": UI_LANGUAGES, "retention": LOG_RETENTION_CHOICES, "doh_presets": {k: v[0] for k, v in dns.PRESETS.items()},
            "dns_modes": ["system", "doh", "plain"], "log_types": ["SEARCH_QUERY", "PAGE_VISIT", "COOKIE_HARVEST",
                                                                  "DNS_LOOKUP", "PERSONA_ROTATE"]}


def create_app(data_dir: Path, headless: bool = True, start_engine: bool = True) -> FastAPI:
    data_dir = Path(data_dir)
    store = Store(data_dir / "fauxx.db")
    engine = Engine(store, data_dir, headless=headless)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(engine.run_forever()) if start_engine else None
        yield
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await engine.close()

    app = FastAPI(title="fauxx-py", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine, app.state.store = engine, store
    forks = Pairings(store, "ad_forks", "ads-")  # the Firefoxes whose AdNauseam fork reports ads
    forks.adopt(store.get("ads_key"), store.get("ads_seen"), store.get("ads_version"))

    @app.middleware("http")
    async def gateway_only(request: Request, call_next):
        # /health (status and version only) stays open: the liveness control a proxy or a neighbour container uses.
        # /api/extension/* is called by the extension, which has no gateway session: the pairing key protects it.
        if request.url.path.startswith("/api/extension/"):
            sent = request.headers.get("authorization", "")
            ads_route = request.url.path == "/api/extension/ads"  # the AdNauseam fork has a key of its own, good only here
            request.state.pairing = (forks if ads_route else engine.link.pairings).find(sent)
            if request.state.pairing is None:
                return JSONResponse({"detail": "not paired"}, status_code=401)
        elif request.url.path != "/health" and not came_through_gateway(request.headers,
                                                                       request.client.host if request.client else ""):
            return JSONResponse({"detail": "open the dashboard on this machine, or through a proxy that sends the gateway token"},
                                status_code=403)
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.get("/", response_class=HTMLResponse)
    def dashboard():
        return (Path(__file__).parent / "dashboard.html").read_text(encoding="utf-8")

    fork_file = data_dir / "adnauseam-fauxx.xpi"  # too big and under another license to ship here: the owner drops it in

    def fork_status(now: float) -> dict:
        """The fork calls every 5 minutes while Firefox is open, so a call after pairing means it is installed."""
        firefoxes = [{**f, "connected": bool(f["seen"] and now - f["seen"] < ads.QUIET)} for f in forks.list()]
        return {"paired": bool(firefoxes), "installed": any(f["seen"] for f in firefoxes),
                "connected": any(f["connected"] for f in firefoxes), "latest": ads.fork_version(fork_file), "firefoxes": firefoxes}

    @app.get("/api/status")
    def status():
        now = time.time()
        midnight = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
        weights = engine.weights()
        base = engine_baseline()
        return {"version": __version__, "engine": engine.status(), "settings": store.settings(),
                "imported": store.imported(), "hour": store.summary(now - 3600), "today": store.summary(midnight),
                "week": store.count_since(now - 7 * 86400),
                "weights": dict(sorted(weights.items(), key=lambda kv: -kv[1])), "baseline": base,
                "fork": fork_status(now)}

    def engine_baseline() -> dict:
        from . import targeting
        return targeting.baseline()

    @app.get("/api/actions")
    def actions(limit: int = 50, type: str | None = None, category: str | None = None, ok: str | None = None):
        success = None if ok in (None, "") else ok in ("1", "true", "ok")
        return store.recent(max(1, min(limit, 1000)), type or None, category or None, success)

    @app.get("/api/log/export")
    def export(scrub: bool = True, limit: int = 1000, target: str = "text"):
        rows = store.recent(max(1, min(limit, 5000)))
        text = logexport.render(rows, scrub, __version__)
        if target == "github":
            body = "```\n" + text[:GITHUB_BODY_LIMIT] + "\n```" if len(text) <= GITHUB_BODY_LIMIT else ""
            from urllib.parse import quote
            return {"url": f"{ISSUES_URL}?title={quote('Bug report')}&body={quote(body)}", "embedded": bool(body), "text": text}
        return PlainTextResponse(text, headers={"Content-Disposition": 'attachment; filename="fauxx-log.txt"'})

    @app.get("/api/options")
    def get_options():
        return options()

    @app.get("/api/labels")
    def labels():
        return assets.load("labels.json")

    @app.post("/api/settings")
    async def post_settings(request: Request):
        body = await request.json()
        opts = options()
        if "running" in body:
            store.set("running", bool(body["running"]))
        if "intensity" in body:
            if body["intensity"] not in INTENSITIES:
                raise HTTPException(400, "unknown intensity")
            store.set("intensity", body["intensity"])
        if "active_hours" in body:
            start, end = (int(x) for x in body["active_hours"])
            if not (0 <= start <= 23 and 1 <= end <= 24 and start != end):
                raise HTTPException(400, "active hours must be two different hours, 0-24")
            store.set("active_hours", [start, end])
        for key, allowed in (("locale", opts["locales"]), ("ui_language", opts["ui_languages"]), ("theme", opts["themes"])):
            if key in body:
                if body[key] not in allowed:
                    raise HTTPException(400, f"unknown {key}")
                store.set(key, body[key])
        if "log_retention_days" in body:
            if int(body["log_retention_days"]) not in LOG_RETENTION_CHOICES:
                raise HTTPException(400, "unsupported retention")
            store.set("log_retention_days", int(body["log_retention_days"]))
        for key in ("load_images", "accept_cookies", "adversarial", "consented", "onboarded"):
            if key in body:
                store.set(key, bool(body[key]))
        if "browser" in body:
            if body["browser"] not in BROWSERS:
                raise HTTPException(400, "unknown browser")
            store.set("browser", body["browser"])
        for key, names in (("modules", MODULES), ("engines", ENGINES), ("layers", ["self_report", "ad_import", "personas"])):
            if key in body:
                current = store.get(key)
                current.update({k: bool(v) for k, v in body[key].items() if k in names})
                if key == "engines" and sum(current.values()) < MIN_ACTIVE_ENGINES:
                    raise HTTPException(400, f"at least {MIN_ACTIVE_ENGINES} search engines stay active: each persona has a "
                                             "usual engine but sometimes searches elsewhere")
                store.set(key, current)
        if "dns" in body:
            store.set("dns", validated_dns(body["dns"], store.get("dns")))
        engine.poke()
        return store.settings()

    def validated_dns(new: dict, old: dict) -> dict:
        cfg = dict(old)
        for key in ("mode", "doh_provider", "doh_url", "doh_ip", "plain_server"):
            if key in new:
                cfg[key] = str(new[key]).strip()
        for key in ("skip_cert_check", "route_noise", "strict"):
            if key in new:
                cfg[key] = bool(new[key])
        if cfg["mode"] not in ("system", "doh", "plain"):
            raise HTTPException(400, "unknown DNS mode")
        if cfg["doh_provider"] != "custom" and cfg["doh_provider"] not in dns.PRESETS:
            raise HTTPException(400, "unknown DNS provider")
        if cfg["doh_ip"] and dns._parse_ip(cfg["doh_ip"]) is None:
            raise HTTPException(400, "the server IP is not an IP address")
        if cfg["mode"] == "doh" and cfg["doh_provider"] == "custom" and not dns.valid_doh_url(cfg["doh_url"], cfg["doh_ip"]):
            raise HTTPException(400, "use https://, or http:// for a resolver on your private network")
        if cfg["mode"] == "plain" and dns.parse_plain_server(cfg["plain_server"]) is None:
            raise HTTPException(400, "use an IP address, optionally with :port")
        return cfg

    @app.post("/api/profile")
    async def post_profile(request: Request):
        body = await request.json()
        opts = options()
        custom = [str(t).strip()[:MAX_INTEREST_LENGTH] for t in body.get("custom_interests", []) if str(t).strip()]
        profile = {"age_range": body.get("age_range") or None, "profession": body.get("profession") or None,
                   "region": body.get("region") or None, "gender": body.get("gender") or None,
                   "interests": [c for c in body.get("interests", []) if c in opts["categories"]],
                   "custom_interests": list(dict.fromkeys(custom))[:MAX_CUSTOM_INTERESTS]}
        for key, allowed in (("age_range", opts["ages"]), ("profession", opts["professions"]), ("region", opts["regions"]),
                             ("gender", opts["genders"])):
            if profile[key] and profile[key] not in allowed:
                raise HTTPException(400, f"unknown {key}")
        if any(engine.query_blocklist.is_blocked_any_locale(t) for t in profile["custom_interests"]):
            raise HTTPException(400, "one of the interests is on the safety blocklist")
        store.set("profile", profile)
        engine.poke()
        return profile

    @app.delete("/api/profile")
    def delete_profile():
        store.set("profile", None)
        engine.poke()
        return {"ok": True}

    @app.post("/api/interests/preview")
    async def preview_interests(request: Request):
        texts = (await request.json()).get("interests", [])[:MAX_CUSTOM_INTERESTS]
        return [m.__dict__ for m in map(map_interest, texts)]

    @app.post("/api/import/text")
    async def import_text(request: Request):
        body = await request.json()
        cats = importers.from_text(body.get("text", ""))
        if not cats:
            raise HTTPException(400, "No line matched a category; nothing was saved.")
        store.add_snapshot("google", "CONTROL" if body.get("control") else "POISONED", cats)
        engine.poke()
        return {"platform": "google", "categories": cats, "control": bool(body.get("control"))}

    @app.post("/api/import/file")
    async def import_file(request: Request, name: str = "export.json", control: bool = False):
        body = await request.body()
        if len(body) > MAX_UPLOAD:
            raise HTTPException(413, "file too large")
        try:
            platform, cats = importers.from_file(name, body)
        except (ValueError, KeyError) as e:
            raise HTTPException(400, str(e)) from None
        store.add_snapshot(platform, "CONTROL" if control else "POISONED", cats)
        engine.poke()
        return {"platform": platform, "categories": cats, "control": control}

    @app.delete("/api/import")
    def delete_import():
        store.clear_snapshots()
        engine.poke()
        return {"ok": True}

    @app.post("/api/custom-pool/{kind}")
    async def add_custom(kind: str, request: Request):
        if kind not in ("searches", "sites"):
            raise HTTPException(404, "unknown pool")
        pool = store.get("custom_pool")
        text = (await request.json()).get("text", "")
        if kind == "searches":
            validate = lambda raw: custompool.validate_query(raw, engine.query_blocklist.is_blocked_any_locale)  # noqa: E731
        else:
            validate = lambda raw: custompool.validate_url(raw, engine.domain_blocklist.is_url_blocked)  # noqa: E731
        pool[kind], results = custompool.add_lines(pool[kind], text, validate)
        store.set("custom_pool", pool)
        engine.poke()
        return {"results": results, "pool": pool}

    @app.delete("/api/custom-pool/{kind}")
    async def delete_custom(kind: str, value: str | None = None):
        if kind not in ("searches", "sites"):
            raise HTTPException(404, "unknown pool")
        pool = store.get("custom_pool")
        pool[kind] = [e for e in pool[kind] if e != value] if value is not None else []
        store.set("custom_pool", pool)
        return pool

    # the Firefox extension: download and pairing (dashboard side) ------------------------------------------------
    @app.get("/api/firefox/extension.xpi")
    def firefox_extension():
        name = f"fauxx-py-firefox-{extension_link.manifest()['version']}.xpi"
        # an attachment of a neutral type: Firefox saves it instead of trying to install it from the page
        return Response(extension_link.package(), media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    @app.post("/api/firefox/pairing")
    async def pair_firefox():
        key = engine.link.pair()
        store.set("browser", "firefox")
        engine.poke()
        return {"key": key, "id": engine.link.pairings.find(f"Bearer {key}")}

    @app.delete("/api/firefox/pairing")
    async def unpair_firefox(id: str | None = None):
        engine.link.unpair(id)
        if not engine.link.paired():
            store.set("browser", "builtin")
        engine.poke()
        return {"ok": True}

    # the Firefox extension: what the paired extension itself calls (key checked in the middleware) ----------------
    async def extension_body(request: Request) -> dict:
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("client"), str) or not 8 <= len(body["client"]) <= 64:
            raise HTTPException(400, "bad request")
        try:
            engine.link.touch(request.state.pairing, body["client"], str(body.get("version") or "")[:20] or None)
        except extension_link.OtherFirefox:
            raise HTTPException(409, "another Firefox is using this pairing") from None
        return body

    @app.post("/api/extension/next")
    async def extension_next(request: Request):
        await extension_body(request)
        return {"command": await engine.link.next_command(request.state.pairing)}

    @app.post("/api/extension/result")
    async def extension_result(request: Request):
        body = await extension_body(request)
        value = body.get("result")
        return {"ok": isinstance(value, dict) and engine.link.result(request.state.pairing, body.get("id"), value)}

    @app.post("/api/extension/check")
    async def extension_check(request: Request):
        body = await extension_body(request)
        return {"blocked": engine.domain_blocklist.is_url_blocked(str(body.get("url") or ""))}

    # the ads the user is shown, reported by the AdNauseam fork (ads.py) --------------------------------------------

    @app.post("/api/extension/ads")
    async def report_ads(request: Request):
        body = await request.json()
        batch = body.get("ads") if isinstance(body, dict) else None
        if not isinstance(batch, list) or len(batch) > ads.MAX_BATCH:
            raise HTTPException(400, "bad request")
        now = time.time()
        good = await asyncio.to_thread(lambda: [ad for ad in (ads.clean(raw, now) for raw in batch) if ad])
        for ad in good:
            if ad["series"] == "decoys":
                ad["page_topic"], ad["persona"] = engine.visit_at(ad["at"])
        store.add_ads(good)
        version = str(body.get("version") or "")
        forks.mark(request.state.pairing, version if re.fullmatch(r"[0-9.]{1,20}", version) else None)
        return {"stored": len(good)}

    @app.get("/api/ads")
    def recent_ads(limit: int = 50, series: str = "user"):
        return store.ads(limit=max(1, min(limit, 1000)), series=series)

    @app.get("/api/ads/stats")
    def ad_stats(days: int = 30, series: str = "user"):
        return ads.stats(store, max(1, min(days, 365)), series=series)

    @app.get("/api/ads/compare")
    def compare_ads(days: int = 30):
        return ads.compare(store, max(1, min(days, 365)))

    @app.post("/api/ads/pairing")
    def pair_ads():
        key = forks.add()
        return {"key": key, "id": forks.find(f"Bearer {key}")}

    @app.delete("/api/ads/pairing")
    def unpair_ads(id: str | None = None):
        forks.remove(id)
        return {"ok": True}

    @app.get("/api/ads/extension.xpi")
    def fork_download():
        if not fork_file.is_file():
            raise HTTPException(404, "the extension file has not been added to the data folder")
        return FileResponse(fork_file, media_type="application/octet-stream", filename=fork_file.name)

    @app.post("/api/persona/rotate")
    def rotate():
        engine.ensure_persona(force=True)
        engine.poke()
        return engine.persona()

    @app.delete("/api/data")
    def clear_all():
        store.clear_all_data()
        engine.topic = None
        engine.poke()
        return {"ok": True}

    return app
