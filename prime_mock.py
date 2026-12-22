"""PRIME TEST add-on. Start with python prime_mock.py, one instance."""

import asyncio, json, os, time, secrets, threading, logging
from datetime import datetime, timezone, timedelta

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

# Fixed scale for the legacy modes only.
SCALE_CENTER, SCALE_UNIT, SCALE_MAX = 50.0, 12.5, 75.0
METHOD_LABELS = {
    "A": "Admin rasch • savol qiyinligi bo‘yicha vaznli sinov bali",
    "AN": "Admin rasch • bitta ishtirokchi yoki teng vaznli natijalar. Ball va daraja hisoblanmadi.",
    "AX": "Admin rasch • savol qiyinligi aniqlanmadi. Ball va daraja hisoblanmadi.",
    "S": "MOCK • 1 000 ta sun’iy natija bilan taqqoslangan sinov bali",
    "M": "BMBA formulasi • Rasch 1PL • guruh bo‘yicha sinov bali",
    "MN": "Bitta ishtirokchi yoki hammaning to‘g‘ri javoblari soni teng. T-ball va daraja hisoblanmadi.",
    "MX": "Savol qiyinligini hisoblashda barqaror yechim topilmadi. T-ball va daraja hisoblanmadi.",
    # Keep historical messages readable on delivery retries.
    "ME": "BMBA formulasi • taxminiy sinov bali, savollar teng qiyinlikda",
    "MF": "Guruhda farq yo‘q yoki qatnashchi bitta. Taxminiy ball (0–75), Z hisoblanmadi.",
}
# Older PDF templates look up mode names here. No template change required.
pdf.MODES.update(METHOD_LABELS)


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
    if mode not in ("W", "R", "T", "V", "M", "S", "A") or not 0 <= geo < 2**45:
        raise ValueError("Tanlov xato.")
    if (
        exam(c, t)
        or c.execute("SELECT 1 FROM rt_submissions WHERE test_id=?", (t,)).fetchone()
    ):
        raise ValueError("Faqat yangi, javob kelmagan testni ochish mumkin.")
    c.execute(
        "INSERT INTO pm_exam VALUES (?,?,?,?,?,NULL,NULL)",
        (t, u, int(time.time()), geo, mode if mode in ("M", "V", "S", "A") else "T"),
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
        "NC",
    )


def score_matrix(matrix, mode="T"):
    """Return item logits and a raw-score lookup for one complete common form."""
    from math import exp
    from statistics import fmean, stdev

    if mode == "A":
        raise ValueError("Admin rasch uchun har bir javob alohida hisoblanadi.")
    n, width = len(matrix), len(rt.ITEMS)
    if any(len(row) != width or any(x not in (0, 1) for x in row) for row in matrix):
        raise ValueError("55 ta bandning to‘liq javoblari kerak.")
    totals = [sum(row) for row in matrix]
    if not totals:
        return [0.0] * width, {}
    if mode in ("M", "S"):
        return _bmba_scores(matrix, totals, reference=(mode == "S"))
    # A local guardrail for practice groups, not an agency threshold.
    eligible = (
        n >= 30 and len(set(totals)) >= 3 and sum(0 < k < width for k in totals) >= 10
    )
    bs = [0.0] * width
    if eligible:
        # Bounded, regularized joint estimation. Center the item scale on zero.
        from collections import Counter

        counts = Counter(totals)
        observed = list(map(sum, zip(*matrix)))
        eligible = sum(0 < k < n for k in observed) >= 2
        if eligible:
            for iteration in range(100):
                ability = {k: theta(k, bs) for k in counts}
                updated = []
                for b, correct in zip(bs, observed):
                    expected, info = 0.0, 0.0
                    for k, count in counts.items():
                        p = 1 / (1 + exp(b - ability[k]))
                        expected += count * p
                        info += count * p * (1 - p)
                    step = (expected - correct - 0.25 * b) / (info + 0.25)
                    updated.append(b + max(-1.0, min(1.0, step)))
                avg = fmean(updated)
                updated = [x - avg for x in updated]
                change = max(abs(x - y) for x, y in zip(updated, bs))
                bs = updated
                if change < 1e-6:
                    break
            else:
                eligible = False
    if eligible:
        values = {k: theta(k, bs) for k in set(totals)}
        population = [values[k] for k in totals]
        mean, sd = fmean(population), stdev(population)
        eligible = sd > 1e-8
    if not eligible:
        # No external calibration available. Equal item difficulties and a
        # fixed reference scale. Do not label this a cohort-standardized score.
        bs, mean, sd = [0.0] * width, 0.0, 1.0
        values = {k: theta(k, bs) for k in set(totals)}
    table = {}
    for k, value in values.items():
        z = (value - mean) / sd
        # The legacy fixed scale is unchanged for earlier tests.
        score = min(SCALE_MAX, max(0.0, SCALE_CENTER + SCALE_UNIT * value)) if k else 0
        table[k] = dict(
            theta=value,
            mu=mean,
            sigma=sd,
            z=z,
            score=round(score, 2),
            method="T" if eligible else "F",
            n=n,
        )
    return bs, table


