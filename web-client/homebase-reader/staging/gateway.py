"""Experimental private staging gateway; no publication or arbitrary proxy.

Run on loopback behind a dedicated HTTPS hostname. The administrator explicitly
sets the upstream and disposable vault allowlist. Never expose a production vault.
"""
from __future__ import annotations

import json
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

VAULT = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
READ = re.compile(r"/v1/homebase/([A-Za-z0-9_-]{1,128})/(latest|(?:manifests|objects)/[a-f0-9]{64})\Z")
AUTH = {"/v1/homebase/bootstrap/connect": {"vault_id", "username", "password"},
        "/v1/homebase/bootstrap/refresh": {"vault_id", "refresh_token"}}
STATIC = re.compile(r"/assets/[A-Za-z0-9_.-]+\.(?:js|css)\Z")
SHELL = {"/": "index.html", "/index.html": "index.html", "/sw.js": "sw.js",
         "/manifest.webmanifest": "manifest.webmanifest", "/icon-256.png": "icon-256.png",
         "/icon-512.png": "icon-512.png"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
       "connect-src 'self'; worker-src 'self'; manifest-src 'self'; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
SECURITY = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
            "Cross-Origin-Resource-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=(), publickey-credentials-get=(self), publickey-credentials-create=(self)",
            "Cache-Control": "no-store"}
AUTH_LIMIT = 64 * 1024
OBJECT_LIMIT = 32 * 1024 * 1024 + 45


def upstream_url(value: str) -> str:
    u = urlsplit(value)
    if (not u.hostname or u.username or u.password or u.query or u.fragment
            or u.path not in ("", "/") or
            (u.scheme != "https" and not (u.scheme == "http" and u.hostname in {"localhost", "127.0.0.1", "::1"}))):
        raise ValueError("Use a fixed HTTPS Homebase origin, or HTTP loopback")
    return value.rstrip("/")


def denied(status: int = 403) -> Response:
    return JSONResponse({"detail": "Staging request denied"}, status_code=status, headers=SECURITY)


async def bounded_body(request: Request, limit: int) -> bytes:
    out = bytearray()
    async for chunk in request.stream():
        if len(out) + len(chunk) > limit:
            raise ValueError("Request exceeds limit")
        out.extend(chunk)
    return bytes(out)


