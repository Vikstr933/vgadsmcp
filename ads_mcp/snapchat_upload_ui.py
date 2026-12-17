"""Snapchat upload approval in the Claude card or signed-in Viks browser."""

import json
import os
import hmac
from html import escape
from importlib.resources import files as asset_files

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.responses import JSONResponse, Response

from ads_mcp import snapchat_upload as upload, snapchat_workflow
from ads_mcp.connections import page
from ads_mcp.meta_image_card import CARD
from ads_mcp.meta_image_page import read_files
from ads_mcp.meta_images import claude_domain
from ads_mcp.write_approval import browser_user, csrf_token
from ads_mcp.write_policy import WriteBlocked

URI = "ui://viks/snapchat-upload.html"
TITLE = "Ladda upp bilder och video till Snapchat"
ACCEPT = "image/jpeg,image/png,video/mp4,video/quicktime,.jpg,.jpeg,.png,.mp4,.mov"
HELP = "JPG, PNG, MP4 eller MOV · 5 MiB per bild · en video upp till 256 MiB eller flera mindre filer"
LARGE_SCRIPT_PATH = "/snapchat/media/upload-video.js"
LARGE_SCRIPT = asset_files("ads_mcp").joinpath("portal_assets/snapchat-upload-video.js").read_text(encoding="utf-8")


async def files(request, csrf=None):
    if request.headers.get("content-type", "").split(";")[0] != "multipart/form-data":
        raise WriteBlocked("Ogiltigt uppladdningsformulär.")
    return await read_files(
        request, csrf, max_files=upload.MAX_FILES, max_total=upload.MAX_TOTAL,
        max_file=upload.MAX_VIDEO, selection_help="Välj minst en bild eller video.",
    )


def receipt_html(result):
    rows = "".join(
        f"<li>{escape(item['filename'])} · {escape(item.get('media_status') or 'status okänd')}</li>"
        for item in result["uploaded"]
    )
    return (
        f"<p>Status {escape(result['status'])}</p>"
        + (f"<ul>{rows}</ul>" if rows else "")
        + f"<p>{escape(result.get('message', ''))}</p>"
        + "<p>Be Claude kontrollera vilka filer Snapchat har gjort klara för annonser.</p>"
    )


async def browser(request):
    user, login = await browser_user(request)
    if login is not None:
        return login
    try:
        settings = snapchat_workflow.policy()
        owner = user["owner"]
        pid = request.path_params["plan_id"]
        plan = await run_in_threadpool(lambda: upload.load(upload.UploadStore(settings), pid, owner))
        if upload.summary(plan)["status"] != "pending_approval":
            result = await run_in_threadpool(upload.status, owner, pid)
            return page(receipt_html(result), title=TITLE, user=user)
        await run_in_threadpool(upload.connection, plan)
        csrf = csrf_token(plan, settings.approval_secret)
        if request.method == "POST":
            if request.headers.get("origin") != settings.base_url:
                raise WriteBlocked("Ogiltigt ursprung.")
            selected = await files(request, csrf)
            result = await run_in_threadpool(upload.submit, settings, owner, pid, selected)
            return page(receipt_html(result), title=TITLE, user=user)
        account = plan["change"]["account"]
        return page(
            f"<p><strong>Annonskonto</strong> {escape(account['name'])} · {escape(account['id'])}</p>"
            '<form id="snapchat-upload-form" method="post" enctype="multipart/form-data">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            f'<p><label>{HELP}<br><input type="file" name="images" accept="{ACCEPT}" multiple required></label></p>'
            '<p><label>Skriv Godkänn <input name="confirm" required autocomplete="off"></label></p>'
            '<button>Godkänn och ladda upp</button></form>'
            '<p id="snapchat-upload-progress" role="status"></p>'
            f'<script src="{LARGE_SCRIPT_PATH}" defer></script>',
            title=TITLE, user=user,
        )
    except MultiPartException:
        return page("För många eller för stora filer.", 400, title=TITLE, user=user)
    except WriteBlocked as exc:
        return page(escape(str(exc)), 409, title=TITLE, user=user)
    except Exception:
        return page("Kontrollera status i Claude före ett nytt försök.", 503, title=TITLE, user=user)


async def app(request):
    headers = {"Cache-Control": "no-store", "Vary": "Origin"}
    try:
        settings = snapchat_workflow.policy()
        origin = f"https://{claude_domain(settings.base_url)}"
        if request.headers.get("origin") != origin:
            return JSONResponse({"message": "Ogiltigt ursprung."}, 403, headers=headers)
        headers["Access-Control-Allow-Origin"] = origin
        if request.method == "OPTIONS":
            return Response(status_code=204, headers={
                **headers, "Access-Control-Allow-Methods": "POST",
                "Access-Control-Allow-Headers": "Authorization, Content-Type",
            })
        pid = request.path_params["plan_id"]
        scheme, _, proof = request.headers.get("authorization", "").partition(" ")
        owner = await run_in_threadpool(
            upload.app_owner, settings, pid, proof if scheme.casefold() == "bearer" else "",
        )
        selected = await files(request)
        result = await run_in_threadpool(upload.submit, settings, owner, pid, selected)
        return JSONResponse(result, headers=headers)
    except MultiPartException:
        return JSONResponse({"message": "För många eller för stora filer."}, 400, headers=headers)
    except WriteBlocked as exc:
        return JSONResponse({"message": str(exc)}, 409, headers=headers)
    except Exception:
        return JSONResponse({"message": "Kontrollera status före ett nytt försök."}, 503, headers=headers)