def _solve_information(matrix, rhs):
    """Solve a positive definite system in place. At most one row per item."""
    size = len(rhs)
    for j, pivot in enumerate(matrix):
        for i in range(j + 1, size):
            row = matrix[i]
            factor = row[j] / pivot[j]
            for k in range(j + 1, size):
                row[k] -= factor * pivot[k]
            rhs[i] -= factor * rhs[j]
    for i in reversed(range(size)):
        row = matrix[i]
        rhs[i] = (rhs[i] - sum(row[j] * rhs[j] for j in range(i + 1, size))) / row[i]
    return rhs


def _bmba_scores(matrix, totals, *, reference=False):
    """Fit the same regularized Rasch model at every group size."""
    from collections import Counter
    from math import exp
    from statistics import fmean

    counts = Counter(totals)
    n = len(totals)
    observed = list(map(sum, zip(*matrix)))
    width = len(observed)
    bs = [0.0] * width
    ridge = 0.25  # keeps all-right and all-wrong item estimates finite
    for _ in range(80):
        ability = {k: theta(k, bs) for k in counts}
        gradient = [-correct - ridge * b for correct, b in zip(observed, bs)]
        info = [[0.0] * width for _ in bs]
        for i in range(width):
            info[i][i] = ridge
        # Profile Newton step: eliminate the person parameters. The off-diagonal
        # terms account for the change in theta when item difficulties move.
        for k, count in counts.items():
            probs = [1 / (1 + exp(b - ability[k])) for b in bs]
            weights = [p * (1 - p) for p in probs]
            denom = sum(weights)
            for i, weight in enumerate(weights):
                gradient[i] += count * probs[i]
                row = info[i]
                row[i] += count * weight
                factor = count * weight / denom
                for j, other in enumerate(weights):
                    row[j] -= factor * other
        # Identify the origin by keeping mean item difficulty at zero.
        center = fmean(gradient)
        delta = _solve_information(info, [g - center for g in gradient])
        largest = max(map(abs, delta))
        if largest < 1e-6:
            table = {k: dict(n=n, theta=value) for k, value in ability.items()}
            if reference:
                _standardize_mock(table, bs)
            else:
                standardize_rasch(table, totals)
            return bs, table
        scale = min(1.0, 1.0 / largest)
        updated = [b + scale * step for b, step in zip(bs, delta)]
        avg = fmean(updated)
        bs = [x - avg for x in updated]

    # Never substitute a simpler scoring method if the numerical fit fails.
    return [None] * width, {
        k: dict(n=n, calibrated=False, theta=None, mu=None, sigma=None,
                z=None, t_score=None, score=None, method="MX")
        for k in counts
    }


