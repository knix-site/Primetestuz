"""Rasch test mini ilovasi (Telegram Web App) uchun Flask marshrutlari.

Oqim:
  /rasch/                      - test kodini so'raydi
  /rasch/test/<id>?tc=KOD      - javoblar varaqasi (yoki topshirilgan bo'lsa natija)
  /rasch/api/<id>/save         - javoblarni avtomatik saqlash
  /rasch/api/<id>/submit       - testni yakunlash va natijani olish

Foydalanuvchi mavjud sayt kabi tg_id + key bilan tanitiladi.
"""

import json
import os
import traceback

from flask import (
    Blueprint,
    Response,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from markupsafe import escape
from werkzeug.exceptions import HTTPException

import rasch_test as rt

_HERE = os.path.dirname(os.path.abspath(__file__))

# Shablonlar `templates/` papkasida bo'lsa ham, rasch_web.py bilan bir papkada
# (GitHub'ga papkasiz yuklangan bo'lsa) ham topiladi.
bp = Blueprint("rasch_web", __name__, url_prefix="/rasch", template_folder=_HERE)
_hooks: dict = {}
VERSION = "rasch-miniapp-v4"


@bp.route("/ping")
def ping():
    """Tashxis: brauzerda /rasch/ping ni oching. Maxfiy ma'lumot ko'rsatilmaydi."""
    info: dict = {"version": VERSION, "base_dir": _HERE}
    info["files"] = {
        name: next((p for p in (os.path.join(_HERE, "templates", name), os.path.join(_HERE, name)) if os.path.exists(p)), None)
        for name in ("rasch_code.html", "rasch_sheet.html", "rasch_keypad.html", "rasch_admin.html", "rasch_admin_new.html")
    }
    info["css"] = next(
        (p for p in (os.path.join(_HERE, "static", "rasch.css"), os.path.join(_HERE, "rasch.css")) if os.path.exists(p)),
        None,
    )
    try:
        with rt._db() as c:
            info["tables"] = sorted(
                r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'rt_%'").fetchall()
            )
            info["rasch_tests"] = c.execute("SELECT COUNT(*) FROM rt_tests").fetchone()[0]
            info["users"] = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    except Exception as e:  # noqa: BLE001
        info["db_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    return jsonify(info)


@bp.route("/rasch.css")
def css():
    """Uslub faylini `static/rasch.css` yoki rasch_web.py yonidan beradi."""
    for path in (
        os.path.join(_HERE, "static", "rasch.css"),
        os.path.join(_HERE, "rasch.css"),
    ):
        if os.path.exists(path):
            resp = send_file(path, mimetype="text/css")
            resp.headers["Cache-Control"] = "public, max-age=300"
            return resp
    return Response("/* rasch.css topilmadi */", mimetype="text/css", status=404)


@bp.errorhandler(Exception)
def _on_error(e):
    """Xatoni logga yozadi va mini ilovada sababini ko'rsatadi (tashxis uchun)."""
    if isinstance(e, HTTPException):
        return e
    traceback.print_exc()
    msg = f"{type(e).__name__}: {str(e)[:300]}"
    if request.path.startswith("/rasch/api/"):
        return jsonify(ok=False, error=msg), 500
    html = (
        '<!doctype html><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<body style="font-family:system-ui,sans-serif;padding:20px;line-height:1.5">'
        f"<h2>⚠️ Rasch test: xatolik ({VERSION})</h2>"
        "<p>Sahifani ochib bo'lmadi. Quyidagi matnni adminga yuboring:</p>"
        f'<pre style="white-space:pre-wrap;background:#f3f4f6;padding:12px;border-radius:10px">{escape(msg)}</pre>'
        "</body>"
    )
    return make_response(html, 500)


def register(app, *, is_valid_user, upsert_user, bot_token: str = "") -> None:
    _hooks.update(is_valid_user=is_valid_user, upsert_user=upsert_user, bot_token=bot_token)
    app.register_blueprint(bp)


def _user(tg_id, key, fn="", ln="", rg=""):
    if not tg_id or not key:
        return None
    user = _hooks["is_valid_user"](tg_id, key)
    if not user and fn and ln and rg:
        _hooks["upsert_user"](
            telegram_id=tg_id, first_name=fn, last_name=ln, region=rg, access_key=key
        )
        user = _hooks["is_valid_user"](tg_id, key)
    return user


def _no_cache(resp):
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    return resp


@bp.route("/")
def home():
    tg_id = request.args.get("tg_id", type=int)
    key = request.args.get("key", default="", type=str)
    fn = request.args.get("fn", default="", type=str).strip()
    ln = request.args.get("ln", default="", type=str).strip()
    rg = request.args.get("rg", default="", type=str).strip()
    code = request.args.get("code", default="", type=str).strip().upper()

    user = _user(tg_id, key, fn, ln, rg)
    if not user:
        return _no_cache(
            make_response(
                render_template(
                    "rasch_code.html",
                    user=None,
                    tg_id="",
                    key="",
                    code="",
                    error="Avval Telegram botda /start orqali ro'yxatdan o'ting, so'ng «🎯 Rasch test» tugmasini bosing.",
                )
            )
        )

    error = ""
    if code:
        with rt._db() as c:
            test = c.execute("SELECT id, access_code FROM rt_tests WHERE access_code = ?", (code,)).fetchone()
        if test:
            return redirect(url_for("rasch_web.sheet", tid=test["id"], tg_id=tg_id, key=key, tc=test["access_code"]))
        error = "Test kodi noto'g'ri yoki test topilmadi."

    return _no_cache(
        make_response(
            render_template("rasch_code.html", user=user, tg_id=tg_id, key=key, code=code, error=error)
        )
    )


@bp.route("/test/<int:tid>")
def sheet(tid: int):
    tg_id = request.args.get("tg_id", type=int)
    key = request.args.get("key", default="", type=str)
    tc = request.args.get("tc", default="", type=str).strip().upper()

    user = _user(tg_id, key)
    if not user:
        return redirect(url_for("rasch_web.home"))

    with rt._db() as c:
        test = c.execute("SELECT * FROM rt_tests WHERE id = ?", (tid,)).fetchone()
        if not test or tc != test["access_code"]:
            return redirect(url_for("rasch_web.home", tg_id=tg_id, key=key, code=tc or "-"))

        sub = c.execute(
            "SELECT * FROM rt_submissions WHERE test_id = ? AND telegram_id = ?", (tid, tg_id)
        ).fetchone()
        result, answers = None, {}
        if sub:
            result = rt.result_dict(c, test, sub)
        else:
            draft = rt._load_draft(c, tid, tg_id)
            answers = rt.sanitize_answers(draft["answers"]) if draft else {}

    cfg = {
        "tid": tid,
        "title": test["title"],
        "tg_id": tg_id,
        "key": key,
        "tc": tc,
        "items": rt.web_items(),
        "answers": answers,
        "result": result,
        "saveUrl": url_for("rasch_web.api_save", tid=tid),
        "submitUrl": url_for("rasch_web.api_submit", tid=tid),
        "homeUrl": url_for("rasch_web.home", tg_id=tg_id, key=key),
    }
    return _no_cache(make_response(render_template("rasch_sheet.html", cfg=cfg, title=test["title"])))


def _api_context(tid: int):
    """JSON so'rovni tekshiradi. (user, test, tg_id, data, error_response) qaytaradi."""
    data = request.get_json(silent=True) or {}
    try:
        tg_id = int(data.get("tg_id"))
    except (TypeError, ValueError):
        return None, None, None, data, (jsonify(ok=False, error="Noto'g'ri so'rov."), 400)
    key = str(data.get("key") or "")
    tc = str(data.get("tc") or "").strip().upper()
    user = _user(tg_id, key)
    if not user:
        return None, None, None, data, (jsonify(ok=False, error="Ruxsat yo'q. Mini ilovani botdan qayta oching."), 403)
    return user, tg_id, tc, data, None


@bp.route("/api/<int:tid>/save", methods=["POST"])
def api_save(tid: int):
    user, tg_id, tc, data, err = _api_context(tid)
    if err:
        return err
    with rt._db() as c:
        test = c.execute("SELECT * FROM rt_tests WHERE id = ?", (tid,)).fetchone()
        if not test or test["access_code"] != tc:
            return jsonify(ok=False, error="Test topilmadi."), 404
        if c.execute(
            "SELECT 1 FROM rt_submissions WHERE test_id = ? AND telegram_id = ?", (tid, tg_id)
        ).fetchone():
            return jsonify(ok=False, error="Test allaqachon topshirilgan.", submitted=True), 409
        answers = rt.sanitize_answers(data.get("answers"))
        rt.save_draft_answers(c, tid, tg_id, answers)
    return jsonify(ok=True, answered=len(answers))


@bp.route("/api/<int:tid>/submit", methods=["POST"])
def api_submit(tid: int):
    user, tg_id, tc, data, err = _api_context(tid)
    if err:
        return err
    with rt._db() as c:
        test = c.execute("SELECT * FROM rt_tests WHERE id = ?", (tid,)).fetchone()
        if not test or test["access_code"] != tc:
            return jsonify(ok=False, error="Test topilmadi."), 404
        result = rt.submit_answers(c, test, tg_id, data.get("answers"))
    return jsonify(ok=True, result=result)


# --------------------------------------------------------------------------- #
# Admin: test yaratish / tahrirlash / natijalar
# --------------------------------------------------------------------------- #
def _admin(tg_id, key, fn="", ln="", rg=""):
    user = _user(tg_id, key, fn, ln, rg)
    if not user or not rt._deps["is_admin"](tg_id):
        return None
    return user


def _denied_page(msg="Bu sahifa faqat adminlar uchun."):
    return _no_cache(
        make_response(render_template("rasch_code.html", user=None, tg_id="", key="", code="", error=msg))
    )


def _admin_args():
    return (
        request.args.get("tg_id", type=int),
        request.args.get("key", default="", type=str),
        request.args.get("fn", default="", type=str).strip(),
        request.args.get("ln", default="", type=str).strip(),
        request.args.get("rg", default="", type=str).strip(),
    )


@bp.route("/admin")
def admin_home():
    tg_id, key, fn, ln, rg = _admin_args()
    user = _admin(tg_id, key, fn, ln, rg)
    if not user:
        return _denied_page()
    with rt._db() as c:
        tests = rt.list_tests(c)
    cfg = {
        "tg_id": tg_id,
        "key": key,
        "tests": tests,
        "min_students": rt.MIN_STUDENTS,
        "newUrl": url_for("rasch_web.admin_new", tg_id=tg_id, key=key),
        "api": {
            "delete": url_for("rasch_web.api_admin_delete", tid=0),
            "calibrate": url_for("rasch_web.api_admin_calibrate", tid=0),
            "excel": url_for("rasch_web.api_admin_excel", tid=0),
        },
    }
    for t in tests:
        t["editUrl"] = url_for("rasch_web.admin_new", tg_id=tg_id, key=key, tid=t["id"])
        t["downloadUrl"] = url_for("rasch_web.admin_download", tid=t["id"], tg_id=tg_id, key=key)
    return _no_cache(make_response(render_template("rasch_admin.html", cfg=cfg)))


@bp.route("/admin/new")
def admin_new():
    tg_id, key, fn, ln, rg = _admin_args()
    user = _admin(tg_id, key, fn, ln, rg)
    if not user:
        return _denied_page()
    tid = request.args.get("tid", type=int)
    name, mc, written = "", {}, {}
    if tid:
        with rt._db() as c:
            t = c.execute("SELECT * FROM rt_tests WHERE id = ?", (tid,)).fetchone()
        if not t:
            return redirect(url_for("rasch_web.admin_home", tg_id=tg_id, key=key))
        keys = json.loads(t["keys_json"])
        name = t["title"][2:] if t["title"].startswith("R-") else t["title"]
        for it in rt.ITEMS:
            (written if rt.item_kind(it) == "text" else mc)[it] = keys.get(it, "")
    cfg = {
        "tg_id": tg_id,
        "key": key,
        "tid": tid,
        "name": name,
        "mc": mc,
        "written": written,
        "items": rt.web_items(),
        "saveUrl": url_for("rasch_web.api_admin_save"),
        "previewUrl": url_for("rasch_web.api_admin_preview"),
        "listUrl": url_for("rasch_web.admin_home", tg_id=tg_id, key=key),
        "newUrl": url_for("rasch_web.admin_new", tg_id=tg_id, key=key),
    }
    return _no_cache(make_response(render_template("rasch_admin_new.html", cfg=cfg)))


def _admin_json():
    data = request.get_json(silent=True) or {}
    try:
        tg_id = int(data.get("tg_id"))
    except (TypeError, ValueError):
        return None, data, (jsonify(ok=False, error="Noto'g'ri so'rov."), 400)
    if not _admin(tg_id, str(data.get("key") or "")):
        return None, data, (jsonify(ok=False, error="Admin huquqi yo'q. Mini ilovani botdan qayta oching."), 403)
    return tg_id, data, None


@bp.route("/api/admin/preview", methods=["POST"])
def api_admin_preview():
    tg_id, data, err = _admin_json()
    if err:
        return err
    texts = data.get("texts")
    out = {}
    if isinstance(texts, dict):
        for k, v in list(texts.items())[:60]:
            out[str(k)] = rt.preview_key(str(v))
    return jsonify(ok=True, results=out)


@bp.route("/api/admin/save", methods=["POST"])
def api_admin_save():
    tg_id, data, err = _admin_json()
    if err:
        return err
    keys, msg = rt.validate_keys(data.get("mc"), data.get("written"))
    if keys is None:
        return jsonify(ok=False, error=msg), 400
    tid = data.get("tid")
    with rt._db() as c:
        if tid:
            t = c.execute("SELECT * FROM rt_tests WHERE id = ?", (int(tid),)).fetchone()
            if not t:
                return jsonify(ok=False, error="Test topilmadi."), 404
            changed = rt.update_test_keys(c, t["id"], keys)
            return jsonify(ok=True, id=t["id"], title=t["title"], code=t["access_code"], updated=True, regraded=changed)
        t, msg = rt.create_test(c, str(data.get("name") or ""), keys)
        if t is None:
            return jsonify(ok=False, error=msg), 400
        return jsonify(ok=True, id=t["id"], title=t["title"], code=t["access_code"], updated=False, regraded=0)


def _admin_test(tid: int, c):
    return c.execute("SELECT * FROM rt_tests WHERE id = ?", (tid,)).fetchone()


@bp.route("/api/admin/<int:tid>/delete", methods=["POST"])
def api_admin_delete(tid: int):
    tg_id, data, err = _admin_json()
    if err:
        return err
    with rt._db() as c:
        t = _admin_test(tid, c)
        if not t:
            return jsonify(ok=False, error="Test topilmadi."), 404
        rt.delete_test(c, tid)
    return jsonify(ok=True)


@bp.route("/api/admin/<int:tid>/calibrate", methods=["POST"])
def api_admin_calibrate(tid: int):
    tg_id, data, err = _admin_json()
    if err:
        return err
    with rt._db() as c:
        t = _admin_test(tid, c)
        if not t:
            return jsonify(ok=False, error="Test topilmadi."), 404
        info = rt.calibrate(c, tid, min_students=10)
    if not info:
        return jsonify(ok=False, error="Kalibrlash uchun kamida 10 ta topshiruv kerak."), 400
    return jsonify(ok=True, n=info["n"], warn=info["n"] < rt.MIN_STUDENTS)


@bp.route("/api/admin/<int:tid>/excel", methods=["POST"])
def api_admin_excel(tid: int):
    """Excel faylni adminning Telegram chatiga yuboradi (mini ilovada yuklab olishdan ishonchliroq)."""
    tg_id, data, err = _admin_json()
    if err:
        return err
    token = _hooks.get("bot_token")
    if not token or token == "TOKENNI_BU_YERGA_QOYING":
        return jsonify(ok=False, error="BOT_TOKEN sozlanmagan."), 500
    with rt._db() as c:
        t = _admin_test(tid, c)
        if not t:
            return jsonify(ok=False, error="Test topilmadi."), 404
        stream, name, n, has_rasch = rt.build_results_workbook(c, t)
    if stream is None:
        return jsonify(ok=False, error=name), 400

    import asyncio

    from telegram import Bot, InputFile

    async def _send():
        await Bot(token=token).send_document(
            chat_id=tg_id,
            document=InputFile(stream, filename=name),
            caption=f"📊 {t['title']}: {n} ta ishtirokchi" + ("" if has_rasch else "\nRasch ball hali hisoblanmadi."),
        )

    try:
        asyncio.run(_send())
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        return jsonify(ok=False, error=f"Telegramga yuborib bo'lmadi ({type(e).__name__}). «Yuklab olish» tugmasidan foydalaning."), 502
    return jsonify(ok=True)


@bp.route("/admin/<int:tid>/results.xlsx")
def admin_download(tid: int):
    tg_id, key, fn, ln, rg = _admin_args()
    if not _admin(tg_id, key, fn, ln, rg):
        return _denied_page()
    with rt._db() as c:
        t = _admin_test(tid, c)
        if not t:
            return redirect(url_for("rasch_web.admin_home", tg_id=tg_id, key=key))
        stream, name, n, has_rasch = rt.build_results_workbook(c, t)
    if stream is None:
        return _denied_page(name)
    return send_file(
        stream,
        as_attachment=True,
        download_name=name,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
