"""Constructing or importing the application never reads legacy configuration."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from daip.api.common.cors import ResourceCORSMiddleware
from daip.api.common.errors import install_error_handlers
from daip.api.common.middleware import PublicTransportMiddleware, RequestOriginMiddleware
from daip.api.common.openapi import install_openapi
from daip.api.common.public_request_log import PublicRequestLogMiddleware
from daip.api.common.resource_protocol import ResourceProtocolMiddleware
from daip.api.console.router import router as console_router
from daip.api.inference.router import router as inference_router
from daip.api.resources.router import router as resources_router
from daip.bootstrap.container import Container
from daip.bootstrap.settings import Settings
from daip.infrastructure.worker_heartbeat import worker_heartbeat_age

# Leave headroom for clients that reuse HTTP/1.1 connections for five seconds.
# An in-flight request or SSE response does not use this idle timeout.
HTTP_KEEP_ALIVE_SECONDS = 15


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = Container(settings, api_process=True)
        app.state.container = container
        try:
            yield
        finally:
            await container.close()
            del app.state.container

    # Keep the full console contract in process only. The developer UI uses scoped documents.
    app = FastAPI(title='DAIP', version='1.0.0', lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
    install_error_handlers(app)
    app.include_router(console_router)
    app.include_router(resources_router)
    app.include_router(inference_router)

    app.add_middleware(PublicTransportMiddleware)
    app.add_middleware(RequestOriginMiddleware, allowed_origins=settings.allowed_origins)

    if settings.allowed_origins:
        app.add_middleware(
            ResourceCORSMiddleware,
            allow_origins=list(settings.allowed_origins),
            allow_credentials=True,
            allow_methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'],
            allow_headers=[
                'Content-Type',
                'Authorization',
                'Idempotency-Key',
                'If-Match',
                'Range',
                'MCP-Protocol-Version',
                'Prefer',
            ],
            expose_headers=[
                'ETag',
                'Location',
                'Retry-After',
                'X-Request-ID',
                'Content-Range',
                'Accept-Ranges',
                'Preference-Applied',
            ],
        )

    app.add_middleware(PublicRequestLogMiddleware)
    app.add_middleware(ResourceProtocolMiddleware)

    @app.get('/health/live')
    async def live() -> dict[str, str]:
        return {'status': 'ok'}

    @app.get('/health/ready')
    async def ready(request: Request) -> JSONResponse:
        container: Container = request.app.state.container
        try:
            await container.database.require_schema()
            await container.redis.ping()
            await container.files.storage.check()
            age = await worker_heartbeat_age(
                container.redis, settings.worker_heartbeats_key, legacy_key=settings.worker_health_key
            )
            if age is None:
                return JSONResponse({'status': 'unavailable', 'component': 'worker'}, status_code=503)
        except Exception:
            return JSONResponse({'status': 'unavailable'}, status_code=503)
        return JSONResponse({'status': 'ok'})

    install_openapi(app)
    return app


def create_configured_app() -> FastAPI:
    """Explicit process factory used by the source-mode reload supervisor."""
    return create_app(Settings())
