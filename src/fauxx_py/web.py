"""The live dashboard and its JSON API (FastAPI). The engine runs in the same event loop.

Access: every route answers only a request from this machine or one carrying the gateway token (gateway_signin.py,
the home framework's rule). Standalone it listens on 127.0.0.1 only, so the dashboard is for this computer alone.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from . import __version__, assets, importers
from .engine import Engine
from .gateway_signin import came_through_gateway
from .queries import CATEGORIES
from .store import INTENSITIES, MODULES, Store

MAX_UPLOAD = 20 * 1024 * 1024


def options() -> dict:
    dims = assets.load("persona_distribution.json")["dimensions"]
    regions = set(dims["region"])
    for tag in ("es", "fr", "ru"):
        regions |= {t["region"] for t in assets.localized("persona_templates", tag)}
    return {"categories": CATEGORIES, "ages": dims["age"], "professions": dims["profession"], "regions": sorted(regions),
            "genders": ["", "MALE", "FEMALE", "OTHER"], "intensities": INTENSITIES, "modules": MODULES,
            "engines": ["google", "bing", "duckduckgo", "yahoo", "yandex"], "locales": list(assets.LOCALES)}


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

    @app.middleware("http")
    async def gateway_only(request: Request, call_next):
        # /health (status and version only) stays open: the framework's liveness control from neighbour containers.
        if request.url.path != "/health" and not came_through_gateway(request.headers,
                                                                       request.client.host if request.client else ""):
            return JSONResponse({"detail": "open the dashboard on this machine, or through a proxy that sends the gateway token"}, status_code=403)
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.get("/", response_class=HTMLResponse)
    def dashboard():
        return (Path(__file__).parent / "dashboard.html").read_text(encoding="utf-8")

    @app.get("/api/status")
    def status():
        now = time.time()
        midnight = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
        weights = engine.weights()
        return {"version": __version__, "engine": engine.status(), "settings": store.settings(),
                "hour": store.summary(now - 3600), "today": store.summary(midnight), "week": store.count_since(now - 7 * 86400),
                "weights": dict(sorted(weights.items(), key=lambda kv: -kv[1]))}

    @app.get("/api/actions")
    def actions(limit: int = 50):
        return store.recent(max(1, min(limit, 500)))

    @app.get("/api/options")
    def get_options():
        return options()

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
        if "locale" in body:
            if body["locale"] not in opts["locales"]:
                raise HTTPException(400, "unknown language")
            store.set("locale", body["locale"])
        for key, names in (("modules", MODULES), ("engines", opts["engines"]), ("layers", ["self_report", "ad_import", "personas"])):
            if key in body:
                current = store.get(key)
                current.update({k: bool(v) for k, v in body[key].items() if k in names})
                store.set(key, current)
        engine.poke()
        return store.settings()

    @app.post("/api/profile")
    async def post_profile(request: Request):
        body = await request.json()
        opts = options()
        profile = {"age_range": body.get("age_range") or None, "profession": body.get("profession") or None,
                   "region": body.get("region") or None, "gender": body.get("gender") or None,
                   "interests": [c for c in body.get("interests", []) if c in opts["categories"]]}
        for key, allowed in (("age_range", opts["ages"]), ("profession", opts["professions"]), ("region", opts["regions"])):
            if profile[key] and profile[key] not in allowed:
                raise HTTPException(400, f"unknown {key}")
        store.set("profile", profile)
        engine.poke()
        return profile

    @app.delete("/api/profile")
    def delete_profile():
        store.set("profile", None)
        engine.poke()
        return {"ok": True}

    @app.post("/api/import/text")
    async def import_text(request: Request):
        cats = importers.from_text((await request.json()).get("text", ""))
        if not cats:
            raise HTTPException(400, "No line matched a category; nothing was saved.")
        imported = store.get("imported") or {}
        imported["google"] = cats
        store.set("imported", imported)
        engine.poke()
        return {"platform": "google", "categories": cats}

    @app.post("/api/import/file")
    async def import_file(request: Request, name: str = "export.json"):
        body = await request.body()
        if len(body) > MAX_UPLOAD:
            raise HTTPException(413, "file too large")
        try:
            platform, cats = importers.from_file(name, body)
        except (ValueError, KeyError) as e:
            raise HTTPException(400, str(e)) from None
        imported = store.get("imported") or {}
        imported[platform] = cats
        store.set("imported", imported)
        engine.poke()
        return {"platform": platform, "categories": cats}

    @app.delete("/api/import")
    def delete_import():
        store.set("imported", {})
        engine.poke()
        return {"ok": True}

    @app.post("/api/persona/rotate")
    def rotate():
        engine.ensure_persona(force=True)
        engine.poke()
        return engine.persona()

    return app
