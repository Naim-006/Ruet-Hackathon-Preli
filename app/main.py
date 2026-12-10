"""FastAPI entry point for Night Watch fraud rule engine."""

from __future__ import annotations

import json
import os
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.session import SessionManager

MAX_REQUEST_BYTES = int(os.environ.get("NW_MAX_REQUEST_BYTES", str(2 * 1024 * 1024)))

app = FastAPI(title="Night Watch Rule Engine", version="1.0.0")
manager = SessionManager()


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_REQUEST_BYTES:
                return JSONResponse(status_code=413, content={"error": "PAYLOAD_TOO_LARGE"})
        except ValueError:
            return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    buf = bytearray()
    async for chunk in request.stream():
        buf.extend(chunk)
        if len(buf) > MAX_REQUEST_BYTES:
            return JSONResponse(status_code=413, content={"error": "PAYLOAD_TOO_LARGE"})

    try:
        payload: Any = json.loads(bytes(buf))
    except Exception:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    status_code, body = await manager.handle_event(payload)
    return JSONResponse(status_code=status_code, content=body)
