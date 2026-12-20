import logging
from html import escape

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from ATRIlib.Manager.OAuthManager import handle_osu_oauth_callback

_NO_STORE_HEADERS = {"Cache-Control": "no-store"}


async def render_oauth_callback_html(code: str = "", state: str = "") -> HTMLResponse:
    """处理 osu! OAuth2 回调并返回无缓存 HTML 页面。"""
    try:
        res = await handle_osu_oauth_callback(code=code, state=state)
        username = escape(str(res.get("username") or ""))
        return HTMLResponse(
            headers=_NO_STORE_HEADERS,
            content=(
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<title>认证完成</title></head>"
                "<body style='font-family:sans-serif;background:#111318;color:#eef1f6;padding:40px;text-align:center'>"
                f"<h2>认证完成</h2><p>QQ <code>{int(res['qq_id'])}</code> · <strong>{username}</strong> (uid: {int(res['user_id'])})</p>"
                "</body></html>"
            ),
        )
    except Exception as e:
        logging.warning("OAuth callback failed: %s", e)
        return HTMLResponse(
            status_code=400,
            headers=_NO_STORE_HEADERS,
            content=(
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<title>认证失败</title></head>"
                "<body style='font-family:sans-serif;background:#111318;color:#eef1f6;padding:40px;text-align:center'>"
                "<h2>认证失败</h2>"
                "</body></html>"
            ),
        )


def build_oauth_public_app() -> FastAPI:
    """构建仅暴露 /healthz 与 /oauth/osu/callback 的隔离回调应用。"""
    oauth_app = FastAPI(
        title="ATRIbot OAuth Callback",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @oauth_app.get("/healthz")
    async def healthz():
        return JSONResponse(
            {"ok": True, "service": "atri-oauth-callback"},
            headers=_NO_STORE_HEADERS,
        )

    @oauth_app.get("/oauth/osu/callback", response_class=HTMLResponse)
    async def oauth_callback(code: str = "", state: str = ""):
        return await render_oauth_callback_html(code=code, state=state)

    return oauth_app