def _mock_reference():
    """Deterministic raw totals, never user records or submitted answers."""
    from math import exp
    from statistics import NormalDist

    # Theil-Sen fit on 16 raw-total / score pairs from mock exams.
    # The fitted range is 13..29 correct out of 55. No agency parameters.
    dist = NormalDist(-0.5237748324828729, 0.8120908072578256)
    for i in range(1000):
        ability = dist.inv_cdf((i + 0.5) / 1000)
        yield max(1, min(54, round(55 / (1 + exp(-ability)))))


def _standardize_mock(table, bs):
    """Score only real students against a separate virtual comparison group."""
    from statistics import fmean, pstdev

    if len(bs) != 55:
        raise ValueError("MOCK taqqoslash uchun 55 ta javob kerak.")
    reference = tuple(_mock_reference())
    # Use the same item parameters as for real students. The reference never
    # enters item calibration, participant counts, ranks or delivery queues.
    lookup = {raw: theta(raw, bs) for raw in sorted(set(reference))}
    abilities = [lookup[k] for k in reference]
    mu = fmean(abilities)
    sigma = pstdev(abilities, mu)
    for raw, row in table.items():
        z = (row["theta"] - mu) / sigma
        t_score = 50 + 10 * z
        row.update(
            method="S", reference_id="mock16-v1", reference_n=len(reference),
            mu=mu, sigma=sigma, z=z, t_score=t_score, calibrated=True,
            score=round(min(100.0, max(0.0, t_score)), 2) if raw else 0.0,
        )


def standardize_rasch(table, totals):
    """Apply the published Z and T transformation to this mock exam only.

    https://api-portal.gov.uz/uploads/165/2025/04/28/f53977fc-ca3e-a802-d526-5d8c56df946b_media_.pdf
    The reference population is all submissions in this sitting, with repeats
    of identical raw totals included. These are not the agency's norms.
    """
    from statistics import fmean, pstdev

    abilities = [table[k]["theta"] for k in totals]
    mu = fmean(abilities)
    sigma = pstdev(abilities, mu)
    for k, row in table.items():
        row.update(mu=mu, sigma=sigma, calibrated=True)
        if sigma <= 1e-8:
            # An observed total is available, but a group Z score is undefined.
            row.update(method="MN", z=None, t_score=None, score=None)
            continue
        z = (row["theta"] - mu) / sigma
        t_score = 50.0 + 10.0 * z
        # Preserve the unrounded T for audit. As elsewhere in PRIME TEST,
        # zero correct earns zero, and the displayed score cannot be negative.
        row.update(
            method="M",
            z=z, t_score=t_score,
            score=round(max(0.0, t_score), 2) if k else 0.0,
        )


