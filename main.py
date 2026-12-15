from __future__ import annotations

import asyncio
import importlib
import inspect
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from supabase import create_client

from core.cache import SafeCache
from core.config import settings
from core.context import KernelContext
from core.database import db_session_factory, dispose_db, init_db, ping_db
from core.event_bus import EventBus
from core.hooks import HookPipeline
from core.logger import get_logger
from core.permissions import PermissionRegistry
from core.performance import RequestPerformance, request_performance
from core.registry import PluginRegistry
from core.scheduler import KernelScheduler
from core.storage import MEDIA_DIRECTORY, StorageService
from core.ws_manager import ConnectionManager

logger = get_logger(__name__)
BASE_DIR = Path(__file__).resolve().parent
PLUGIN_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PLUGIN_FAILURE_MESSAGE = (
    "Модуль временно недоступен. Остальные функции работают штатно."
)
SYSTEM_STATUS_CHECK_TIMEOUT = 3.0


def _plugin_title(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").capitalize()


def _plugin_from_path(path: str) -> str:
    parts = path.strip("/").split("/")
    if len(parts) >= 2 and parts[0] == "api" and parts[1] not in {"system", "health"}:
        return parts[1]
    return "core"


def _error_message(error: Exception) -> str:
    message = str(error).strip()
    return message[:500] if message else error.__class__.__name__


async def _discover_plugins(
    app: FastAPI,
    kernel: KernelContext,
) -> None:
    plugins_dir = BASE_DIR / "plugins"
    for package_dir in sorted(plugins_dir.iterdir()):
        if not package_dir.is_dir() or package_dir.name.startswith("_"):
            continue
        name = package_dir.name
        title = _plugin_title(name)
        try:
            if not PLUGIN_NAME_PATTERN.fullmatch(name):
                raise ValueError("Имя пакета плагина должно быть корректным Python-идентификатором.")
            if (package_dir / "plugin.py").is_file():
                module_name = f"plugins.{name}.plugin"
            elif (package_dir / "router.py").is_file():
                module_name = f"plugins.{name}.router"
            else:
                raise ImportError("В пакете не найден plugin.py или router.py.")
            module = importlib.import_module(module_name)
            router = getattr(module, "router", None)
            from fastapi import APIRouter

            if not isinstance(router, APIRouter):
                raise TypeError("Плагин должен экспортировать fastapi.APIRouter с именем router.")
            module_title = getattr(module, "title", title)
            if not isinstance(module_title, str) or not module_title.strip():
                raise TypeError("Название плагина title должно быть непустой строкой.")
            title = module_title
            await kernel.registry.register(name, title=title)
            setup = getattr(module, "setup", None)
            if setup is not None:
                if not callable(setup):
                    raise TypeError("Атрибут setup плагина должен быть вызываемым.")
                signature = inspect.signature(setup)
                positional_parameters = [
                    parameter
                    for parameter in signature.parameters.values()
                    if parameter.kind
                    in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                ]
                accepts_variadic = any(
                    parameter.kind is inspect.Parameter.VAR_POSITIONAL
                    for parameter in signature.parameters.values()
                )
                if accepts_variadic or len(positional_parameters) >= 4:
                    result = setup(
                        app,
                        kernel.event_bus,
                        kernel.cache,
                        kernel.registry,
                    )
                else:
                    result = setup(app, kernel)
                if inspect.isawaitable(result):
                    await result
            app.include_router(router, prefix=f"/api/{name}")
            logger.info("Plugin loaded", extra={"module_context": name})
        except Exception as exc:
            logger.exception("Plugin failed to load", extra={"module_context": name})
            await kernel.registry.register(
                name,
                title=title,
                status="offline",
                error_message=_error_message(exc),
            )
            await kernel.registry.record_error(
                name,
                _error_message(exc),
                title=title,
                offline=True,
            )


async def _initialize_supabase(app: FastAPI) -> None:
    if not settings.supabase_url or not settings.supabase_key:
        app.state.supabase = None
        app.state.supabase_api_status = "local_fallback"
        logger.info("Supabase credentials not configured; using local fallback")
        return
    try:
        app.state.supabase = create_client(
            settings.supabase_url,
            settings.supabase_key.get_secret_value(),
        )
        app.state.supabase_api_status = "configured"
    except Exception:
        app.state.supabase = None
        app.state.supabase_api_status = "error"
        logger.exception("Supabase client initialization failed; using local fallback")


async def _ping_supabase_api(app: FastAPI) -> dict[str, str]:
    if settings.supabase_url is None or settings.supabase_key is None:
        return {"status": "local_fallback"}
    if app.state.supabase is None:
        return {"status": "error"}
    try:
        async with asyncio.timeout(4.0):
            import httpx

            async with httpx.AsyncClient(timeout=4.0) as http_client:
                response = await http_client.get(
                    f"{settings.supabase_url.rstrip('/')}/rest/v1/",
                    headers={
                        "apikey": settings.supabase_key.get_secret_value(),
                        "Authorization": (
                            f"Bearer {settings.supabase_key.get_secret_value()}"
                        ),
                    },
                )
                response.raise_for_status()
        return {"status": "awake"}
    except Exception as exc:
        logger.warning(
            "Supabase API ping failed: %s",
            _error_message(exc),
            extra={"module_context": "supabase"},
        )
        return {"status": "error"}


async def _safe_database_status() -> tuple[dict[str, str | float], bool]:
    try:
        async with asyncio.timeout(SYSTEM_STATUS_CHECK_TIMEOUT):
            status = await ping_db()
        return status, status.get("status") == "awake"
    except Exception as exc:
        logger.warning(
            "System status database probe failed: %s",
            _error_message(exc),
            extra={"module_context": "database"},
        )
        return {"status": "error", "backend": "unknown", "latency_ms": 0.0}, False


async def _safe_cache_status(cache: SafeCache) -> tuple[dict[str, str | bool], bool]:
    try:
        async with asyncio.timeout(SYSTEM_STATUS_CHECK_TIMEOUT):
            status = await cache.ping()
        is_online = (
            status.get("status") == "online"
            and status.get("redis_active") is True
        )
        return status, is_online
    except Exception as exc:
        logger.warning(
            "System status Redis probe failed: %s",
            _error_message(exc),
            extra={"module_context": "redis"},
        )
        return {"status": "error", "redis_active": False}, False


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.started_at = time.monotonic()
    app.state.cache = SafeCache(
        settings.redis_url.get_secret_value() if settings.redis_url else None,
        namespace=settings.env,
    )
    app.state.registry = PluginRegistry()
    app.state.event_bus = EventBus(app.state.registry)
    app.state.ws_manager = ConnectionManager()
    app.state.hooks = HookPipeline(app.state.registry)
    app.state.scheduler = KernelScheduler(app.state.registry)
    app.state.permissions = PermissionRegistry()
    try:
        await app.state.cache.start()
        database_status = await init_db()
        app.state.database_status = database_status["status"]
        app.state.database_backend = database_status["backend"]
        await _initialize_supabase(app)
        app.state.storage = StorageService(client=app.state.supabase)
        await app.state.storage.start()
        app.state.storage_status = app.state.storage.initial_status
        app.state.kernel = KernelContext(
            event_bus=app.state.event_bus,
            hooks=app.state.hooks,
            cache=app.state.cache,
            ws_manager=app.state.ws_manager,
            registry=app.state.registry,
            scheduler=app.state.scheduler,
            permissions=app.state.permissions,
            settings=settings,
            db_session_factory=db_session_factory,
            storage=app.state.storage,
        )
        await _discover_plugins(app, app.state.kernel)
        await app.state.scheduler.start()
        yield
    finally:
        await app.state.scheduler.stop()
        await app.state.cache.close()
        await dispose_db()


app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)

