"""FastAPI application factory.

Run locally: ``uvicorn valtrixo.api.main:app_factory --factory --reload`` (or the ``valtrixo-api`` script).
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo import __version__
from valtrixo.api.ratelimit import SlidingWindowLimiter
from valtrixo.api.routes import router
from valtrixo.api.routes_ai import router as ai_router
from valtrixo.api.routes_backtest import router as backtest_router
from valtrixo.api.routes_decisions import router as decisions_router
from valtrixo.api.routes_forecast import router as forecast_router
from valtrixo.api.routes_futures import router as futures_router
from valtrixo.api.routes_opportunities import router as opportunities_router
from valtrixo.api.routes_ops import router as ops_router
from valtrixo.api.routes_portfolio import router as portfolio_router
from valtrixo.api.routes_signals import router as signals_router
from valtrixo.api.routes_trading import router as trading_router
from valtrixo.api.security import reads_are_open, ws_open_without_ticket
from valtrixo.api.ws import ws_router
from valtrixo.core.config import Settings, get_settings
from valtrixo.core.logging import configure_logging, ctx
from valtrixo.db.session import create_engine, session_factory
from valtrixo.portfolio.prices import BinancePriceSource, PriceSource

log = logging.getLogger("valtrixo.api")

RATE_LIMIT_EXEMPT = ("/api/health",)


def _client_key(request: Request, trust_proxy: bool) -> str:
    if trust_proxy:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _error(status_code: int, code: str, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code, content={"error": {"code": code, "message": message}}, headers=headers
    )


def create_app(
    settings: Settings | None = None,
    sessions: async_sessionmaker[AsyncSession] | None = None,
    prices: PriceSource | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    price_source: PriceSource = prices or BinancePriceSource(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = None
        if sessions is None:
            engine = create_engine(settings)
            app.state.sessions = session_factory(engine)
        if reads_are_open(settings):
            log.warning(
                "api.reads_unauthenticated", extra=ctx(reason="API_READ_TOKEN empty (development only)")
            )
        if ws_open_without_ticket(settings):
            log.warning(
                "api.ws_unauthenticated", extra=ctx(reason="API_WS_TICKET_SECRET empty (development only)")
            )
        yield
        if prices is None:
            await price_source.aclose()
        if engine is not None:
            await engine.dispose()

    app = FastAPI(
        title="Valtrixo Trading Intelligence API",
        version=__version__,
        description="Market data, scanner and (from Phase 2) signal intelligence. Manual execution only: "
        "this API never places exchange orders.",
        lifespan=lifespan,
        docs_url="/api/docs" if settings.env != "production" else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.env != "production" else None,
    )
    app.state.settings = settings
    app.state.prices = price_source  # public Binance prices for the portfolio; no exchange keys
    if sessions is not None:
        app.state.sessions = sessions
    limiter = SlidingWindowLimiter(settings.api_rate_limit_per_minute)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.api_cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        max_age=600,
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        path = request.url.path
        if path.startswith("/api/") and path not in RATE_LIMIT_EXEMPT and request.method != "OPTIONS":
            allowed, retry_after = limiter.check(_client_key(request, settings.api_trust_proxy_headers))
            if not allowed:
                return _error(
                    429, "rate_limited", "too many requests", {"Retry-After": str(int(retry_after) + 1)}
                )
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        log.info(
            "http.request",
            extra=ctx(
                method=request.method,
                path=path,
                status=response.status_code,
                request_id=request_id,
                ms=round((time.perf_counter() - started) * 1000, 1),
            ),
        )
        return response

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        code = {
            400: "bad_request",
            401: "unauthorized",
            403: "forbidden",
            404: "not_found",
            409: "conflict",
            429: "rate_limited",
            502: "upstream_error",
            422: "validation_error",
            503: "unavailable",
        }.get(exc.status_code, "error")
        return _error(exc.status_code, code, str(exc.detail), dict(exc.headers or {}))

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []))
        return _error(422, "validation_error", f"{where}: {first.get('msg', 'invalid request')}")

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("api.unhandled_error")
        return _error(500, "internal_error", "internal server error")

    app.include_router(router)
    app.include_router(trading_router)
    app.include_router(portfolio_router)
    app.include_router(futures_router)
    app.include_router(forecast_router)
    app.include_router(decisions_router)
    app.include_router(backtest_router)
    app.include_router(ai_router)
    app.include_router(signals_router)
    app.include_router(opportunities_router)
    app.include_router(ops_router)
    app.include_router(ws_router)
    return app


def app_factory() -> FastAPI:
    s = get_settings()
    configure_logging(s.log_level, s.log_format)
    return create_app(s)


def run() -> None:
    import uvicorn

    s = get_settings()
    configure_logging(s.log_level, s.log_format)
    uvicorn.run(
        "valtrixo.api.main:app_factory",
        factory=True,
        host=s.api_host,
        port=s.api_port,
        proxy_headers=s.api_trust_proxy_headers,
        log_config=None,
    )