def theta(raw, bs):
    """Solve sum(P_i)=raw by bisection. Half-point adjustment at extremes."""
    from math import exp

    target = max(0.5, min(len(bs) - 0.5, raw))
    lo, hi = min(bs) - 15, max(bs) + 15
    for _ in range(42):
        mid = (lo + hi) / 2
        if sum(1 / (1 + exp(b - mid)) for b in bs) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def admin_rasch(matrix):
    """One real sitting. Return item parameters, weights and scores in submission order."""
    from math import exp, fsum, isfinite
    from statistics import fmean, pstdev

    n = len(matrix)
    width = len(rt.ITEMS)
    if any(len(row) != width or any(k not in (0, 1) for k in row) for row in matrix):
        raise ValueError("55 ta bandning to‘liq javoblari kerak.")

    def unavailable(method, bs=None, weights=None):
        rows = [dict(method=method, n=n, calibrated=False, score=None,
                     t_score=None, mu=None, sigma=None, z=None) for _ in matrix]
        return bs or [None] * width, weights or [None] * width, rows

    if n < 2:
        return unavailable("AN")
    # Use only the fitted item difficulties. The raw-count score lookup
    # cannot represent different response patterns at the same raw total.
    bs, _ = score_matrix(matrix, "M")
    if any(b is None or not isfinite(b) for b in bs):
        return unavailable("AX")
    # Local weighting rule: 1 plus probability of an error at theta = 0.
    # This keeps weights bounded and increasing with difficulty.
    weights = [1 + 1 / (1 + exp(-b)) for b in bs]
    points = [fsum(w for w, ok in zip(weights, row) if ok) for row in matrix]
    mu = fmean(points)
    sigma = pstdev(points, mu)
    if sigma <= 1e-8:
        return unavailable("AN", bs, weights)
    rows = []
    for value in points:
        z = (value - mu) / sigma
        t_score = 50 + 10 * z
        rows.append(dict(method="A", n=n, calibrated=True, weighted_sum=value,
                         mu=mu, sigma=sigma, z=z, t_score=t_score,
                         score=round(max(0.0, min(100.0, t_score)), 2) if value else 0.0))
    return bs, weights, rows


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
    admin_mode = e["mode"] == "A"
    if admin_mode and any(v.keys() != set(rt.ITEMS) for v in answers.values()):
        raise ValueError("Admin rasch uchun saqlangan javoblar to‘liq emas.")
    matrix = [[v[i][1] for i in rt.ITEMS] for v in answers.values()]
    if admin_mode:
        bs, weights, by_person = admin_rasch(matrix)
    else:
        bs, table = score_matrix(matrix, e["mode"])
    stats = []
    for j, i in enumerate(rt.ITEMS):
        k = sum(row[j] for row in matrix)
        stats.append(
            dict(
                item=i,
                answered=sum(v[i][0] for v in answers.values()),
                correct=k,
                b=bs[j],
                wrong=sum(v[i][0] for v in answers.values()) - k,
                geo=bool(e["geo"] & (1 << (int(i.rstrip("ab")) - 1))),
            )
        )
    if admin_mode:
        for item, weight in zip(stats, weights):
            item["w"] = weight
    # Optional weighted practice mode. This is not the Rasch likelihood.
    from statistics import fmean, stdev

    weighted = e["mode"] == "V" and table[sum(matrix[0])]["method"] == "T"
    if weighted:
        for x in stats:
            x["w"] = 1 + (n - x["correct"] + 0.5) / (n + 1)
        points = [sum(k * x["w"] for k, x in zip(bits, stats)) for bits in matrix]
        center, spread = fmean(points), stdev(points)
        weighted = spread > 1e-8
    rows = []
    for idx, (s, bits) in enumerate(zip(subs, matrix)):
        r = dict(s)
        raw = sum(bits)
        r.update(by_person[idx] if admin_mode else table[raw])
        earned = bits
        if admin_mode and r["score"] is not None:
            earned = [v * w for v, w in zip(bits, weights)]
        if weighted:
            z = (points[idx] - center) / spread
            r.update(
                method="V",
                weighted_sum=points[idx],
                mu=center,
                sigma=spread,
                z=z,
                score=round(max(0, 50 + 10 * z), 2) if raw else 0,
            )
            earned = [v * x["w"] for v, x in zip(bits, stats)]
        total = r["score"]
        for field in ("first_name", "last_name", "region"):
            r[field] = " ".join((r[field] or "—").split())[:100]
        r.update(raw=raw, bits=bits, code=secrets.token_hex(8).upper())
        if total is None:
            # Only observed counts and accuracy are meaningful for this sitting.
            geo_count = sum(k for k, x in zip(bits, stats) if x["geo"])
            r.update(geo=geo_count, alg=raw - geo_count, level="—",
                     pct=100 * raw / len(bits), d1=None, d2=None, rank="—")
            rows.append(r)
            continue
        geo = round(
            total
            * sum(v for v, x in zip(earned, stats) if x["geo"])
            / (sum(earned) or 1),
            2,
        )
        ratio = min(1, total / 65)
        r.update(
            geo=geo,
            alg=round(total - geo, 2),
            level=grade(total),
            pct=100 * ratio,
            d1=11 + 93 * ratio if total >= 46 else 0,
            d2=11 + 63 * ratio if total >= 46 else 0,
        )
        rows.append(r)
    if rows[0]["score"] is None:
        return rows, stats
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
    publish(c, t, u, e)


