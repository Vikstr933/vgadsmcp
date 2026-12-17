"""Browser file selection and approval for Meta image library uploads."""

import hmac
from html import escape
from urllib.parse import parse_qs

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.responses import JSONResponse, Response

from ads_mcp import meta_drive
from ads_mcp import meta_images as uploads
from ads_mcp.connections import page
from ads_mcp.write_approval import browser_user, csrf_token
from ads_mcp.write_policy import WriteBlocked
from ads_mcp.write_store import check_plan

TITLE = "Ladda upp bilder till Meta"
DRIVE_TITLE = "Överför privata Drive-filer till Meta"


async def read_files(
    request, csrf=None, *, max_files=uploads.MAX_FILES,
    max_total=uploads.MAX_TOTAL_BYTES, max_file=uploads.MAX_BYTES,
    selection_help="Välj minst en JPG- eller PNG-bild.",
):
    async def bounded_body():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > max_total + 32 * 1024:
                raise MultiPartException("Body too large")
            yield chunk

    form = await MultiPartParser(
        request.headers,
        bounded_body(),
        max_files=max_files,
        max_fields=2,
        max_part_size=1024,
    ).parse()
    try:
        proofs = form.getlist("csrf")
        approval = form.getlist("confirm")
        files = form.getlist("images")
        if (
            (
                csrf is not None
                and (
                    len(proofs) != 1
                    or not isinstance(proofs[0], str)
                    or not hmac.compare_digest(proofs[0].encode(), csrf.encode())
                )
            )
            or len(approval) != 1
            or not isinstance(approval[0], str)
            or approval[0].strip().casefold() != "godkänn"
        ):
            raise WriteBlocked("Skriv Godkänn för att skicka de valda filerna.")
        if not files or any(
            not isinstance(file, UploadFile) or not file.filename for file in files
        ):
            raise WriteBlocked(selection_help)
        return [
            (file.filename, await file.read(max_file + 1)) for file in files
        ]
    finally:
        await form.close()


def result_html(result):
    rows = "".join(
        f"<li>{escape(item['filename'])} · {item['width']} × {item['height']}</li>"
        for item in result.get("uploaded", [])
    )
    message = result.get("message", "")
    current = result.get("current_file")
    return (
        f"<p>{len(result.get('uploaded', []))} bilder bekräftade av Meta.</p>"
        + (f"<ul>{rows}</ul>" if rows else "")
        + (f"<p>{escape(message)}</p>" if message else "")
        + (f"<p>Senast behandlade bild: {escape(current)}</p>" if current else "")
        + "<p>Gå tillbaka till Claude och be den läsa status för uppladdningen. Bild-ID:n hämtas där.</p>"
    )


async def upload_page(request):
    user, login = await browser_user(request)
    if login is not None:
        return login
    try:
        settings = uploads.policy()
        plan_id = request.path_params["plan_id"]
        plan = await run_in_threadpool(
            lambda: uploads.load_plan(
                uploads.ImageStore(settings), user["owner"], plan_id
            )
        )
        if plan["status"] != "pending_approval":
            return page(result_html(uploads.summary(plan)), title=TITLE, user=user)
        check_plan(plan, user["owner"])
        account = plan["change"]["account"]
        await run_in_threadpool(uploads.plan_connection, user, plan)
        csrf = csrf_token(plan, settings.approval_secret)
        if request.method == "POST":
            if (
                request.headers.get("origin") != settings.base_url
                or request.headers.get("content-type", "").split(";")[0]
                != "multipart/form-data"
            ):
                raise WriteBlocked("Ogiltigt uppladdningsformulär.")
            files = await read_files(request, csrf)
            result = await run_in_threadpool(
                uploads.submit, settings, user, plan_id, files
            )
            return page(result_html(result), title=TITLE, user=user)
        return page(
            f"<section><p><strong>Annonskonto</strong> {escape(account['name'])} · {escape(account['id'])}</p>"
            "<p>Välj bilder från datorn eller en synkad Drive-mapp. När du godkänner skickas bilderna till det här annonskontots bildbibliotek.</p>"
            '<form method="post" enctype="multipart/form-data">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            "<p><label>JPG eller PNG. Högst 10 bilder, 5 MiB per bild och 20 MiB totalt.<br>"
            '<input type="file" name="images" accept="image/jpeg,image/png" multiple required></label></p>'
            '<p><label>Skriv Godkänn <input name="confirm" required autocomplete="off"></label></p>'
            "<button>Godkänn och ladda upp</button></form></section>",
            title=TITLE,
            user=user,
        )
    except MultiPartException:
        return page(
            "Ogiltigt formulär, för många eller för stora filer.",
            400,
            title=TITLE,
            user=user,
        )
    except WriteBlocked as exc:
        return page(escape(str(exc)), 409, title=TITLE, user=user)
    except Exception:
        return page(
            "Uppladdningen kunde inte bekräftas. Läs status i Claude innan du försöker igen.",
            503,
            title=TITLE,
            user=user,
        )


