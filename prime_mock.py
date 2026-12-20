"""PRIME TEST add-on. Start with python prime_mock.py, one instance."""

import asyncio, json, os, time, secrets, threading, logging
from datetime import datetime, timezone, timedelta
from functools import lru_cache
from flask import request, jsonify
from telegram import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup
from telegram.ext import (
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ApplicationHandlerStop,
)
from telegram.error import RetryAfter, Forbidden
import main as host
import rasch_test as rt
import mock_pdf as pdf

TZ = timezone(timedelta(hours=5))
MENU = "🏆 Rasch imtihonlari"
WAIT = "Javoblar saqlandi. Admin testni yakunlagach, natija va PDF sertifikat bot orqali keladi."
LOCK = "Imtihon ochilgan. Kalit va test himoyalangan."


def init():
    host.init_db()
    rt.init_tables()
    with rt._db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS pm_exam(
          tid INTEGER PRIMARY KEY, owner INTEGER, started INTEGER, geo INTEGER, mode TEXT,
          finished INTEGER, stats TEXT);
        CREATE TABLE IF NOT EXISTS pm_jobs(
          tid INTEGER, uid INTEGER, kind TEXT, payload TEXT, tries INTEGER DEFAULT 0,
          due INTEGER DEFAULT 0, state TEXT DEFAULT 'ready', PRIMARY KEY(tid,uid,kind));
        CREATE INDEX IF NOT EXISTS pm_due ON pm_jobs(state,due);
        CREATE TRIGGER IF NOT EXISTS pm_end BEFORE INSERT ON rt_submissions
        WHEN EXISTS(SELECT 1 FROM pm_exam WHERE tid=NEW.test_id AND
          (finished IS NOT NULL OR unixepoch()>=started+10800))
        BEGIN SELECT RAISE(ABORT,'pm_closed'); END;
        CREATE TRIGGER IF NOT EXISTS pm_keys BEFORE UPDATE OF keys_json ON rt_tests
        WHEN EXISTS(SELECT 1 FROM pm_exam WHERE tid=OLD.id)
        BEGIN SELECT RAISE(ABORT,'pm_locked'); END;
        CREATE TRIGGER IF NOT EXISTS pm_keep BEFORE DELETE ON rt_tests
        WHEN EXISTS(SELECT 1 FROM pm_exam WHERE tid=OLD.id)
        BEGIN SELECT RAISE(ABORT,'pm_locked'); END;
        """.replace("unixepoch()", "CAST(strftime('%s','now') AS INTEGER)"))


def exam(c, t):
    return c.execute("SELECT * FROM pm_exam WHERE tid=?", (t,)).fetchone()


def expired(e):
    return e and (e["finished"] or time.time() >= e["started"] + 10800)


def start(c, t, u, geo, mode):
    if mode not in ("W", "R") or not 0 <= geo < 2**45:
        raise ValueError("Tanlov xato.")
    if (
        exam(c, t)
        or c.execute("SELECT 1 FROM rt_submissions WHERE test_id=?", (t,)).fetchone()
    ):
        raise ValueError("Faqat yangi, javob kelmagan testni ochish mumkin.")
    c.execute(
        "INSERT INTO pm_exam VALUES (?,?,?,?,?,NULL,NULL)",
        (t, u, int(time.time()), geo, mode),
    )


def grade(x):
    return next(
        (
            g
            for b, g in [
                (70, "A+"),
                (65, "A"),
                (60, "B+"),
                (55, "B"),
                (50, "C+"),
                (46, "C"),
            ]
            if x >= b
        ),
        "—",
    )


def calculate(c, e):
    t = e["tid"]
    subs = list(
        c.execute(
            """SELECT s.id,s.telegram_id,u.first_name,u.last_name,u.region
      FROM rt_submissions s LEFT JOIN users u ON s.telegram_id=u.telegram_id
      WHERE s.test_id=? ORDER BY s.id""",
            (t,),
        )
    )
    answers = {s["id"]: {} for s in subs}
    for sid, item, a, k in c.execute(
        """SELECT submission_id,item,answer,is_correct FROM rt_answers
       JOIN rt_submissions ON submission_id=rt_submissions.id WHERE test_id=?""",
        (t,),
    ):
        answers[sid][item] = (bool((a or "").strip()), k)
    n = len(subs)
    if not n:
        return [], []
    matrix = [[v[i][1] for i in rt.ITEMS] for v in answers.values()]
    bs = rt.estimate_difficulties(matrix)
    stats = []
    for j, i in enumerate(rt.ITEMS):
        k = sum(row[j] for row in matrix)
        stats.append(
            dict(
                item=i,
                answered=sum(v[i][0] for v in answers.values()),
                correct=k,
                b=bs[j],
                w=1 + (n - k + 0.5) / (n + 1),
                geo=bool(e["geo"] & (1 << (int(i.rstrip("ab")) - 1))),
            )
        )
    scale = 75 / sum(x["w"] for x in stats)
    for x in stats:
        x["w"] *= scale

    @lru_cache(None)
    def rasch(raw):
        if raw in (0, 55):
            return 75 if raw else 0
        return min(
            75, max(0, rt.SCALE_CENTER + rt.SCALE_UNIT * rt._theta_for_raw(raw, bs))
        )

    rows = []
    for s, bits in zip(subs, matrix):
        r = dict(s)
        raw = sum(bits)
        earned = [k * (x["w"] if e["mode"] == "W" else 1) for k, x in zip(bits, stats)]
        total = round(sum(earned) if e["mode"] == "W" else rasch(raw), 2)
        geo = round(
            total
            * sum(v for v, x in zip(earned, stats) if x["geo"])
            / (sum(earned) or 1),
            2,
        )
        ratio = min(1, total / 65)
        for field in ("first_name", "last_name", "region"):
            r[field] = " ".join((r[field] or "—").split())[:100]
        r.update(
            raw=raw,
            bits=bits,
            score=total,
            geo=geo,
            alg=round(total - geo, 2),
            level=grade(total),
            pct=100 * ratio,
            d1=11 + 93 * ratio if total >= 46 else 0,
            d2=11 + 63 * ratio if total >= 46 else 0,
            code=secrets.token_hex(8).upper(),
        )
        rows.append(r)
    rows.sort(key=lambda r: -r["score"])
    for j, r in enumerate(rows):
        r["rank"] = (
            rows[j - 1]["rank"] if j and rows[j - 1]["score"] == r["score"] else j + 1
        )
    return rows, stats


def finish(c, t, u):
    e = exam(c, t)
    if not e:
        raise ValueError("Test hali ochilmagan.")
    if e["owner"] != u:
        raise ValueError("Testni faqat uni ochgan admin yakunlay oladi.")
    if e["finished"] is not None:
        raise ValueError("Bu test allaqachon yakunlangan.")
    rows, stats = calculate(c, e)
    c.execute(
        "UPDATE pm_exam SET finished=?,stats=? WHERE tid=?",
        (int(time.time()), json.dumps(stats), t),
    )
    jobs = [(t, u, "admin", "{}")]
    for r in rows:
        jobs.extend(
            (t, r["telegram_id"], kind, json.dumps(r) if kind == "text" else "{}")
            for kind in ("text", "pdf")
        )
    c.executemany("INSERT INTO pm_jobs(tid,uid,kind,payload) VALUES(?,?,?,?)", jobs)


def label(i):
    return i[:-1] + "." + i[-1].upper() if i[-1] in "ab" else i


def notice(title, r):
    return (
        f"Assalomu alaykum, {r['first_name']} {r['last_name']}!\n\nYangi natijalar e’lon qilindi.\n"
        f"{title} • Matematika\n• Umumiy ball: {r['score']:.2f} / 75\n• To‘g‘ri javoblar: {r['raw']} / 55\n"
        f"• Daraja: {r['level']}   • O‘rin: {r['rank']}\nSinov natijasi saqlandi.\n"
        "🔔 https://t.me/Matematika_prime\nOmad tilaymiz!\nSizning javoblaringiz:\n"
        + "\n".join(
            f"• Savol {label(i)}: {'✅' if ok else '❌'}"
            for i, ok in zip(rt.ITEMS, r["bits"])
        )
    )


def prepare(job):
    t, u, kind = job
    with rt._db() as c:
        e = exam(c, t)
        title = c.execute("SELECT title FROM rt_tests WHERE id=?", (t,)).fetchone()[0]
        date = datetime.fromtimestamp(e["finished"], TZ).strftime("%d.%m.%Y")
        if kind == "admin":
            if not host.is_admin(u) or e["owner"] != u:
                raise ValueError("admin")
            rows = [
                json.loads(x[0])
                for x in c.execute(
                    "SELECT payload FROM pm_jobs WHERE tid=? AND kind='text' ORDER BY rowid",
                    (t,),
                )
            ]
            return pdf.report(title, date, e["mode"], rows, json.loads(e["stats"]))
        r = json.loads(
            c.execute(
                "SELECT payload FROM pm_jobs WHERE tid=? AND uid=? AND kind='text'",
                (t, u),
            ).fetchone()[0]
        )
    return (
        notice(title, r)
        if kind == "text"
        else pdf.certificate(title, date, e["mode"], r)
    )


async def deliver(bot):
    with rt._db() as c:
        job = c.execute(
            """SELECT tid,uid,kind FROM pm_jobs j WHERE state='ready' AND due<=?
          AND (kind!='pdf' OR NOT EXISTS(SELECT 1 FROM pm_jobs p WHERE p.tid=j.tid AND p.uid=j.uid
          AND p.kind='text' AND p.state='ready')) ORDER BY kind='admin' DESC,rowid LIMIT 1""",
            (time.time(),),
        ).fetchone()
    if not job:
        return 1
    t, u, kind = job
    state, delay, pause = "sent", 0, 0.1
    try:
        content = await asyncio.to_thread(prepare, tuple(job))
        if kind == "text":
            await bot.send_message(chat_id=u, text=content)
        else:
            name = (
                f"{t}-MOCK_natijalari.pdf" if kind == "admin" else f"sertifikat-{t}.pdf"
            )
            await bot.send_document(
                chat_id=u, document=content, filename=name, write_timeout=90
            )
    except RetryAfter as err:
        state, delay, pause = "ready", err.retry_after + 1, err.retry_after + 1
    except Forbidden:
        state = "failed"
    except Exception as err:
        logging.warning("MOCK %s %s: %s", t, kind, type(err).__name__)
        state, delay = "ready", 15
    with rt._db() as c:
        c.execute(
            """UPDATE pm_jobs SET state=CASE WHEN ?='ready' AND tries>=4 AND ?=1 THEN 'failed' ELSE ? END,
        tries=tries+?,due=? WHERE tid=? AND uid=? AND kind=?""",
            (
                state,
                int(pause < 1),
                state,
                int(pause < 1),
                int(time.time() + delay),
                t,
                u,
                kind,
            ),
        )
    return pause


async def worker(bot):
    while True:
        try:
            await asyncio.sleep(await deliver(bot))
        except Exception as err:
            logging.warning("MOCK queue %s", type(err).__name__)
            await asyncio.sleep(3)


def button(text, data):
    return InlineKeyboardButton(text, callback_data="pm:" + data)


def screen(u, data):
    with rt._db() as c:
        c.execute("BEGIN IMMEDIATE")
        act, n, *args = data.split(":")
        t = int(n)
        if act == "list":
            tests = rt.list_tests(c)
            keys = [
                [button(f"{x['title']} · {x['n']} ta", f"view:{x['id']}")]
                for x in tests[t : t + 8]
            ]
            nav = []
            if t:
                nav.append(button("‹ Oldingi", f"list:{max(0,t-8)}"))
            if t + 8 < len(tests):
                nav.append(button("Keyingi ›", f"list:{t+8}"))
            if nav:
                keys.append(nav)
            return (
                "🏆 Rasch imtihonlari\n/admin orqali Rasch test yarating. Kodni tarqatishdan oldin shu yerda testni oching.",
                InlineKeyboardMarkup(keys) if keys else None,
            )
        test = c.execute("SELECT * FROM rt_tests WHERE id=?", (t,)).fetchone()
        if not test:
            raise ValueError("Test topilmadi.")
        title = test["title"]
        e = exam(c, t)
        if e and e["owner"] != u:
            raise ValueError("Bu imtihonni boshqa admin ochgan.")
        if act == "open":
            start(c, t, u, int(args[0]), args[1])
        elif act == "end":
            finish(c, t, u)
        elif act == "retry" and e and e["finished"]:
            c.execute(
                "UPDATE pm_jobs SET state='ready',tries=0,due=0 WHERE tid=? AND state='failed'",
                (t,),
            )
        e = exam(c, t)
        keys = []
        count = c.execute(
            "SELECT count(*) FROM rt_submissions WHERE test_id=?", (t,)
        ).fetchone()[0]
        msg = f"{title}  •  Kod {test['access_code']}\nTopshirganlar soni: {count}\n"
        if not e and not count:
            mask, mode = (int(args[0]), args[1]) if args else (0, "W")
            msg += "\nGeometriya savollarini belgilang. Qolganlari algebra. 36–45 da ikkala qism birga tanlanadi.\n"
            msg += (
                "Kamroq yechilgan band ko‘proq ball beradi."
                if mode == "W"
                else "Rasch 1PL. Teng to‘g‘ri javoblar soni teng ball beradi."
            )
            for i in range(0, 45, 5):
                keys.append(
                    [
                        button(
                            ("✓" if mask & (1 << j) else "") + str(j + 1),
                            f"set:{t}:{mask^(1<<j)}:{mode}",
                        )
                        for j in range(i, i + 5)
                    ]
                )
            keys.append(
                [
                    button(("● " if mode == m else "") + txt, f"set:{t}:{mask}:{m}")
                    for m, txt in [("W", "Vaznli"), ("R", "Rasch 1PL")]
                ]
            )
            keys.append([button("▶ Testni ochish · 3 soat", f"open:{t}:{mask}:{mode}")])
        elif not e:
            msg += "Javoblar mavjud. Yangi test yarating."
        elif e["finished"]:
            msg += "\nYakunlandi. Xabar va PDFlar holati\n"
            for k, label_text in [
                ("admin", "Admin PDF"),
                ("text", "Xabar"),
                ("pdf", "Sertifikat"),
            ]:
                d = dict(
                    c.execute(
                        "SELECT state,count(*) FROM pm_jobs WHERE tid=? AND kind=? GROUP BY state",
                        (t, k),
                    )
                )
                msg += f"{label_text} · yuborildi {d.get('sent',0)}, navbatda {d.get('ready',0)}, xato {d.get('failed',0)}\n"
            keys.append([button("Xatolarni qayta yuborish", f"retry:{t}")])
        else:
            deadline = datetime.fromtimestamp(e["started"] + 10800, TZ)
            msg += f"\n{pdf.MODES[e['mode']]}\nMuddat: {deadline:%d.%m.%Y %H:%M:%S} (Toshkent)\n"
            msg += (
                "Javoblar qabuli tugadi."
                if expired(e)
                else "Ochiq. Testni istalgan payt yakunlashingiz mumkin. Shunda javoblar qabuli darhol yopiladi."
            )
            keys.append([button("🏁 Testni yakunlash", f"end:{t}")])
        keys.append([button("‹ Testlar", "list:0"), button("Yangilash", f"view:{t}")])
        return msg, InlineKeyboardMarkup(keys)


async def manage(update, ctx):
    q = update.callback_query
    u = update.effective_user.id
    if update.effective_chat.id != u or not host.is_admin(u):
        if q:
            await q.answer("Faqat admin uchun.", show_alert=True)
        else:
            await update.effective_message.reply_text(
                "Faqat adminning shaxsiy chatida."
            )
        raise ApplicationHandlerStop
    try:
        msg, keys = await asyncio.to_thread(screen, u, q.data[3:] if q else "list:0")
        if q:
            if q.message.text == msg and q.message.reply_markup == keys:
                await q.answer("Ma’lumot o‘zgarmadi.")
            else:
                await q.answer()
                await q.edit_message_text(msg, reply_markup=keys)
        else:
            await update.effective_message.reply_text(msg, reply_markup=keys)
    except ValueError as err:
        if q:
            await q.answer(str(err), show_alert=True)
        else:
            raise
    raise ApplicationHandlerStop


class Closed(Exception):
    pass


def install():
    init()
    old_menu, old_register = host.admin_keyboard, rt.register

    def menu():
        return ReplyKeyboardMarkup(
            [*old_menu().keyboard[:-1], [MENU], old_menu().keyboard[-1]],
            resize_keyboard=True,
        )

    host.admin_keyboard = menu
    old_dict, old_text, old_submit = rt.result_dict, rt._result_text, rt._submit

    def result(c, test, sub):
        if exam(c, test["id"]):
            return {"pending": True}
        return old_dict(c, test, sub)

    def result_text(c, test, sub, name):
        return WAIT if exam(c, test["id"]) else old_text(c, test, sub, name)

    def submit(c, test, tg_id, answers):
        if not c.in_transaction:
            c.execute("BEGIN IMMEDIATE")
        if expired(exam(c, test["id"])):
            raise Closed
        try:
            return old_submit(c, test, tg_id, answers)
        except rt.sqlite3.IntegrityError as err:
            if "pm_closed" in str(err):
                raise Closed from err
            raise

    rt.result_dict, rt._result_text, rt._submit = result, result_text, submit
    old_callback = rt.on_callback

    async def callback(update, ctx):
        try:
            await old_callback(update, ctx)
        except Closed:
            await update.callback_query.answer("Test vaqti tugagan.", show_alert=True)

    rt.on_callback = callback

    @host.app.errorhandler(Closed)
    def closed(err):
        return jsonify(ok=False, error="Test vaqti tugagan."), 409

    @host.app.before_request
    def guard():
        ep = request.endpoint
        if ep not in (
            "rasch_web.api_admin_save",
            "rasch_web.api_admin_delete",
            "rasch_web.api_save",
            "rasch_web.api_submit",
            "rasch_web.sheet",
        ):
            return
        tid = (request.view_args or {}).get("tid")
        if ep == "rasch_web.api_admin_save":
            tid = (request.get_json(silent=True) or {}).get("tid")
        if not isinstance(tid, (str, int)) or not str(tid).isdigit():
            return
        with rt._db() as c:
            e = exam(c, tid)
            if e and "admin" in ep:
                return jsonify(ok=False, error=LOCK), 409
            if expired(e):
                if ep == "rasch_web.sheet":
                    return "Test vaqti tugagan. Natija Telegram orqali yuboriladi."
                return closed(None)

    @host.app.after_request
    def pending(resp):
        if request.endpoint == "rasch_web.sheet" and resp.mimetype == "text/html":
            marker = "function showResult(res) {"
            resp.set_data(
                resp.get_data(as_text=True).replace(
                    marker,
                    marker
                    + """ if(res.pending){document.querySelector('#app').innerHTML='<div class="panel">"""
                    + WAIT
                    + """</div>';return;}""",
                )
            )
        return resp

    old_delete = rt.cmd_rdelete

    async def delete(update, ctx):
        if ctx.args and host.is_admin(update.effective_user.id):
            with rt._db() as c:
                test = rt._find_test(c, ctx.args[0])
                if test and exam(c, test["id"]):
                    await update.message.reply_text(LOCK)
                    return
        await old_delete(update, ctx)

    rt.cmd_rdelete = delete

    def register(app, **kwargs):
        old_register(app, **kwargs)
        app.add_handler(CommandHandler("mock", manage), group=-5)
        app.add_handler(MessageHandler(filters.Text([MENU]), manage), group=-5)
        app.add_handler(CallbackQueryHandler(manage, pattern="^pm:"), group=-5)

        async def launch(a):
            a.bot_data["pm_worker"] = asyncio.create_task(worker(a.bot))

        async def stop(a):
            a.bot_data["pm_worker"].cancel()

        app.post_init, app.post_stop = launch, stop

    rt.register = register


if __name__ == "__main__":
    if not os.getenv("BOT_TOKEN", "").strip():
        raise SystemExit("Render Environment: BOT_TOKEN kiriting.")
    install()
    from waitress import serve

    threading.Thread(
        target=serve,
        args=(host.app,),
        kwargs={"host": "0.0.0.0", "port": int(os.getenv("PORT", 5000))},
        daemon=True,
    ).start()
    host.run_bot()
