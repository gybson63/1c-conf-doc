"""FastAPI application."""

from __future__ import annotations

import importlib.resources
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response

from onec_conf_doc import __version__
from onec_conf_doc.api.jobs import JobStore
from onec_conf_doc.api.logging_buffer import setup_logging
from onec_conf_doc.api.routes import create_router, create_ui_router
from onec_conf_doc.config import AppConfig
from onec_conf_doc.rag.pipeline import Pipeline

_DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1", "[::1]", "::1")
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _static_dir() -> Path:
    return Path(str(importlib.resources.files("onec_conf_doc.web") / "static"))


def trusted_hosts_for(config: AppConfig) -> list[str]:
    """Hosts accepted by TrustedHostMiddleware."""
    hosts: list[str] = []
    for host in (*_DEFAULT_ALLOWED_HOSTS, *config.api.allowed_hosts):
        value = host.strip()
        if value and value not in hosts:
            hosts.append(value)
    if os.environ.get("PYTEST_CURRENT_TEST") and "testserver" not in hosts:
        hosts.append("testserver")
    return hosts


def origin_allowed(origin: str, request_host: str) -> bool:
    """True when Origin is same-origin with the request Host header."""
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    return parsed.netloc.lower() == request_host.lower()


def create_app(config: AppConfig, config_path: Path | None = None) -> FastAPI:
    setup_logging()
    pipeline = Pipeline(config)
    app = FastAPI(
        title="1c-conf-doc",
        description="Справочная информация конфигурации 1С и RAG-поиск",
        version=__version__,
    )
    app.state.config = config
    app.state.config_path = config_path
    app.state.pipeline = pipeline
    app.state.jobs = JobStore()

    allowed_hosts = trusted_hosts_for(config)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @app.middleware("http")
    async def reject_foreign_origin(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if request.method in _MUTATING_METHODS:
            origin = request.headers.get("origin")
            if origin and not origin_allowed(origin, request.headers.get("host", "")):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Запрос с постороннего Origin отклонён"},
                )
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def reject_unknown_body_fields(
        request: Request,
        exc: RequestValidationError,
    ) -> Response:
        extra = [
            str(error["loc"][-1])
            for error in exc.errors()
            if error.get("type") == "extra_forbidden" and error.get("loc")
        ]
        if extra:
            names = ", ".join(extra)
            return JSONResponse(
                status_code=400,
                content={"detail": f"Unknown parameter: {names}"},
            )
        return await request_validation_exception_handler(request, exc)

    static_dir = _static_dir()
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
    app.include_router(create_router())
    app.include_router(create_ui_router(static_dir))

    return app
