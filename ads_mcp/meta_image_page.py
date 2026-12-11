"""Browser file selection and approval for Meta image library uploads."""

import hmac
from html import escape

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from ads_mcp import meta_images as uploads
from ads_mcp.connections import page
from ads_mcp.write_approval import browser_user, csrf_token
from ads_mcp.write_policy import WriteBlocked
from ads_mcp.write_store import check_plan

TITLE = "Ladda upp bilder till Meta"


async def read_files(request, csrf):
    async def bounded_body():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > uploads.MAX_TOTAL_BYTES + 32 * 1024:
                raise MultiPartException("Body too large")
            yield chunk

    form = await MultiPartParser(
        request.headers,
        bounded_body(),
        max_files=uploads.MAX_FILES,
        max_fields=2,
        max_part_size=1024,
    ).parse()
    try:
        proofs = form.getlist("csrf")
        approval = form.getlist("confirm")
        files = form.getlist("images")
        if (
            len(proofs) != 1
            or not isinstance(proofs[0], str)
            or not hmac.compare_digest(proofs[0].encode(), csrf.encode())
            or len(approval) != 1
            or not isinstance(approval[0], str)
            or approval[0].strip().casefold() != "godkänn"
        ):
            raise WriteBlocked("Skriv Godkänn för att skicka de valda bilderna.")
        if not files or any(
            not isinstance(file, UploadFile) or not file.filename for file in files
        ):
            raise WriteBlocked("Välj minst en JPG- eller PNG-bild.")
        return [
            (file.filename, await file.read(uploads.MAX_BYTES + 1)) for file in files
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
        uploads.connection(user["email"], account["id"])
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


def register_meta_image_routes(mcp):
    mcp.custom_route(uploads.PATH + "/{plan_id}", methods=["GET", "POST"])(upload_page)
