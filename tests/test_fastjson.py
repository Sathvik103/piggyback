"""The fast JSON route: same JSON out, same status codes, same parameter parsing."""

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI, Query
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse

from api.fastjson import FastJSON, FastRoute


@dataclass
class Point:
    x: int
    y: tuple[int, int]


def _app() -> FastAPI:
    app = FastAPI()
    app.router.route_class = FastRoute

    @app.get("/items")
    def items(n: int = Query(2, ge=1)):
        return {"items": [{"i": i, "when": datetime(2026, 11, 2, tzinfo=UTC), "p": Point(i, (i, i))}
                          for i in range(n)], "tags": {"a"}}

    @app.post("/things", status_code=201)
    async def create():
        return {"ok": True}

    @app.get("/text")
    def text():
        return PlainTextResponse("hi")

    return app


def test_results_serialize_like_fastapi_and_keep_status_codes():
    c = TestClient(_app())
    r = c.get("/items", params={"n": 2})
    assert r.status_code == 200 and r.headers["content-type"] == "application/json"
    body = r.json()
    assert body["items"][1] == {"i": 1, "when": "2026-11-02T00:00:00+00:00", "p": {"x": 1, "y": [1, 1]}}
    assert body["tags"] == ["a"]
    assert c.get("/items", params={"n": 0}).status_code == 422  # parameters still validated
    assert c.post("/things").status_code == 201
    assert c.get("/text").text == "hi"  # a Response is passed through untouched


def test_nan_is_refused_like_starlette():
    with pytest.raises(ValueError):
        FastJSON({"x": math.nan})
    assert json.loads(FastJSON({"x": "é"}).body) == {"x": "é"}
