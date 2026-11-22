"""JSON responses without FastAPI's per-value encoder.

FastAPI passes every returned dict through `jsonable_encoder`, which walks each value in
Python before Starlette serializes it again. For the queue (about 230 detections,
120 KB) that took 34 ms of CPU per request, against 5 ms for `json.dumps` alone, and
request handling is CPU-bound. `FastRoute` sends plain results straight to `json.dumps`.
Endpoints that return a `Response` themselves are left alone.
"""

from __future__ import annotations

import dataclasses
import functools
import inspect
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi.routing import APIRoute
from starlette.responses import Response


def _default(o: Any) -> Any:
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return dataclasses.asdict(o)
    if isinstance(o, (set, frozenset)):
        return list(o)
    if isinstance(o, Decimal):
        return float(o)
    if hasattr(o, "item"):  # numpy scalars
        return o.item()
    raise TypeError(f"{type(o).__name__} is not JSON serializable")


class FastJSON(Response):
    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        # allow_nan=False, like Starlette's JSONResponse: NaN is not valid JSON.
        return json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
                          default=_default).encode("utf-8")


class FastRoute(APIRoute):
    def __init__(self, path: str, endpoint, **kwargs):
        status = kwargs.get("status_code") or 200

        def wrap(result):
            return result if isinstance(result, Response) else FastJSON(result, status_code=status)

        if inspect.iscoroutinefunction(endpoint):
            @functools.wraps(endpoint)
            async def fast(*a, **kw):
                return wrap(await endpoint(*a, **kw))
        else:
            @functools.wraps(endpoint)
            def fast(*a, **kw):
                return wrap(endpoint(*a, **kw))
        super().__init__(path, fast, **kwargs)
