"""FastAPI entry point for Night Watch fraud rule engine."""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.session import SessionManager

app = FastAPI(title="Night Watch Rule Engine", version="1.0.0")
manager = SessionManager()


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    raw = await request.body()
    try:
        payload: Any = json.loads(raw)
    except Exception:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    status_code, body = await manager.handle_event(payload)
    return JSONResponse(status_code=status_code, content=body)
