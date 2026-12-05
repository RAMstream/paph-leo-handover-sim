"""Local single-owner API. CLI and HTTP results share the same artifact reader."""
from __future__ import annotations

import base64
from contextlib import asynccontextmanager
from ipaddress import ip_address
import json
import logging
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException

from paph.api.errors import ApiError
from paph.api.jobs import JobRunner
from paph.api.schemas import Catalog, RunRequest, invalid
from paph.api.store import ResultStore
from paph.io import canonical

logger = logging.getLogger(__name__)
DEFAULT_ORIGINS = ('http://127.0.0.1:5173', 'http://localhost:5173')
PageSize = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=512)]
Identifier = Annotated[str, Query(min_length=1, max_length=128)]
Time = Annotated[float, Query(ge=0, allow_inf_nan=False)]
OptionalTime = Annotated[float | None, Query(ge=0, allow_inf_nan=False)]


def is_loopback(host: str | None) -> bool:
    if host == 'localhost':
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _origin(text: str) -> str:
    u = urlsplit(text)
    if (u.scheme not in {'http', 'https'} or not is_loopback(u.hostname) or u.path not in {'', '/'}
            or u.query or u.fragment or u.username is not None or u.password is not None):
        raise ValueError('Specify an exact loopback frontend origin without a path')
    _ = u.port  # reject malformed or out-of-range ports at startup
    return f'{u.scheme}://{u.netloc}'


def _page(kind: str, items: list[dict], limit: int, cursor: str | None) -> dict:
    field = 'run_id' if kind == 'run' else 'benchmark_id'
    def key(row):
        return row.get('created_at') or '', row[field]
    lower = None
    if cursor is not None:
        try:
            decoded = json.loads(base64.b64decode(cursor + '=' * (-len(cursor) % 4), altchars=b'-_', validate=True))
            if (not isinstance(decoded, list) or len(decoded) != 3 or decoded[0] != kind or
                    not all(isinstance(v, str) for v in decoded[1:])):
                raise ValueError
            lower = tuple(decoded[1:])
        except (ValueError, UnicodeError) as exc:
            raise invalid('cursor', '无效的列表游标') from exc
    rows = sorted((r for r in items if lower is None or key(r) < lower), key=key, reverse=True)
    token = (base64.urlsafe_b64encode(canonical([kind, *key(rows[limit - 1])])).rstrip(b'=').decode()
             if len(rows) > limit else None)
    return {'items': rows[:limit], 'next_cursor': token}


