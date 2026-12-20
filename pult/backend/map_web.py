"""Loopback-only document converter. No database or running pult required."""
import argparse
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from map_documents import MAX_SIZE, settings
from portable_map import PortableMapError
from recognize_map import convert

ROOT = Path(__file__).resolve().parents[1]
app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.middleware("http")
async def local_requests(request: Request, call_next):
    if request.method == "POST":
        # A foreign page must not be able to spend the local user's API credits.
        origin = request.headers.get("origin")
        if request.headers.get("x-map-request") != "1" or (origin and origin != str(request.base_url).rstrip("/")):
            return JSONResponse({"detail": "Откройте страницу локальной утилиты"}, status_code=403)
        try:
            length = int(request.headers.get("content-length", 0))
        except ValueError:
            return JSONResponse({"detail": "Некорректный размер запроса"}, status_code=400)
        if length > MAX_SIZE + 64 * 1024:
            return JSONResponse({"detail": "Максимальный размер файла — 8 МБ"}, status_code=413)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'none'"
    )
    return response


@app.get("/")
def index():
    return FileResponse(ROOT / "frontend/map-web.html")


@app.get("/styles.css")
def styles():
    return FileResponse(ROOT / "frontend/src/styles.css")


@app.get("/map-web.js")
def script():
    return FileResponse(ROOT / "frontend/map-web.js", media_type="text/javascript")


@app.get("/api/maps/status")
def status():
    try:
        provider = settings()
    except HTTPException as error:
        return {"enabled": False, "detail": error.detail}
    # Never echo the provider's path, query parameters, or API key.
    return {"enabled": True, "model": provider.model, "provider": provider.url.host}


@app.post("/api/maps/yaml")
async def make_yaml(file: UploadFile):
    try:
        content = await file.read(MAX_SIZE + 1)
    finally:
        await file.close()
    try:
        data, points, warnings, cost = await run_in_threadpool(convert, file.filename or "", content)
    except PortableMapError as error:
        raise HTTPException(error.status_code, str(error)) from error
    return {"yaml": data.decode("utf-8"), "points": points, "warnings": warnings, "cost": cost}


if __name__ == "__main__":
    import uvicorn

    parser = argparse.ArgumentParser(description="Распознавание карт в браузере на этом компьютере")
    parser.add_argument("--port", type=int, default=18082, help="Локальный порт (по умолчанию 18082)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Укажите порт от 1 до 65535")
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)