@app.api_route("/ping", methods=["GET", "HEAD"], include_in_schema=False)
async def ping():
    return {"ok": True}
@app.middleware("http")
async def server_timing_middleware(request: Request, call_next):
    metrics = RequestPerformance()
    context_token = request_performance.set(metrics)
    started_at = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        total_seconds = time.perf_counter() - started_at
        request_performance.reset(context_token)

    total_ms = total_seconds * 1000
    database_ms = metrics.database_seconds * 1000
    redis_ms = metrics.redis_seconds * 1000
    response.headers["Server-Timing"] = (
        f'db;dur={database_ms:.2f};desc="queries={metrics.query_count}", '
        f"redis;dur={redis_ms:.2f}, total;dur={total_ms:.2f}"
    )
    if metrics.query_count > 5 or total_ms > 1000:
        logger.warning(
            "Slow HTTP request %s %s: %s SQL queries, db=%.2fms redis=%.2fms total=%.2fms",
            request.method,
            request.url.path,
            metrics.query_count,
            database_ms,
            redis_ms,
            total_ms,
            extra={"module_context": "performance"},
        )
    return response


app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
app.mount(
    "/media",
    StaticFiles(directory=MEDIA_DIRECTORY, check_dir=False),
    name="media",
)
templates = Jinja2Templates(directory=BASE_DIR / "templates")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    plugin_name = _plugin_from_path(request.url.path)
    registry: PluginRegistry | None = getattr(request.app.state, "registry", None)
    title = _plugin_title(plugin_name)
    if registry is not None:
        info = await registry.get(plugin_name)
        if info is not None:
            title = info.title
        if plugin_name != "core":
            await registry.record_error(
                plugin_name,
                "Внутренняя ошибка модуля.",
                title=title,
            )
    logger.error(
        "Unhandled request exception for %s %s",
        request.method,
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
        extra={"module_context": plugin_name},
    )
    return JSONResponse(
        status_code=503,
        content={
            "ok": False,
            "plugin": plugin_name,
            "title": title,
            "message": PLUGIN_FAILURE_MESSAGE,
        },
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(
    _request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    del _request
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=exc.headers,
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    del _request
    return JSONResponse(
        status_code=422,
        content={"detail": exc.errors()},
    )


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "index.html", {"app_name": settings.app_name})


@app.get("/api/system/status")
async def system_status(request: Request) -> dict[str, Any]:
    database_result, cache_result = await asyncio.gather(
        _safe_database_status(),
        _safe_cache_status(request.app.state.cache),
    )
    database_details, database_ok = database_result
    cache_details, redis_ok = cache_result
    request.app.state.database_status = database_details["status"]
    plugins = await request.app.state.registry.snapshot()
    for plugin_name, plugin_info in plugins.items():
        static_dir = BASE_DIR / "plugins" / plugin_name / "static"
        assets = {}
        for asset_type, asset_names in (
            ("js", ("plugin.js", "auth.js")),
            ("css", ("plugin.css", "auth.css")),
        ):
            for asset_name in asset_names:
                if (static_dir / asset_name).is_file():
                    assets[asset_type] = f"/plugins/{plugin_name}/assets/{asset_name}"
                    break
        plugin_info["assets"] = assets
    return {
        "status": "ok",
        "db": database_ok,
        "redis": redis_ok,
        "app_name": settings.app_name,
        "app_version": settings.app_version,
        "env": settings.env,
        "uptime_seconds": round(time.monotonic() - request.app.state.started_at, 2),
        "cache": cache_details,
        "database": database_details["status"],
        "database_backend": database_details["backend"],
        "storage": request.app.state.storage_status,
        "supabase_api": request.app.state.supabase_api_status,
        "plugins": plugins,
    }


@app.get("/plugins/{plugin_name}/assets/{asset_name}")
async def plugin_asset(
    plugin_name: str,
    asset_name: str,
    request: Request,
) -> FileResponse:
    if not PLUGIN_NAME_PATTERN.fullmatch(plugin_name):
        raise HTTPException(status_code=404, detail="Asset not found")
    if asset_name not in {"plugin.js", "plugin.css", "auth.js", "auth.css"}:
        raise HTTPException(status_code=404, detail="Asset not found")
    if await request.app.state.registry.get(plugin_name) is None:
        raise HTTPException(status_code=404, detail="Asset not found")
    static_dir = (BASE_DIR / "plugins" / plugin_name / "static").resolve()
    asset_path = (static_dir / asset_name).resolve()
    if not asset_path.is_relative_to(static_dir) or not asset_path.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    return FileResponse(asset_path)


@app.get("/health")
async def health(request: Request) -> dict[str, Any]:
    cache_status = await request.app.state.cache.ping()
    database_status, storage_status, supabase_api_status = await asyncio.gather(
        ping_db(),
        request.app.state.storage.ping_storage(),
        _ping_supabase_api(request.app),
    )
    request.app.state.database_status = database_status["status"]
    request.app.state.storage_status = storage_status["status"]
    request.app.state.supabase_api_status = supabase_api_status["status"]
    return {
        "status": "ok",
        "app_version": settings.app_version,
        "nodes": {
            "cache": cache_status,
            "database": database_status,
            "storage": storage_status,
            "supabase_api": supabase_api_status,
        },
    }
