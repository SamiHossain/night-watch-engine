"""HTTP layer: GET /health and POST /decide."""
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import engine
from .validation import ApiError, parse

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
app = FastAPI(title="Night Watch")


@app.api_route("/health", methods=["GET", "HEAD"])
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    try:
        status, body = await engine.handle(parse(await request.body()))
    except ApiError as err:
        status, body = err.status, {"error": err.code}
    return JSONResponse(body, status_code=status)