def create_app(store_root: Path, *, calibrations: tuple[Path, ...] = (), dataset_root: Path | None = None,
               origins: tuple[str, ...] = DEFAULT_ORIGINS) -> FastAPI:
    root = Path(store_root).resolve()
    allowed = tuple(_origin(o) for o in origins)
    catalog = Catalog(dataset_root, calibrations)
    jobs = JobRunner(root)
    store = ResultStore(root)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        jobs.start()
        try:
            store.refresh()
            yield
        finally:
            jobs.close()

    app = FastAPI(title='PAPH 研究工作台', lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(CORSMiddleware, allow_origins=list(allowed), allow_methods=['GET', 'POST'],
                       allow_headers=['Content-Type'])

    @app.middleware('http')
    async def loopback_only(request: Request, next_handler):
        try:
            local_host = is_loopback(request.url.hostname)
        except ValueError:
            local_host = False
        if not local_host:
            err = ApiError(400, 'invalid_host', '本工作台仅接受本机主机名')
            return JSONResponse(err.body(), status_code=err.status)
        origin = request.headers.get('origin')
        if request.method not in {'GET', 'HEAD', 'OPTIONS'} and origin and origin not in allowed:
            err = ApiError(403, 'origin_denied', '该页面来源未注册')
            return JSONResponse(err.body(), status_code=err.status)
        return await next_handler(request)

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError):
        return JSONResponse(exc.body(), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        details = []
        for item in exc.errors():
            # Pydantic's `input` can contain uninterpreted JSON (including NaN); never echo it.
            loc = item.get('loc', ())
            field = str(loc[1])[:80] if len(loc) > 1 and isinstance(loc[1], str) else 'request'
            details.append({'field': field, 'message': item['msg']})
        error = ApiError(422, 'invalid_request', '请检查请求参数', details)
        return JSONResponse(error.body(), status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException):
        error = ApiError(exc.status_code, 'http_error', {404: '未找到资源', 405: '请求方法不可用'}.get(exc.status_code, '请求失败'))
        return JSONResponse(error.body(), status_code=error.status, headers=exc.headers)

    @app.exception_handler(Exception)
    async def internal_error(_: Request, exc: Exception):
        logger.exception('api_request_failed', exc_info=exc)
        return JSONResponse(ApiError(500, 'internal_error', '无法读取或处理此结果，详见服务端日志').body(), status_code=500)

    def combined(job: dict | None, result: dict | None):
        if result is None or (job is not None and job['status'] != 'succeeded'):
            return job
        if job is None:
            return result
        return {**result, 'created_at': job['created_at'], 'progress': job['progress']}

    def detail(run_id):
        job = jobs.get(run_id)
        if job is not None and job['status'] != 'succeeded':
            return job
        data = combined(job, store.run(run_id))
        if data is None:
            raise ApiError(404, 'unknown_run', '运行 ID 不存在')
        return data

    def ready(run_id):
        job = jobs.get(run_id)
        if job is not None and job['status'] != 'succeeded':
            raise ApiError(409, 'result_not_ready', '此任务没有已发布的结果')

    def download(kind, id, key):
        path, name, temporary = store.artifact(kind, id, key)
        return FileResponse(path, filename=name, headers={'X-Content-Type-Options': 'nosniff'},
                            background=BackgroundTask(path.unlink, missing_ok=True) if temporary else None)

    route = '/api/v1'

    @app.get(route + '/health')
    def health():
        return {'status': 'ok' if jobs.status == 'ready' else 'recovery_blocked', 'runner': jobs.status}

    @app.get(route + '/catalog')
    def get_catalog():
        return catalog.document

    @app.post(route + '/runs', status_code=202)
    def submit(body: RunRequest):
        cfg, calibration = catalog.resolve(body)
        return jobs.submit(body.model_dump(), cfg.model_dump(mode='json'), calibration)

    @app.get(route + '/runs')
    def runs(limit: PageSize = 20, cursor: Cursor = None):
        results = {r['run_id']: r for r in store.runs()}
        for job in jobs.list():
            rid = job['run_id']
            results[rid] = combined(job, results.get(rid))
        return _page('run', list(results.values()), limit, cursor)

    @app.get(route + '/runs/{run_id}')
    def run(run_id: str):
        return detail(run_id)

    @app.post(route + '/runs/{run_id}/cancel')
    def cancel(run_id: str):
        state = jobs.cancel(run_id)
        # CLI runs have no queue row. Cancellation of a published result is idempotent.
        return detail(run_id) if state is None or state['status'] == 'succeeded' else state

    @app.get(route + '/runs/{run_id}/summary')
    def summary(run_id: str):
        ready(run_id)
        return store.summary(run_id)

    @app.get(route + '/runs/{run_id}/trace')
    def trace(run_id: str, policy_id: Identifier, terminal_id: str | None = None, from_s: Time = 0.,
              to_s: OptionalTime = None, max_points: Annotated[int, Query(ge=1, le=2000)] = 400,
              at_s: OptionalTime = None):
        ready(run_id)
        return store.trace(run_id, policy_id, terminal_id=terminal_id, from_s=from_s, to_s=to_s,
                           max_points=max_points, at_s=at_s)

    @app.get(route + '/runs/{run_id}/events')
    def events(run_id: str, policy_id: Identifier, terminal_id: str | None = None,
               after: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=500)] = 100,
               from_s: OptionalTime = None, to_s: OptionalTime = None, type: str | None = None):
        ready(run_id)
        return store.events(run_id, policy_id, terminal_id=terminal_id, after=after, limit=limit,
                            from_s=from_s, to_s=to_s, type=type)

    @app.get(route + '/runs/{run_id}/artifacts/{key}')
    def run_artifact(run_id: str, key: str):
        ready(run_id)
        return download('run', run_id, key)

    @app.get(route + '/benchmarks')
    def benchmarks(limit: PageSize = 20, cursor: Cursor = None):
        return _page('benchmark', store.benchmarks(), limit, cursor)

    @app.get(route + '/benchmarks/{benchmark_id}/summary')
    def benchmark_summary(benchmark_id: str):
        return store.benchmark_summary(benchmark_id)

    @app.get(route + '/benchmarks/{benchmark_id}/artifacts/{key}')
    def benchmark_artifact(benchmark_id: str, key: str):
        return download('benchmark', benchmark_id, key)

    return app