def publish(c, t, u, e, revision=False):
    rows, stats = calculate(c, e)
    mode = rows[0]["method"] if rows else (e["mode"] if e["mode"] in ("M", "S", "A") else "F")
    if revision:
        for row in rows:
            row["revision"] = True
    c.execute(
        "UPDATE pm_exam SET finished=COALESCE(finished,?),stats=?,mode=? WHERE tid=?",
        (int(time.time()), json.dumps(stats), mode, t),
    )
    jobs = [(t, u, "admin", "{}")]
    for r in rows:
        jobs.extend(
            (t, r["telegram_id"], kind, json.dumps(r) if kind == "text" else "{}")
            for kind in ("text", "pdf")
        )
    c.executemany("INSERT INTO pm_jobs(tid,uid,kind,payload) VALUES(?,?,?,?)", jobs)


def revise(c, t, u, e):
    if not e or not e["finished"] or e["owner"] != u or e["mode"] not in ("W", "R"):
        raise ValueError(
            "Faqat eski usulda yakunlangan o‘z testingizni yangilashingiz mumkin."
        )
    if c.execute(
        "SELECT 1 FROM pm_jobs WHERE tid=? AND state='ready'", (t,)
    ).fetchone():
        raise ValueError("Avval eski yuborish navbati tugashini kuting.")
    old = {
        r[0]
        for r in c.execute("SELECT uid FROM pm_jobs WHERE tid=? AND kind='text'", (t,))
    }
    current = {
        r[0]
        for r in c.execute(
            "SELECT telegram_id FROM rt_submissions WHERE test_id=?", (t,)
        )
    }
    if not old or current != old:
        raise ValueError("Avvalgi ishtirokchilar ro‘yxati to‘liq saqlanmagan.")
    c.execute(
        "CREATE TABLE IF NOT EXISTS pm_old_scores(tid INTEGER PRIMARY KEY, mode TEXT, stats TEXT, jobs TEXT)"
    )
    jobs = [dict(x) for x in c.execute("SELECT * FROM pm_jobs WHERE tid=?", (t,))]
    c.execute(
        "INSERT INTO pm_old_scores VALUES(?,?,?,?)",
        (t, e["mode"], e["stats"], json.dumps(jobs)),
    )
    c.execute("DELETE FROM pm_jobs WHERE tid=?", (t,))
    publish(c, t, u, e, True)


def label(i):
    return i[:-1] + "." + i[-1].upper() if i[-1] in "ab" else i