async def read_part(request, csrf):
    async def bounded():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > upload.PART_SIZE + 32 * 1024:
                raise MultiPartException("Part too large")
            yield chunk

    if request.headers.get("content-type", "").split(";")[0] != "multipart/form-data":
        raise WriteBlocked("Ogiltigt videoformulär.")
    form = await MultiPartParser(
        request.headers, bounded(), max_files=1, max_fields=3, max_part_size=128,
    ).parse()
    try:
        confirmation, size, file = form.get("confirm"), form.get("size"), form.get("file")
        if (
            not isinstance(confirmation, str) or confirmation.strip().casefold() != "godkänn"
            or not isinstance(size, str) or not size.isascii() or not size.isdigit() or len(size) > 9
            or not isinstance(file, UploadFile) or not file.filename
        ):
            raise WriteBlocked("En godkänd video och giltig filstorlek krävs.")
        provided = form.get("csrf")
        if csrf is not None and (
            not isinstance(provided, str)
            or not hmac.compare_digest(provided.encode(), csrf.encode())
        ):
            raise WriteBlocked("Ogiltigt uppladdningsformulär.")
        return file.filename, int(size), await file.read(upload.PART_SIZE + 1)
    finally:
        await form.close()


async def video_part(request):
    headers = {"Cache-Control": "no-store", "Vary": "Origin"}
    try:
        settings = snapchat_workflow.policy()
        origin = request.headers.get("origin")
        card_origin = f"https://{claude_domain(settings.base_url)}"
        if origin not in {card_origin, settings.base_url}:
            return JSONResponse({"message": "Ogiltigt ursprung."}, 403, headers=headers)
        if origin == card_origin:
            headers["Access-Control-Allow-Origin"] = origin
            if request.method == "OPTIONS":
                return Response(status_code=204, headers={
                    **headers, "Access-Control-Allow-Methods": "POST",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type",
                })
        pid, index = request.path_params["plan_id"], request.path_params["index"]
        csrf = None
        if origin == card_origin:
            scheme, _, proof = request.headers.get("authorization", "").partition(" ")
            owner = await run_in_threadpool(
                upload.app_owner, settings, pid, proof if scheme.casefold() == "bearer" else "",
                continuation=index > 1,
            )
        else:
            user, login = await browser_user(request)
            if login is not None or not user:
                raise WriteBlocked("Logga in i Viks och öppna uppladdningen igen.")
            owner = user["owner"]
            plan = await run_in_threadpool(
                lambda: upload.load(upload.UploadStore(settings), pid, owner)
            )
            csrf = csrf_token(plan, settings.approval_secret)
        filename, total, data = await read_part(request, csrf)
        result = await run_in_threadpool(
            upload.submit_part, settings, owner, pid, index, filename, total, data,
        )
        return JSONResponse(result, headers=headers)
    except MultiPartException:
        return JSONResponse({"message": "En videodel är för stor."}, 400, headers=headers)
    except WriteBlocked as exc:
        return JSONResponse({"message": str(exc)}, 409, headers=headers)
    except Exception:
        return JSONResponse({"message": "Kontrollera status före ett nytt försök."}, 503, headers=headers)


def register(mcp):
    mcp.custom_route(upload.PATH + "/{plan_id}", methods=["GET", "POST"])(browser)
    mcp.custom_route(upload.APP_PATH + "/{plan_id}", methods=["OPTIONS", "POST"])(app)
    mcp.custom_route(upload.APP_PATH + "/{plan_id}/video/{index:int}", methods=["OPTIONS", "POST"])(video_part)
    mcp.custom_route(upload.PATH + "/{plan_id}/video/{index:int}", methods=["POST"])(video_part)

    @mcp.custom_route(LARGE_SCRIPT_PATH, methods=["GET"])
    async def upload_video_script(_request):
        return Response(LARGE_SCRIPT, media_type="application/javascript",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})

    base = os.getenv("GOOGLE_ADS_MCP_BASE_URL", "https://app.viksannonsverktyg.se").rstrip("/")
    endpoint = json.dumps(base + upload.APP_PATH).replace("<", r"\u003c")

    @mcp.resource(
        URI, mime_type="text/html;profile=mcp-app",
        app={"domain": claude_domain(base), "csp": {"connectDomains": [base]}},
    )
    def snapchat_upload_card() -> str:
        """Show the approved file picker for one Snapchat ad account."""
        return (CARD.replace("__VIKS_UPLOAD_ENDPOINT__", endpoint)
                .replace("__VIKS_SNAPCHAT_UPLOAD__", "true")
                .replace("__VIKS_SNAPCHAT_HELP__", HELP)
                .replace("__VIKS_SNAPCHAT_ACCEPT__", ACCEPT)
                .replace("__VIKS_SNAPCHAT_LARGE_SCRIPT__", LARGE_SCRIPT))
