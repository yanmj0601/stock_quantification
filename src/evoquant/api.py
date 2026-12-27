from __future__ import annotations
import logging
import os
import threading
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from evoquant import __version__
from evoquant.domain import Market
from evoquant.services.auth import register_auth
from evoquant.services.auto_sync import AutoBarSyncService
from evoquant.services.daily_maintenance import tick
from evoquant.services.scheduler import nas_owns_scheduler, pool_maintenance_enabled
from evoquant.storage import PostgreSQLStore
from evoquant.routes.dependencies import ProviderFactory, _store, _provider_factory, _default_provider_factory
from evoquant.routes import market_data, tasks, research, paper

ADMIN_CONSOLE_ORIGINS = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:4173",
    "http://localhost:4173",
    "http://127.0.0.1:57818",
    "http://localhost:57818",
)

LOGGER = logging.getLogger(__name__)


def create_app(
    store: PostgreSQLStore | None = None,
    provider_factory: ProviderFactory | None = None,
    enable_auto_scheduler: bool = False,
) -> FastAPI:
    app = FastAPI(title="EvoQuant API", version=__version__)
    app.state.store = store
    app.state.store_lock = threading.Lock()
    app.state.provider_factory = provider_factory or (lambda market: _default_provider_factory(market, _store(app)))
    app.state.auto_scheduler_stop = threading.Event()
    app.state.paper_wake = threading.Event()
    # 共享数据库的角色仅由 NAS 部署环境授予，普通启动甚至显式启用旧开关也不接管调度。
    app.state.scheduler_owner = 'nas' if enable_auto_scheduler and nas_owns_scheduler() else None
    if app.state.scheduler_owner:
        _register_auto_scheduler(app)
    def close_store() -> None:
        if app.state.store is not None and hasattr(app.state.store, "close"):
            app.state.store.close()

    app.router.add_event_handler("shutdown", close_store)
    register_routes(app)
    register_auth(app, _store)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(ADMIN_CONSOLE_ORIGINS),
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )
    original_openapi = app.openapi

    def authenticated_openapi():
        schema = original_openapi()
        schema.setdefault("components", {}).setdefault("securitySchemes", {})["BearerAuth"] = {
            "type": "http", "scheme": "bearer",
        }
        for path, methods in schema["paths"].items():
            if path.startswith("/api/") and path != "/api/auth/login":
                for operation in methods.values():
                    operation["security"] = [{"BearerAuth": []}]
        return schema

    app.openapi = authenticated_openapi
    return app


def _register_auto_scheduler(app: FastAPI) -> None:
    @app.on_event("startup")
    def start_auto_scheduler() -> None:
        stop_event = app.state.auto_scheduler_stop
        if os.environ.get('EVOQUANT_PAPER_ENABLED', '1') == '1':
            threading.Thread(target=_paper_loop, args=(app, stop_event),
                             name='evoquant-paper', daemon=True).start()
        if pool_maintenance_enabled():
            threading.Thread(target=_history_loop, args=(app, stop_event),
                             name='evoquant-history-US', daemon=True).start()
        for market in (Market.CN, Market.US):
            if pool_maintenance_enabled():
                threading.Thread(
                    target=_maintenance_loop, args=(app, stop_event, market),
                    name=f"evoquant-check-{market.value}", daemon=True,
                ).start()
            threading.Thread(
                target=_auto_scheduler_loop,
                args=(app, stop_event, market),
                name=f"evoquant-auto-bar-sync-{market.value}",
                daemon=True,
            ).start()

    @app.on_event("shutdown")
    def stop_auto_scheduler() -> None:
        app.state.auto_scheduler_stop.set()
        app.state.paper_wake.set()


def _paper_loop(app: FastAPI, stop_event: threading.Event) -> None:
    from evoquant.services.paper_runtime import PaperRuntime
    while not stop_event.is_set():
        app.state.paper_wake.clear()
        try:
            PaperRuntime(_store(app)).tick()
        except Exception:
            LOGGER.exception('模拟账户调度轮询失败')
        app.state.paper_wake.wait(60)


def _history_loop(app: FastAPI, stop_event: threading.Event) -> None:
    from evoquant.services.history_archive import archive_batch

    delay = 10
    while not stop_event.wait(delay):
        try:
            delay = archive_batch(_store(app), stop_event)
        except Exception:
            LOGGER.exception("十年历史回补失败 market=US provider=nasdaq")
            delay = 300


def _maintenance_loop(app: FastAPI, stop_event: threading.Event, market: Market) -> None:
    while not stop_event.wait(60):
        try:
            tick(_store(app), market)
        except Exception:
            LOGGER.exception("收盘复核调度失败 market=%s", market.value)


def _auto_scheduler_loop(app: FastAPI, stop_event: threading.Event, market: Market) -> None:
    while not stop_event.wait(60):
        try:
            AutoBarSyncService(_store(app), _provider_factory(app)).run_due_once(market=market)
        except Exception:
            LOGGER.exception("auto bar sync scheduler tick failed")


def register_routes(app: FastAPI) -> None:
    for module in (market_data, tasks, research, paper):
        module.register_routes(app)


app = create_app(enable_auto_scheduler=True)