def create_app(upstream: str | None = None, vaults: set[str] | None = None,
               dist: Path | None = None) -> Starlette:
    origin = upstream_url(upstream or os.environ.get("STILLPOINT_STAGE_UPSTREAM", ""))
    allowed = vaults if vaults is not None else set(os.environ.get("STILLPOINT_STAGE_VAULTS", "").split(","))
    if not allowed or any(not VAULT.fullmatch(v) for v in allowed):
        raise ValueError("Explicit comma-separated disposable vault IDs required")
    root = (dist or Path(os.environ.get("STILLPOINT_STAGE_DIST", Path(__file__).resolve().parents[1] / "dist-homebase-staging"))).resolve()
    if not (root / "index.html").is_file() or not (root / "sw.js").is_file():
        raise ValueError("Build staging assets first (npm run build:staging)")

    @asynccontextmanager
    async def lifespan(app):
        # Never inherit developer proxy variables/cookies, follow redirects or disable TLS checks.
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10), follow_redirects=False,
                                     trust_env=False, limits=httpx.Limits(max_connections=8)) as client:
            app.state.client = client
            yield

    async def handle(request: Request) -> Response:
        # Reject encoded/traversal spellings, query parameters and unexpected routes.
        raw = request.scope.get("raw_path", b"")
        try:
            path = raw.decode("ascii")
        except UnicodeDecodeError:
            return denied()
        if request.scope.get("query_string") or path != request.url.path:
            return denied()
        method = request.method
        if method == "GET" and (path in SHELL or STATIC.fullmatch(path)):
            name = SHELL.get(path, path.lstrip("/"))
            file = (root / name).resolve()
            if not file.is_relative_to(root) or not file.is_file():
                return denied(404)
            headers = dict(SECURITY)
            if path == "/sw.js":
                headers["Service-Worker-Allowed"] = "/"
            if path.startswith("/assets/"):
                headers["Cache-Control"] = "public, max-age=31536000, immutable"
            media = "application/manifest+json" if path.endswith(".webmanifest") else None
            return FileResponse(file, headers=headers, media_type=media)

        headers = {"Accept-Encoding": "identity"}
        body = None
        limit = OBJECT_LIMIT
        if method == "POST" and path in AUTH:
            # No cross-origin credential submissions or form-encoded auth.
            if request.headers.get("sec-fetch-site") not in (None, "none", "same-origin") or (request.headers.get("origin") not in (None, f"{request.url.scheme}://{request.url.netloc}")) or not request.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json":
                return denied()
            try:
                value = json.loads(await bounded_body(request, AUTH_LIMIT))
                if (not isinstance(value, dict) or set(value) != AUTH[path] or
                        not all(isinstance(v, str) and v for v in value.values()) or value["vault_id"] not in allowed):
                    return denied()
                body = json.dumps(value, separators=(",", ":")).encode()
            except (ValueError, UnicodeError):
                return denied(400)
            headers["Content-Type"] = "application/json"
            limit = AUTH_LIMIT
        elif method == "GET" and (match := READ.fullmatch(path)) and match[1] in allowed:
            auth = request.headers.get("authorization", "")
            if not auth.startswith("Bearer ") or not 7 < len(auth) <= 4096:
                return denied(401)
            headers["Authorization"] = auth
            if match[2] == "latest":
                limit = AUTH_LIMIT
        else:
            return denied()
        try:
            # New outbound request with a fixed origin and only the validated path.
            # Do not forward Cookie/Host/Origin/Referer/X-Forwarded or upstream response headers.
            client = request.app.state.client
            # Build a fresh Request explicitly, so the client's cookie jar is
            # never merged into outbound headers (even after an upstream Set-Cookie).
            reply = await client.send(httpx.Request(method, origin + path, headers=headers, content=body), stream=True)
            try:
                if 300 <= reply.status_code < 400:
                    return denied(502)
                data = bytearray()
                async for chunk in reply.aiter_bytes():
                    if len(data) + len(chunk) > limit:
                        return denied(502)
                    data.extend(chunk)
                # A caller must use a real read-only account. Verify the actual
                # Homebase role before releasing tokens from connect or refresh.
                if path in AUTH and reply.is_success:
                    try:
                        tokens=json.loads(data)
                        token=tokens["access_token"]
                        vault_id=value["vault_id"]
                        if not isinstance(token,str) or not 0<len(token)<=4096 or tokens.get("vault_id")!=vault_id:
                            return denied(502)
                        check=await client.send(httpx.Request("GET",origin+"/v1/homebase/"+vault_id+"/auth/me",headers={"Authorization":"Bearer "+token,"Accept-Encoding":"identity"}),stream=True)
                        try:
                            verified=bytearray()
                            async for chunk in check.aiter_bytes():
                                if len(verified)+len(chunk)>AUTH_LIMIT:return denied(502)
                                verified.extend(chunk)
                            permission=json.loads(verified)
                            if (check.status_code!=200 or permission.get("can_write") is not False or
                                    permission.get("perm")!="read" or permission.get("role")=="admin"):
                                return denied()
                        finally:
                            await check.aclose()
                    except (ValueError,KeyError,TypeError,AttributeError):
                        return denied(502)
                # Only inert JSON or binary; no upstream Set-Cookie, HTML or script responses.
                media = "application/octet-stream" if "/objects/" in path and reply.is_success else "application/json"
                return Response(bytes(data), status_code=reply.status_code, media_type=media, headers=SECURITY)
            finally:
                await reply.aclose()
                client.cookies.clear()
        except httpx.HTTPError:
            return denied(502)

    return Starlette(routes=[Route("/{path:path}", handle, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])], lifespan=lifespan)