def notice(title, r):
    method = {
        **METHOD_LABELS,
        "V": "Vaznli T-ball • sinov natijasi",
        "T": "Rasch 1PL • qotirilgan shkala (0–75) • sinov bali",
        "F": "Taxminiy ball • guruh bo‘yicha kalibrlash uchun ma’lumot yetarli emas",
    }.get(r.get("method"), "Sinov bali")
    revision = (
        "♻️ Natija qayta hisoblandi. Oldingi sertifikat o‘rniga yangisini ishlating.\n"
        if r.get("revision")
        else ""
    )
    tag = "" if r.get("method") in METHOD_LABELS else " • T-2"
    if r.get("method") == "A":
        tag = f" • {r['n']} ishtirokchi"
        if r["n"] < 30:
            tag += "\nKichik guruh natijasi guruh tarkibiga juda bog‘liq."
    result = (
        f"• To‘g‘ri javoblar: {r['raw']} / 55 ({r['pct']:.2f}%)\n"
        if r["score"] is None else
        f"• Umumiy ball: {r['score']:.2f}\n• To‘g‘ri javoblar: {r['raw']} / 55\n"
        f"• Daraja: {r['level']}   • O‘rin: {r['rank']}\n"
    )
    return (
        f"{revision}{method}{tag}\n"
        f"Assalomu alaykum, {r['first_name']} {r['last_name']}!\n\nYangi natijalar e’lon qilindi.\n"
        f"{title} • Matematika\n{result}Sinov natijasi saqlandi.\n"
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
                "🏆 Rasch imtihonlari\n/admin orqali Rasch test yarating. Kodni tarqatishdan oldin shu yerda baholash usulini tanlang va testni oching.",
                InlineKeyboardMarkup(keys) if keys else None,
            )
        test = c.execute("SELECT * FROM rt_tests WHERE id=?", (t,)).fetchone()
        if not test:
            raise ValueError("Test topilmadi.")
        title = test["title"]
        e = exam(c, t)
        if e and e["owner"] != u:
            raise ValueError("Bu imtihonni boshqa admin ochgan.")
        if act == "weights":
            if not host.is_admin(u) or not e or not e["finished"] or e["mode"] not in ("A", "AN"):
                raise ValueError("Faqat yakunlangan Admin rasch testi uchun.")
            stats = json.loads(e["stats"])
            if not stats or any(x.get("w") is None for x in stats):
                raise ValueError("Savol vaznlarini aniqlashga ma’lumot yetmadi.")
            lines = [f"{title} • Admin rasch", "Savol · to‘g‘ri javoblar soni · vazn"]
            for x in sorted(stats, key=lambda x: -x["w"]):
                lines.append(f"{label(x['item'])} · {x['correct']} ta · {x['w']:.4f}")
            return "\n".join(lines), InlineKeyboardMarkup([[button("‹ Testga qaytish", f"view:{t}")]])
        if act == "open":
            start(c, t, u, int(args[0]), args[1])
        elif act == "end":
            finish(c, t, u)
        elif act == "revise":
            revise(c, t, u, e)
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
        refresh = f"view:{t}"
        if not e and not count:
            mask = int(args[0]) if args else 0
            mode = args[1] if len(args) > 1 and args[1] in ("M", "V", "S", "A") else "T"
            refresh = f"set:{t}:{mask}:{mode}"
            msg += "\nGeometriya savollarini belgilang. Qolganlari algebra. 36–45 da ikkala qism birga tanlanadi.\n"
            if mode == "A":
                msg += (
                    "Admin rasch • faqat shu test javoblari.\n"
                    "Qiyin savolning vazni yuqori. Teng to‘g‘ri javoblar soniga turli ball chiqishi mumkin. "
                    "Vaznli yig‘indi guruh bo‘yicha T-ballga aylantiriladi (0–100). "
                    "Kichik guruhda ball keskin o‘zgarishi mumkin. Bitta ishtirokchi yoki "
                    "teng vaznli yig‘indilarda faqat javoblar soni va foizi beriladi. "
                    "Bu PRIME sinov usuli, rasmiy BMBA bahosi emas."
                )
            elif mode == "S":
                msg += (
                    "MOCK • taqqoslash (0–100 ball)\n"
                    "Savollar qiyinligi faqat testni topshirganlar javobidan hisoblanadi. "
                    "Ball uchun 1 000 ta sun’iy natija ishlatiladi. Reytingga faqat "
                    "haqiqiy qatnashchilar kiradi. Bu rasmiy BMBA natijasi emas. "
                    "Namunalarda 13–29 ta to‘g‘ri javob bor. Boshqa natijalar shu oraliqdan "
                    "tashqarida hisoblanadi."
                )
            elif mode == "M":
                msg += (
                    "BMBA formulasi (sinov) • Rasch 1PL\n"
                    "Ball = 50 + 10 × Z. Qobiliyat shu test guruhi bo‘yicha standartlashtiriladi. "
                    "Bu rasmiy BMBA natijasi emas.\n"
                    "Savol qiyinligi har qanday guruhda javoblardan hisoblanadi. "
                    "Bitta ishtirokchi bo‘lsa yoki to‘g‘ri javoblar soni hammada teng bo‘lsa, "
                    "faqat to‘g‘ri javoblar soni va foizi beriladi."
                )
            else:
                msg += (
                    "Vaznli T-ball • kamroq yechilgan band ko‘proq ulush beradi."
                    if mode == "V"
                    else "Rasch 1PL • teng to‘g‘ri javoblar soni teng ball beradi. Shkala 50 + 12.5·θ, 0–75."
                )
                msg += "\n30 kishidan kam yoki ma’lumot yetarli bo‘lmasa, teng qiyinlik taxmini ishlatiladi."
            keys.append([button(
                ("✓ " if mode == "M" else "") + "BMBA Rasch (sinov)",
                f"set:{t}:{mask}:M",
            )])
            keys.append([button(
                ("✓ " if mode == "S" else "") + "MOCK • taqqoslash",
                f"set:{t}:{mask}:S",
            )])
            keys.append(
                [
                    button(("✓ " if mode == m else "") + txt, f"set:{t}:{mask}:{m}")
                    for m, txt in [("T", "Rasch 1PL"), ("V", "Vaznli T-ball")]
                ]
            )
            keys.append([button(
                ("✓ " if mode == "A" else "") + "Admin rasch",
                f"set:{t}:{mask}:A",
            )])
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
            keys.append([button("▶ Testni ochish · 3 soat", f"open:{t}:{mask}:{mode}")])
        elif not e:
            msg += "Javoblar mavjud. Yangi test yarating."
        elif e["finished"]:
            if e["mode"] in ("A", "AN") and count > 1:
                keys.append([button("Savol vaznlarini ko‘rish", f"weights:{t}")])
            if e["mode"] in METHOD_LABELS and count:
                msg += "\n" + METHOD_LABELS[e["mode"]] + "\n"
            if e["mode"] in ("W", "R") and count:
                if act == "preview":
                    preview, _ = calculate(c, e)
                    msg += "\n" + pdf.MODES[preview[0]["method"]] + "\n"
                    previous = {uid:json.loads(payload)["score"] for uid,payload in c.execute(
                        "SELECT uid,payload FROM pm_jobs WHERE tid=? AND kind='text'",(t,))}
                    msg += "To‘g‘ri javoblar • eski ball → yangi ball\n"
                    msg += "\n".join(
                        f"{r['raw']}/55 • {previous.get(r['telegram_id'],'—')} → {r['score']:.2f} ({r['level']})" for r in preview[:10]
                    )
                    msg += f"\nTasdiqlasangiz, {count} ishtirokchiga yangi xabar va sertifikat, sizga yangilangan PDF yuboriladi."
                    return msg, InlineKeyboardMarkup(
                        [
                            [button("Tasdiqlash va yuborish", f"revise:{t}")],
                            [button("Bekor qilish", f"view:{t}")],
                        ]
                    )
                keys.append([button("♻️ Qayta hisoblashni ko‘rish", f"preview:{t}")])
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
            hint = "" if e["mode"] in ("M", "S", "A") else " • kichik guruhda taxminiy"
            msg += f"\n{pdf.MODES[e['mode']]}{hint}\nMuddat: {deadline:%d.%m.%Y %H:%M:%S} (Toshkent)\n"
            msg += (
                "Javoblar qabuli tugadi."
                if expired(e)
                else "Ochiq. Testni istalgan payt yakunlashingiz mumkin. Shunda javoblar qabuli darhol yopiladi."
            )
            keys.append([button("🏁 Testni yakunlash", f"end:{t}")])
        keys.append([button("‹ Testlar", "list:0"), button("Yangilash", refresh)])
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
