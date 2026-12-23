"""Access policy for the dedicated synthetic chat receiver."""

from aiohttp import web

from core.session import Denied

HOST = "demo.p12w.xyz"


@web.middleware
async def protected(req, handler):
    try:
        if req.path != "/healthz":
            if req.host not in (HOST, HOST + ":443"):
                raise Denied()
            if req.method == "POST" and req.headers.get("Origin") != "https://" + HOST:
                raise Denied()
            if req.headers.get("Content-Encoding", "identity") != "identity":
                raise Denied()
        response = await handler(req)
    except (Denied, ValueError, TypeError, KeyError, RecursionError):
        response = web.json_response({"error": "denied"}, status=403)
    except web.HTTPException as exc:
        response = web.Response(status=exc.status)
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Robots-Tag": "noindex, nofollow",
        }
    )
    return response