async def app_upload(request):
    headers = {"Cache-Control": "no-store", "Vary": "Origin"}
    try:
        settings = uploads.policy()
        origin = f"https://{uploads.claude_domain(settings.base_url)}"
        if request.headers.get("origin") != origin:
            return JSONResponse({"message": "Ogiltigt ursprung."}, 403, headers=headers)
        headers["Access-Control-Allow-Origin"] = origin
        if request.method == "OPTIONS":
            return Response(
                status_code=204,
                headers={
                    **headers,
                    "Access-Control-Allow-Methods": "POST",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type",
                },
            )
        if (
            request.headers.get("content-type", "").split(";")[0]
            != "multipart/form-data"
        ):
            raise WriteBlocked("Ogiltigt uppladdningsformulär.")
        plan_id = request.path_params["plan_id"]
        scheme, _, proof = request.headers.get("authorization", "").partition(" ")
        user = await run_in_threadpool(
            uploads.app_user,
            settings,
            plan_id,
            proof if scheme.casefold() == "bearer" else "",
        )
        files = await read_files(request)
        result = await run_in_threadpool(uploads.submit, settings, user, plan_id, files)
        return JSONResponse(result, headers=headers)
    except MultiPartException:
        return JSONResponse(
            {"message": "Ogiltigt formulär, för många eller för stora filer."},
            400,
            headers=headers,
        )
    except WriteBlocked as exc:
        return JSONResponse({"message": str(exc)}, 409, headers=headers)
    except Exception:
        return JSONResponse(
            {
                "message": "Uppladdningen kunde inte bekräftas. Läs status i Claude innan du försöker igen."
            },
            503,
            headers=headers,
        )


def drive_review(result):
    rows = "".join(
        "<li>"
        f'<a href="https://drive.google.com/file/d/{escape(item["file_id"], quote=True)}/view" '
        f'rel="noreferrer" target="_blank">{escape(item["filename"])}</a>'
        f' · {escape(item["mime"])} · {item["size_bytes"]:,} byte'
        f' · Drive-version {escape(item["version"])}</li>'
        for item in result["files"]
    )
    account = result["account"]
    return (
        f'<p><strong>Meta-annonskonto</strong> {escape(account["name"])} · {escape(account["id"])}</p>'
        f'<p><strong>Drive-mapp</strong> {escape(result["folder_name"])}</p>'
        f"<ul>{rows}</ul>"
    )


async def drive_form_confirmed(request, base_url, csrf):
    if (
        request.headers.get("origin") != base_url
        or request.headers.get("content-type", "").split(";")[0]
        != "application/x-www-form-urlencoded"
    ):
        return False
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1024:
            return False
        body.extend(chunk)
    try:
        fields = parse_qs(bytes(body).decode(), max_num_fields=2, strict_parsing=True)
    except ValueError:
        return False
    proofs = fields.get("csrf", [])
    confirms = fields.get("confirm", [])
    return (
        len(proofs) == len(confirms) == 1
        and hmac.compare_digest(proofs[0].encode(), csrf.encode())
        and confirms[0].strip().casefold() == "godkänn"
    )


def drive_result(result):
    received = len(result.get("uploaded", []))
    status = {
        "expired": "Förslaget har gått ut.",
        "executing": "Överföringen pågår.",
        "verified": "Bilderna är bekräftade i Meta-annonskontots bibliotek.",
        "submitted": "Meta har tagit emot videon. Begär bearbetningsstatus i Claude.",
        "failed": "Överföringen misslyckades.",
        "partial": "En del av överföringen bekräftades.",
        "unknown": "Hela överföringen kunde inte bekräftas.",
    }.get(result["status"], "Kontrollera status i Claude.")
    return (
        f"<p>{status}</p><p>Bekräftade filer: {received}.</p>"
        f"<p>{escape(result.get('message', ''))}</p>"
        "<p>Gå tillbaka till Claude och läs överföringens status för Meta-ID:n och videobearbetning.</p>"
    )


async def drive_upload_page(request):
    user, login = await browser_user(request)
    if login is not None:
        return login
    owner = user["owner"]
    plan_id = request.path_params["plan_id"]
    try:
        settings = meta_drive.policy()
        plan = await run_in_threadpool(
            lambda: meta_drive.read_plan(
                meta_drive.DriveStore(settings), owner, plan_id
            )
        )
        result = meta_drive.summary(plan)
        if result["status"] != "pending_approval":
            return page(drive_result(result), title=DRIVE_TITLE, user=user)
        csrf = csrf_token(plan, settings.approval_secret)
        if request.method == "POST":
            if not await drive_form_confirmed(request, settings.base_url, csrf):
                return page(
                    "Godkännandet kunde inte verifieras.",
                    403,
                    title=DRIVE_TITLE,
                    user=user,
                )
            result = await run_in_threadpool(
                meta_drive.submit, settings, owner, plan_id
            )
            return page(drive_result(result), title=DRIVE_TITLE, user=user)
        return page(
            "<section>"
            + drive_review(result)
            + "<p>Godkänn för att skicka just dessa filversioner till det valda Meta-annonskontots mediebibliotek.</p>"
            '<form method="post">'
            f'<input type="hidden" name="csrf" value="{csrf}">'
            '<p><label>Skriv Godkänn <input name="confirm" required autocomplete="off"></label></p>'
            "<button>Godkänn och överför</button></form></section>",
            title=DRIVE_TITLE,
            user=user,
        )
    except WriteBlocked as exc:
        return page(escape(str(exc)), 409, title=DRIVE_TITLE, user=user)
    except Exception:
        return page(
            "Överföringen kunde inte bekräftas. Läs status i Claude före ett nytt försök.",
            503,
            title=DRIVE_TITLE,
            user=user,
        )


def register_meta_image_routes(mcp):
    mcp.custom_route(uploads.PATH + "/{plan_id}", methods=["GET", "POST"])(upload_page)
    mcp.custom_route(uploads.APP_PATH + "/{plan_id}", methods=["OPTIONS", "POST"])(
        app_upload
    )
    mcp.custom_route(meta_drive.PATH + "/{plan_id}", methods=["GET", "POST"])(
        drive_upload_page
    )
