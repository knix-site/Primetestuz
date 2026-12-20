"""Rasch testi (javoblar varaqasi) - mavjud botga qo'shimcha modul.

Test tuzilishi (jami 55 ta band):
  * 1-32   : A B C D variantli test
  * 33-35  : A B C D E F variantli test
  * 36-45  : har bir misol 2 qismga bo'lingan: 36a, 36b ... 45a, 45b (yozma javob)

Natija Rasch modeli bo'yicha hisoblanadi (savol qiyinligi real javoblardan).

Botda ishlatilishi (main.py dagi tugmalar orqali):
  Talaba:  /start -> "🎯 Rasch test" tugmasi -> test kodi -> javoblar varaqasi
  Admin:   /admin -> "🎯 Rasch test yaratish" va "🎯 Rasch natijalari" tugmalari

Qo'shimcha buyruqlar (ixtiyoriy):
  /rtest [KOD], /rcancel, /rcreate, /rresults <nom>, /rcalib <nom>, /rtests, /rdelete <nom>
"""

import io
import json
import math
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from fractions import Fraction

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, ReplyKeyboardRemove, Update
from telegram.error import BadRequest
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.ext.filters import MessageFilter

try:
    from openpyxl import Workbook
except ImportError:  # pragma: no cover
    Workbook = None

# --------------------------------------------------------------------------- #
# Sozlamalar
# --------------------------------------------------------------------------- #
MIN_STUDENTS = int(os.getenv("RASCH_MIN_STUDENTS", "30"))
SCALE_CENTER = float(os.getenv("RASCH_SCALE_CENTER", "50"))
SCALE_UNIT = float(os.getenv("RASCH_SCALE_UNIT", "12.5"))  # 1 logit = 12.5 ball
MAX_LOGIT = 6.0
MAX_INPUT_LEN = 60

ITEMS: list[str] = (
    [str(i) for i in range(1, 36)]
    + [f"{n}{p}" for n in range(36, 46) for p in "ab"]
)
N_ITEMS = len(ITEMS)  # 55
SECTIONS = [
    ("1-32 (A-D)", [str(i) for i in range(1, 33)]),
    ("33-35 (A-F)", [str(i) for i in range(33, 36)]),
    ("36-45 (yozma)", [f"{n}{p}" for n in range(36, 46) for p in "ab"]),
]

_deps: dict = {}


# --------------------------------------------------------------------------- #
# Baza
# --------------------------------------------------------------------------- #
@contextmanager
def _db():
    conn = _deps["db_conn"]()
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def configure(*, db_conn, is_admin, get_user, admin_keyboard=None) -> None:
    """Bog'liqliklarni o'rnatadi va jadvallarni yaratadi (veb va bot jarayonlari uchun)."""
    _deps.update(db_conn=db_conn, is_admin=is_admin, get_user=get_user, admin_keyboard=admin_keyboard)
    try:
        init_tables()
    except Exception as e:  # noqa: BLE001
        print(f"[RASCH INIT ERROR] {e}")


def init_tables() -> None:
    with _db() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS rt_tests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL UNIQUE,
                access_code TEXT NOT NULL UNIQUE,
                keys_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rt_submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                test_id INTEGER NOT NULL,
                telegram_id INTEGER NOT NULL,
                raw_score INTEGER NOT NULL,
                total INTEGER NOT NULL,
                submitted_at TEXT NOT NULL,
                UNIQUE(test_id, telegram_id)
            );
            CREATE TABLE IF NOT EXISTS rt_answers (
                submission_id INTEGER NOT NULL,
                item TEXT NOT NULL,
                answer TEXT,
                is_correct INTEGER NOT NULL,
                PRIMARY KEY (submission_id, item)
            );
            CREATE TABLE IF NOT EXISTS rt_drafts (
                test_id INTEGER NOT NULL,
                telegram_id INTEGER NOT NULL,
                answers_json TEXT NOT NULL DEFAULT '{}',
                cur INTEGER NOT NULL DEFAULT 0,
                buf TEXT NOT NULL DEFAULT '',
                view TEXT NOT NULL DEFAULT 'q',
                chat_id INTEGER,
                msg_id INTEGER,
                PRIMARY KEY (test_id, telegram_id)
            );
            CREATE TABLE IF NOT EXISTS rt_state (
                telegram_id INTEGER PRIMARY KEY,
                mode TEXT NOT NULL,
                data_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS rt_items (
                test_id INTEGER NOT NULL,
                item TEXT NOT NULL,
                difficulty REAL NOT NULL,
                calibrated_n INTEGER NOT NULL,
                calibrated_at TEXT NOT NULL,
                PRIMARY KEY (test_id, item)
            );
            """
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _set_state(c, tg_id: int, mode: str, data: dict | None = None) -> None:
    c.execute(
        "INSERT INTO rt_state (telegram_id, mode, data_json) VALUES (?, ?, ?) "
        "ON CONFLICT(telegram_id) DO UPDATE SET mode = excluded.mode, data_json = excluded.data_json",
        (tg_id, mode, json.dumps(data or {})),
    )


def _get_state(c, tg_id: int):
    row = c.execute("SELECT mode, data_json FROM rt_state WHERE telegram_id = ?", (tg_id,)).fetchone()
    if not row:
        return None, {}
    return row["mode"], json.loads(row["data_json"] or "{}")


def _clear_state(c, tg_id: int) -> None:
    c.execute("DELETE FROM rt_state WHERE telegram_id = ?", (tg_id,))


class _PendingText(MessageFilter):
    """Faqat bizning oqim matn kutayotgan foydalanuvchilar xabarini ushlaydi."""

    def __init__(self) -> None:
        super().__init__(name="rasch_pending_text")

    def filter(self, message) -> bool:  # type: ignore[override]
        user = message.from_user
        if not user:
            return False
        try:
            with _db() as c:
                return c.execute("SELECT 1 FROM rt_state WHERE telegram_id = ?", (user.id,)).fetchone() is not None
        except Exception:  # noqa: BLE001
            return False


# --------------------------------------------------------------------------- #
# Band turlari va javobni tekshirish
# --------------------------------------------------------------------------- #
def item_kind(item: str) -> str:
    if item.isdigit():
        return "mc4" if int(item) <= 32 else "mc6"
    return "text"


def item_options(item: str) -> str:
    kind = item_kind(item)
    return "abcd" if kind == "mc4" else "abcdef" if kind == "mc6" else ""


def item_title(item: str) -> str:
    if item.isdigit():
        return f"{item}-savol"
    return f"{item[:-1]}-savol, {item[-1]}) qism"


# --- Matematik ifodalar: kasr, ildiz, daraja, pi, ko'p javob (xavfsiz parser, eval yo'q) ---
_ANSWER_RE = re.compile(r"[0-9A-Za-z.,/+\-−–—×÷·*^√π()\[\];∞²³<>≤≥=|∛°!%± ]{1,60}")
_SYMBOLS = (
    ("−", "-"), ("–", "-"), ("—", "-"), ("×", "*"), ("·", "*"), ("÷", "/"),
    ("²", "^2"), ("³", "^3"), (",", "."), (" ", ""),
)


def _prep(s: str) -> str:
    s = (s or "").strip().lower()
    for a, b in _SYMBOLS:
        s = s.replace(a, b)
    return s


def _tan(x):
    if abs(math.cos(x)) < 1e-14:
        raise ValueError("tan aniqlanmagan")
    return math.tan(x)


def _cot(x):
    if abs(math.sin(x)) < 1e-14:
        raise ValueError("ctg aniqlanmagan")
    return math.cos(x)/math.sin(x)


_FUNCTIONS = {
    "sin": math.sin, "cos": math.cos, "tan": _tan, "tg": _tan, "ctg": _cot,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "ln": math.log, "lg": math.log10, "log2": math.log2,
    "abs": abs, "cbrt": lambda x: math.copysign(abs(float(x))**(1/3),x)
}


def _tokenize(s: str):
    s = _prep(s)
    toks = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch.isdigit() or ch == ".":
            j = i
            while j < len(s) and (s[j].isdigit() or s[j] == "."):
                j += 1
            num = s[i:j]
            if num.count(".") > 1 or num == ".":
                return None
            if num.endswith("."):
                num = num[:-1]
            toks.append(("n", Fraction(num)))
            i = j
        elif ch in "+-*/^()!%°":
            toks.append((ch, None))
            i += 1
        elif ch == "π" or s.startswith("pi", i):
            toks.append(("pi", None))
            i += 1 if ch == "π" else 2
        elif ch == "√" or s.startswith("sqrt", i):
            toks.append(("sqrt", None))
            i += 1 if ch == "√" else 4
        elif ch == "∛":
            toks.append(("fn","cbrt"))
            i+=1
        elif ch=="e":
            toks.append(("n", math.e))
            i+=1
        else:
            name=next((f for f in _FUNCTIONS if s.startswith(f+"(",i)),None)
            if not name:
                return None
            toks.append(("fn", name))
            i+=len(name)
    return toks


def _sqrt(v):
    if v < 0:
        raise ValueError("sqrt of negative")
    if isinstance(v, Fraction):
        rn, rd = math.isqrt(v.numerator), math.isqrt(v.denominator)
        if rn * rn == v.numerator and rd * rd == v.denominator:
            return Fraction(rn, rd)
    return math.sqrt(float(v))


def _pow(a, b):
    if isinstance(a, Fraction) and isinstance(b, Fraction) and b.denominator == 1:
        n = b.numerator
        if abs(n) > 64 or max(abs(a.numerator).bit_length(),a.denominator.bit_length()) * abs(n) > 4000:
            raise ValueError("too big")
        if a == 0 and n < 0:
            raise ZeroDivisionError
        return a ** n
    if isinstance(b, Fraction) and b == Fraction(1, 2):
        return _sqrt(a)
    fa, fb = float(a), float(b)
    if fa < 0 and fb != int(fb):
        raise ValueError("complex")
    r = math.pow(fa, fb)
    if math.isnan(r) or math.isinf(r):
        raise ValueError("overflow")
    return r


class _Parser:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self):
        return self.t[self.i][0] if self.i < len(self.t) else None

    def eat(self):
        tok = self.t[self.i]
        self.i += 1
        return tok

    def expr(self):
        v = self.term()
        while self.peek() in ("+", "-"):
            op = self.eat()[0]
            r = self.term()
            v = v + r if op == "+" else v - r
        return v

    def term(self):
        v = self.unary()
        while True:
            p = self.peek()
            if p in ("*", "/"):
                op = self.eat()[0]
                r = self.unary()
                if op == "/":
                    if r == 0:
                        raise ZeroDivisionError
                    v = v / r
                else:
                    v = v * r
            elif p in ("n", "pi", "sqrt", "fn", "("):  # yashirin ko'paytirish: 2√2, 3π, 2(x)
                v = v * self.power()
            else:
                return v

    def unary(self):
        p = self.peek()
        if p == "-":
            self.eat()
            return -self.unary()
        if p == "+":
            self.eat()
            return self.unary()
        return self.power()

    def power(self):
        base = self.atom()
        while self.peek() in ("!", "%", "°"):
            suffix=self.eat()[0]
            if suffix == "!":
                if not (0 <= base <= 100 and base == int(base)):
                    raise ValueError("Faktorial 0–100 butun sonlar uchun")
                base=Fraction(math.factorial(int(base)))
            elif suffix == "%":
                base=base/100
            else:
                base=math.radians(float(base))
        if self.peek() == "^":
            self.eat()
            return _pow(base, self.unary())
        return base

    def atom(self):
        p = self.peek()
        if p is None:
            raise ValueError("unexpected end")
        if p == "n":
            return self.eat()[1]
        if p == "fn":
            fn=self.eat()[1]
            if self.peek() != "(":
                raise ValueError("Qavs kerak")
            result=_FUNCTIONS[fn](self.atom())
            if isinstance(result,float) and not math.isfinite(result):
                raise ValueError("Natija aniqlanmagan")
            return result
        if p == "pi":
            self.eat()
            return math.pi
        if p == "sqrt":
            self.eat()
            return _sqrt(self.atom())
        if p == "(":
            self.eat()
            v = self.expr()
            if self.peek() != ")":
                raise ValueError("missing )")
            self.eat()
            return v
        raise ValueError("bad token")


def parse_math(s: str):
    """Ifodani qiymatga aylantiradi: Fraction (aniq) yoki float. Bo'lmasa None."""
    if not s or len(s) > 60:
        return None
    toks = _tokenize(s)
    if not toks:
        return None
    try:
        p = _Parser(toks)
        v = p.expr()
        if p.i != len(toks):
            return None
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return None
        return v
    except (ValueError, ZeroDivisionError, OverflowError, IndexError, RecursionError):
        return None


def _same(a, b) -> bool:
    if isinstance(a, Fraction) and isinstance(b, Fraction):
        return a == b
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-12)
    except OverflowError:
        return False


def _text_norm(s: str) -> str:
    return _prep(s)


def _split_list(s: str) -> list[str]:
    return [p for p in (s or "").split(";") if p.strip()]


def _match_one(answer: str, key: str) -> bool:
    ap, kp = _split_list(answer), _split_list(key)
    if not ap or not kp or len(ap) != len(kp):
        return False
    va = [parse_math(x) for x in ap]
    vk = [parse_math(x) for x in kp]
    if all(v is not None for v in va + vk):
        remaining = list(vk)
        for v in va:
            for j, w in enumerate(remaining):
                if _same(v, w):
                    remaining.pop(j)
                    break
            else:
                return False
        return True
    return sorted(_text_norm(x) for x in ap) == sorted(_text_norm(x) for x in kp)


def is_correct(item: str, answer: str | None, key: str) -> bool:
    if not answer:
        return False
    if item_kind(item) != "text":
        return answer.strip().lower() == key.strip().lower()
    return any(_match_one(answer, alt) for alt in str(key).split("|") if alt.strip())


def format_value(v) -> str:
    if isinstance(v, Fraction):
        if v.denominator == 1:
            return str(v.numerator)
        if max(v.numerator.bit_length(),v.denominator.bit_length()) > 900:
            return "Juda katta kasr"
        return f"{v.numerator}/{v.denominator} = {float(v):.8g}"
    return f"≈ {v:.8g}"


def preview_key(text: str) -> dict:
    """Admin uchun: kiritilgan to'g'ri javob qanday qiymatga aylanishini ko'rsatadi."""
    text = (text or "").strip()
    if not text:
        return {"ok": False, "text": ""}
    if not _ANSWER_RE.fullmatch(text):
        return {"ok": False, "text": "Ruxsat etilmagan belgi bor"}
    alts, all_ok = [], True
    for alt in text.split("|"):
        parts = []
        for part in _split_list(alt):
            v = parse_math(part)
            if v is None:
                all_ok = False
                parts.append("?")
            else:
                parts.append(format_value(v))
        alts.append("; ".join(parts) if parts else "?")
    if not all_ok:
        return {"ok": False, "text": "Hisoblab bo'lmadi, matn sifatida solishtiriladi"}
    return {"ok": True, "text": "→ " + "  yoki  ".join(alts)}


# --------------------------------------------------------------------------- #
# Rasch hisoblash (sof Python)
# --------------------------------------------------------------------------- #
def _p(theta: float, b: float) -> float:
    x = theta - b
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


def _theta_for_raw(raw: float, bs: list[float]) -> float:
    k = len(bs)
    if raw <= 0:
        raw = 0.3
    elif raw >= k:
        raw = k - 0.3
    theta = math.log(raw / (k - raw))
    for _ in range(50):
        probs = [_p(theta, b) for b in bs]
        info = sum(p * (1 - p) for p in probs)
        if info < 1e-9:
            break
        step = max(-1.0, min(1.0, (raw - sum(probs)) / info))
        theta = max(-MAX_LOGIT, min(MAX_LOGIT, theta + step))
        if abs(step) < 1e-6:
            break
    return theta


def estimate_difficulties(matrix: list[list[int]]) -> list[float]:
    """matrix[o'quvchi][band] = 0/1 -> har bir band uchun qiyinlik (logit, + = qiyinroq)."""
    n_all, k_all = len(matrix), len(matrix[0])
    correct_all = [sum(row[i] for row in matrix) for i in range(k_all)]
    cal = [i for i in range(k_all) if 0 < correct_all[i] < n_all]
    b_all = [0.0] * k_all

    if len(cal) >= 2:
        K = len(cal)
        raw_counts: dict[int, int] = {}
        obs = [0] * K
        for row in matrix:
            r = sum(row[i] for i in cal)
            if 0 < r < K:
                raw_counts[r] = raw_counts.get(r, 0) + 1
                for j, i in enumerate(cal):
                    obs[j] += row[i]
        n_valid = sum(raw_counts.values())

        if n_valid >= 2:
            b = []
            for j in range(K):
                p = (obs[j] + 0.5) / (n_valid + 1.0)
                b.append(-math.log(p / (1 - p)))
            m = sum(b) / K
            b = [x - m for x in b]
            for _ in range(300):
                thetas = {r: _theta_for_raw(r, b) for r in raw_counts}
                new_b = b[:]
                for j in range(K):
                    e_j = i_j = 0.0
                    for r, cnt in raw_counts.items():
                        pr = _p(thetas[r], b[j])
                        e_j += cnt * pr
                        i_j += cnt * pr * (1 - pr)
                    if i_j > 1e-9:
                        new_b[j] = b[j] + max(-1.0, min(1.0, (e_j - obs[j]) / i_j))
                m = sum(new_b) / K
                new_b = [x - m for x in new_b]
                change = max(abs(new_b[j] - b[j]) for j in range(K))
                b = new_b
                if change < 1e-4:
                    break
            b = [x * (K - 1) / K for x in b]
            for j, i in enumerate(cal):
                b_all[i] = b[j]
        else:
            cal = []
    else:
        cal = []

    calset = set(cal)
    for i in range(k_all):
        if i in calset:
            continue
        p = (correct_all[i] + 0.5) / (n_all + 1.0)
        b_all[i] = max(-4.5, min(4.5, -math.log(p / (1 - p))))
    return b_all


def theta_to_ball(theta: float) -> float:
    return round(max(0.0, min(100.0, SCALE_CENTER + SCALE_UNIT * theta)), 1)


def _matrix(c, test_id: int) -> list[list[int]]:
    idx = {it: i for i, it in enumerate(ITEMS)}
    rows: dict[int, list[int]] = {}
    for sub_id, item, ok in c.execute(
        "SELECT a.submission_id, a.item, a.is_correct FROM rt_answers a "
        "JOIN rt_submissions s ON s.id = a.submission_id WHERE s.test_id = ?",
        (test_id,),
    ).fetchall():
        if item in idx:
            rows.setdefault(sub_id, [0] * N_ITEMS)[idx[item]] = 1 if ok else 0
    return list(rows.values())


def calibrate(c, test_id: int, min_students: int = MIN_STUDENTS):
    matrix = _matrix(c, test_id)
    if len(matrix) < min_students:
        return None
    b = estimate_difficulties(matrix)
    c.execute("DELETE FROM rt_items WHERE test_id = ?", (test_id,))
    c.executemany(
        "INSERT INTO rt_items (test_id, item, difficulty, calibrated_n, calibrated_at) VALUES (?, ?, ?, ?, ?)",
        [(test_id, it, d, len(matrix), _now()) for it, d in zip(ITEMS, b)],
    )
    return {"n": len(matrix), "difficulty": dict(zip(ITEMS, b))}


def _stored_difficulties(c, test_id: int):
    stored = {
        r["item"]: r["difficulty"]
        for r in c.execute("SELECT item, difficulty FROM rt_items WHERE test_id = ?", (test_id,)).fetchall()
    }
    if set(stored) != set(ITEMS):
        return None
    return [stored[it] for it in ITEMS]


def score_table(c, test_id: int):
    """Xom ball -> Rasch ball. Ma'lumot yetarli bo'lmasa None."""
    bs = _stored_difficulties(c, test_id)
    if bs is None:
        if calibrate(c, test_id) is None:
            return None
        bs = _stored_difficulties(c, test_id)
        if bs is None:
            return None
    return {r: theta_to_ball(_theta_for_raw(r, bs)) for r in range(len(bs) + 1)}


def ball_for(c, test_id: int, raw: int):
    try:
        table = score_table(c, test_id)
        return None if table is None else table.get(raw)
    except Exception as e:  # noqa: BLE001
        print(f"[RASCH ERROR] {e}")
        return None


# --------------------------------------------------------------------------- #
# Javoblar varaqasi interfeysi
# --------------------------------------------------------------------------- #
def _load_draft(c, test_id: int, tg_id: int):
    row = c.execute("SELECT * FROM rt_drafts WHERE test_id = ? AND telegram_id = ?", (test_id, tg_id)).fetchone()
    if not row:
        return None
    return {
        "answers": json.loads(row["answers_json"] or "{}"),
        "cur": row["cur"],
        "buf": row["buf"],
        "view": row["view"],
        "chat_id": row["chat_id"],
        "msg_id": row["msg_id"],
    }


def _save_draft(c, test_id: int, tg_id: int, d: dict) -> None:
    c.execute(
        "INSERT INTO rt_drafts (test_id, telegram_id, answers_json, cur, buf, view, chat_id, msg_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(test_id, telegram_id) DO UPDATE SET answers_json = excluded.answers_json, "
        "cur = excluded.cur, buf = excluded.buf, view = excluded.view, "
        "chat_id = excluded.chat_id, msg_id = excluded.msg_id",
        (test_id, tg_id, json.dumps(d["answers"]), d["cur"], d["buf"], d["view"], d.get("chat_id"), d.get("msg_id")),
    )


def _btn(text: str, tid: int, act: str, arg: str = "") -> InlineKeyboardButton:
    data = f"rt:{tid}:{act}" + (f":{arg}" if arg != "" else "")
    return InlineKeyboardButton(text, callback_data=data)


def _answered(d: dict) -> int:
    return sum(1 for it in ITEMS if d["answers"].get(it))


def render(test, d: dict):
    tid = test["id"]
    title = test["title"]
    answers = d["answers"]
    cur = d["cur"]
    item = ITEMS[cur]
    done = _answered(d)

    if d["view"] == "ov":
        text = (
            f"📋 {title} - javoblar varaqasi\n"
            f"Belgilangan: {done}/{N_ITEMS}\n\n"
            f"✅ - javob berilgan, ▫️ - hali yo'q.\n"
            f"Savolga o'tish uchun uning tugmasini bosing."
        )
        rows, line = [], []
        for i, it in enumerate(ITEMS):
            mark = "✅" if answers.get(it) else "▫️"
            line.append(_btn(f"{it}{mark}", tid, "g", str(i)))
            if len(line) == 5:
                rows.append(line)
                line = []
        if line:
            rows.append(line)
        rows.append([_btn("↩️ Davom etish", tid, "back"), _btn("🏁 Yakunlash", tid, "fin")])
        return text, InlineKeyboardMarkup(rows)

    if d["view"] == "fin":
        left = N_ITEMS - done
        warn = (
            f"⚠️ {left} ta bandga javob berilmagan. Ular noto'g'ri hisoblanadi.\n\n"
            if left
            else "Barcha bandlarga javob berilgan. ✅\n\n"
        )
        text = f"🏁 {title}\n\n{warn}Testni yakunlaysizmi? Keyin javoblarni o'zgartirib bo'lmaydi."
        return text, InlineKeyboardMarkup(
            [[_btn("✅ Ha, yakunlash", tid, "sub")], [_btn("↩️ Qaytish", tid, "back")]]
        )

    # --- savol ko'rinishi ---
    kind = item_kind(item)
    saved = answers.get(item)
    head = f"🧪 {title}   |   Belgilangan: {done}/{N_ITEMS}\n\n📌 {item_title(item)}\n"
    rows = []

    if kind in ("mc4", "mc6"):
        head += f"Joriy javob: {saved.upper() if saved else '—'}\nVariantni tanlang 👇"
        letters = item_options(item)
        per_row = 4 if kind == "mc4" else 3
        line = []
        for ch in letters:
            label = ("✅ " if saved == ch else "") + ch.upper()
            line.append(_btn(label, tid, "a", ch))
            if len(line) == per_row:
                rows.append(line)
                line = []
        if line:
            rows.append(line)
    else:
        head += (
            f"Saqlangan javob: {saved if saved else '—'}\n"
            f"Kiritilmoqda: {d['buf'] if d['buf'] else '—'}\n\n"
            "Javobni yozib yuboring yoki klaviaturadan kiriting.\n"
            "Kasr: 3/4, o'nlik: 2.5, manfiy: -7"
        )
        pad = [
            ["7","8","9","(",")",("⌫","bs")],
            ["4","5","6","×",("/", "slash"),"√"],
            ["1","2","3","+",("−","minus"),"^"],
            ["0",(".", "dot"),";","π","%","!"],
            [("sin","sin"),("cos","cos"),("tg","tg"),("ctg","ctg"),"°","∛"],
            [("ln","ln"),("lg","lg"),"e",("x²","sq"),("AC","clr"),("✅ OK","ok")],
        ]
        for prow in pad:
            line = []
            for key in prow:
                if isinstance(key, tuple):
                    line.append(_btn(key[0], tid, "k", key[1]))
                else:
                    line.append(_btn(key, tid, "k", key))
            rows.append(line)

    rows.append(
        [
            _btn("⬅️", tid, "n", "-1"),
            _btn(f"{cur + 1}/{N_ITEMS} 📋", tid, "ov"),
            _btn("➡️", tid, "n", "1"),
        ]
    )
    rows.append([_btn("🏁 Yakunlash", tid, "fin")])
    return head, InlineKeyboardMarkup(rows)


def _sync_state(c, tg_id: int, test_id: int, d: dict) -> None:
    """Yozma band ochiq bo'lsa, foydalanuvchining matn xabarini ushlab turamiz."""
    mode, _ = _get_state(c, tg_id)
    if d["view"] == "q" and item_kind(ITEMS[d["cur"]]) == "text":
        _set_state(c, tg_id, "ans_text", {"test_id": test_id})
    elif mode == "ans_text":
        _clear_state(c, tg_id)


# --------------------------------------------------------------------------- #
# Topshirish va natija
# --------------------------------------------------------------------------- #
def _section_scores(answers_ok: dict[str, int]):
    out = []
    for name, items in SECTIONS:
        out.append((name, sum(answers_ok.get(it, 0) for it in items), len(items)))
    return out


def _result_text(c, test, sub, user_name: str) -> str:
    ok = {
        r["item"]: r["is_correct"]
        for r in c.execute("SELECT item, is_correct FROM rt_answers WHERE submission_id = ?", (sub["id"],)).fetchall()
    }
    raw = sub["raw_score"]
    ball = ball_for(c, test["id"], raw)
    n = c.execute("SELECT COUNT(*) FROM rt_submissions WHERE test_id = ?", (test["id"],)).fetchone()[0]
    lines = [f"✅ {test['title']} - natijangiz", f"👤 {user_name}", "", f"📊 To'g'ri javoblar: {raw}/{sub['total']}"]
    for name, got, tot in _section_scores(ok):
        lines.append(f"   • {name}: {got}/{tot}")
    if ball is not None:
        lines += ["", f"🎯 Rasch ball: {ball}/100"]
    else:
        lines += [
            "",
            f"🎯 Rasch ball: hali hisoblanmadi (kamida {MIN_STUDENTS} ta ishtirokchi kerak, hozir {n} ta).",
            "Yetarli ishtirokchi to'planganda ball hisoblanadi.",
        ]
    wrong = [it for it in ITEMS if not ok.get(it)]
    if wrong:
        lines += ["", "❌ Noto'g'ri yoki javobsiz: " + ", ".join(wrong)]
    return "\n".join(lines)


def _submit(c, test, tg_id: int, answers: dict):
    keys = json.loads(test["keys_json"])
    graded = []
    raw = 0
    for it in ITEMS:
        ok = int(is_correct(it, answers.get(it), keys[it]))
        raw += ok
        graded.append((it, answers.get(it), ok))
    cur = c.execute(
        "INSERT INTO rt_submissions (test_id, telegram_id, raw_score, total, submitted_at) VALUES (?, ?, ?, ?, ?)",
        (test["id"], tg_id, raw, N_ITEMS, _now()),
    )
    sub_id = cur.lastrowid
    c.executemany(
        "INSERT INTO rt_answers (submission_id, item, answer, is_correct) VALUES (?, ?, ?, ?)",
        [(sub_id, it, ans, ok) for it, ans, ok in graded],
    )
    c.execute("DELETE FROM rt_drafts WHERE test_id = ? AND telegram_id = ?", (test["id"], tg_id))
    _clear_state(c, tg_id)
    return c.execute("SELECT * FROM rt_submissions WHERE id = ?", (sub_id,)).fetchone()


def _user_name(tg_id: int, fallback: str = "") -> str:
    try:
        u = _deps["get_user"](tg_id)
        if u:
            return f"{u['first_name']} {u['last_name']}"
    except Exception:  # noqa: BLE001
        pass
    return fallback


# --------------------------------------------------------------------------- #
# Mini app (veb) uchun yordamchilar
# --------------------------------------------------------------------------- #
def sanitize_answers(raw) -> dict[str, str]:
    """Brauzerdan kelgan javoblarni tozalaydi: faqat yaroqli band va qiymatlar qoladi."""
    out: dict[str, str] = {}
    if not isinstance(raw, dict):
        return out
    for it in ITEMS:
        v = raw.get(it)
        if not isinstance(v, str):
            continue
        v = v.strip()
        if not v:
            continue
        if item_kind(it) == "text":
            if _ANSWER_RE.fullmatch(v):
                out[it] = v
        else:
            v = v.lower()
            if v in item_options(it):
                out[it] = v
    return out


def web_items() -> list[dict]:
    return [{"id": it, "kind": item_kind(it), "opts": item_options(it)} for it in ITEMS]


def result_dict(c, test, sub) -> dict:
    ok = {
        r["item"]: r["is_correct"]
        for r in c.execute("SELECT item, is_correct FROM rt_answers WHERE submission_id = ?", (sub["id"],)).fetchall()
    }
    raw = sub["raw_score"]
    n = c.execute("SELECT COUNT(*) FROM rt_submissions WHERE test_id = ?", (test["id"],)).fetchone()[0]
    return {
        "raw": raw,
        "total": sub["total"],
        "ball": ball_for(c, test["id"], raw),
        "n": n,
        "min_students": MIN_STUDENTS,
        "sections": [{"name": name, "got": got, "total": tot} for name, got, tot in _section_scores(ok)],
        "wrong": [it for it in ITEMS if not ok.get(it)],
    }


def save_draft_answers(c, test_id: int, tg_id: int, answers: dict) -> None:
    d = _load_draft(c, test_id, tg_id) or {"cur": 0, "buf": "", "view": "q", "chat_id": None, "msg_id": None}
    d["answers"] = answers
    _save_draft(c, test_id, tg_id, d)


def submit_answers(c, test, tg_id: int, answers: dict) -> dict:
    """Mini app: javoblarni topshiradi. Qayta topshirilsa, mavjud natijani qaytaradi."""
    sub = c.execute("SELECT * FROM rt_submissions WHERE test_id = ? AND telegram_id = ?", (test["id"], tg_id)).fetchone()
    if sub is None:
        try:
            sub = _submit(c, test, tg_id, sanitize_answers(answers))
        except sqlite3.IntegrityError:
            c.rollback()
            sub = c.execute(
                "SELECT * FROM rt_submissions WHERE test_id = ? AND telegram_id = ?", (test["id"], tg_id)
            ).fetchone()
    return result_dict(c, test, sub)


# --------------------------------------------------------------------------- #
# Telegram handlerlar - talaba
# --------------------------------------------------------------------------- #
async def _safe_edit(bot, chat_id, msg_id, text, markup) -> bool:
    try:
        await bot.edit_message_text(chat_id=chat_id, message_id=msg_id, text=text, reply_markup=markup)
        return True
    except BadRequest as e:
        if "not modified" in str(e).lower():
            return True
        return False


async def _begin_test(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str) -> bool:
    tg_id = update.effective_user.id
    msg = update.effective_message
    with _db() as c:
        test = c.execute("SELECT * FROM rt_tests WHERE access_code = ?", (code.strip().upper(),)).fetchone()
        if not test:
            return False
        _clear_state(c, tg_id)
        sub = c.execute(
            "SELECT * FROM rt_submissions WHERE test_id = ? AND telegram_id = ?", (test["id"], tg_id)
        ).fetchone()
        if sub:
            text = "Siz bu testni allaqachon topshirgansiz.\n\n" + _result_text(c, test, sub, _user_name(tg_id))
            await msg.reply_text(text)
            return True

        d = _load_draft(c, test["id"], tg_id) or {
            "answers": {}, "cur": 0, "buf": "", "view": "q", "chat_id": None, "msg_id": None,
        }
        d["view"], d["buf"] = "q", ""
        text, markup = render(test, d)
        sent = await msg.reply_text(text, reply_markup=markup)
        d["chat_id"], d["msg_id"] = sent.chat_id, sent.message_id
        _save_draft(c, test["id"], tg_id, d)
        _sync_state(c, tg_id, test["id"], d)
    return True


def clear_pending(tg_id: int) -> None:
    """main.py dagi /start chaqirilganda kutilayotgan kiritishni tozalaydi."""
    try:
        with _db() as c:
            _clear_state(c, tg_id)
    except Exception:  # noqa: BLE001
        pass


async def ask_code(update: Update) -> None:
    """Menyudagi "Rasch test" tugmasi bosilganda: test kodini so'raydi."""
    tg_id = update.effective_user.id
    with _db() as c:
        _set_state(c, tg_id, "code")
    await update.effective_message.reply_text(
        "🎯 Rasch test kodini yuboring:\n(Bekor qilish: /rcancel)", reply_markup=ReplyKeyboardRemove()
    )


async def admin_begin_create(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_id = update.effective_user.id
    context.user_data.pop("admin_state", None)
    with _db() as c:
        _set_state(c, tg_id, "a_name")
    await update.effective_message.reply_text(
        "🎯 Yangi Rasch test. Test nomini/raqamini kiriting (masalan: 55):\nBekor qilish: /rcancel",
        reply_markup=ReplyKeyboardRemove(),
    )


async def admin_begin_results(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_id = update.effective_user.id
    context.user_data.pop("admin_state", None)
    with _db() as c:
        _set_state(c, tg_id, "a_results")
    await update.effective_message.reply_text(
        "🎯 Qaysi Rasch test natijasi kerak? Test nomini kiriting (masalan: 55):\nBekor qilish: /rcancel",
        reply_markup=ReplyKeyboardRemove(),
    )


async def _back_to_admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    kb = _deps.get("admin_keyboard")
    if kb:
        context.user_data["admin_state"] = "action"
        await update.effective_message.reply_text("Yana amal tanlang 👇", reply_markup=kb())


async def cmd_rtest(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_id = update.effective_user.id
    if not _deps["get_user"](tg_id):
        await update.message.reply_text("Avval /start orqali ro'yxatdan o'ting.")
        return
    if context.args:
        ok = await _begin_test(update, context, context.args[0])
        if not ok:
            await update.message.reply_text("Test kodi topilmadi. Kodni tekshirib, qayta yuboring: /rtest KOD")
        return
    with _db() as c:
        _set_state(c, tg_id, "code")
    await update.message.reply_text("Rasch test kodini yuboring:")


async def cmd_rcancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with _db() as c:
        _clear_state(c, update.effective_user.id)
    await update.message.reply_text("Bekor qilindi. Javoblar varaqasidagi javoblaringiz saqlanib qoladi.")


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    parts = (q.data or "").split(":")
    if len(parts) < 3 or not parts[1].isdigit():
        await q.answer()
        return
    tid, act = int(parts[1]), parts[2]
    arg = parts[3] if len(parts) > 3 else ""
    tg_id = q.from_user.id

    with _db() as c:
        test = c.execute("SELECT * FROM rt_tests WHERE id = ?", (tid,)).fetchone()
        if not test:
            await q.answer("Test topilmadi.", show_alert=True)
            return
        sub = c.execute(
            "SELECT * FROM rt_submissions WHERE test_id = ? AND telegram_id = ?", (tid, tg_id)
        ).fetchone()
        if sub:
            await q.answer("Siz bu testni allaqachon topshirgansiz.", show_alert=True)
            return
        d = _load_draft(c, tid, tg_id)
        if not d:
            await q.answer("Sessiya topilmadi. /rtest KOD ni qayta yuboring.", show_alert=True)
            return

        d["chat_id"], d["msg_id"] = q.message.chat_id, q.message.message_id
        item = ITEMS[d["cur"]]
        toast = None

        if act == "a":
            if item_kind(item) == "text" or arg not in item_options(item):
                await q.answer()
                return
            d["answers"][item] = arg
            d["buf"] = ""
            if d["cur"] < N_ITEMS - 1:
                d["cur"] += 1
            else:
                d["view"] = "ov"
        elif act == "k":
            if item_kind(item) != "text":
                await q.answer()
                return
            keymap = {"dot": ".", "slash": "/", "minus": "-", "sq":"^2",
                      **{k:k+"(" for k in ("sin","cos","tg","ctg","ln","lg")}}
            if arg == "bs":
                d["buf"] = d["buf"][:-1]
            elif arg == "clr":
                d["buf"] = ""
            elif arg == "ok":
                if not d["buf"]:
                    await q.answer("Avval javob kiriting.", show_alert=True)
                    return
                d["answers"][item] = d["buf"]
                d["buf"] = ""
                if d["cur"] < N_ITEMS - 1:
                    d["cur"] += 1
                else:
                    d["view"] = "ov"
            else:
                ch = keymap.get(arg, arg if len(arg)==1 and arg in "0123456789()+×√∛π°^;!%e" else "")
                if len(d["buf"])+len(ch) <= MAX_INPUT_LEN:
                    d["buf"] += ch
                else:
                    toast = "Javob 60 belgidan oshmasin."
        elif act == "n":
            step = 1 if arg == "1" else -1
            new = d["cur"] + step
            if new < 0 or new >= N_ITEMS:
                toast = "Bu birinchi savol." if new < 0 else "Bu oxirgi savol. 📋 tugmasi orqali varaqni oching."
            else:
                d["cur"], d["buf"] = new, ""
        elif act == "g":
            if arg.isdigit() and 0 <= int(arg) < N_ITEMS:
                d["cur"], d["buf"], d["view"] = int(arg), "", "q"
        elif act == "ov":
            d["view"], d["buf"] = "ov", ""
        elif act == "fin":
            d["view"] = "fin"
        elif act == "back":
            d["view"] = "q"
        elif act == "sub":
            sub = _submit(c, test, tg_id, d["answers"])
            text = _result_text(c, test, sub, _user_name(tg_id, q.from_user.full_name))
            await q.answer("Test topshirildi ✅")
            await _safe_edit(context.bot, q.message.chat_id, q.message.message_id, text, None)
            return
        else:
            await q.answer()
            return

        _save_draft(c, tid, tg_id, d)
        _sync_state(c, tg_id, tid, d)
        text, markup = render(test, d)

    await q.answer(toast) if toast else await q.answer()
    await _safe_edit(context.bot, q.message.chat_id, q.message.message_id, text, markup)


# --------------------------------------------------------------------------- #
# Matnli kiritish (kod, yozma javob, admin yaratish bosqichlari)
# --------------------------------------------------------------------------- #
_ANS_LINE = re.compile(r"^\s*(\d{2})\s*([abAB])\s*[=:]?\s*(.+?)\s*$")


def parse_written_keys(text: str):
    """'36a=5' ko'rinishidagi 20 ta qatordan kalitlar lug'atini yasaydi."""
    out: dict[str, str] = {}
    for raw in re.split(r"[\n;]+", text):
        if not raw.strip():
            continue
        m = _ANS_LINE.match(raw)
        if not m:
            return None, f"Tushunarsiz qator: «{raw.strip()}». Format: 36a=5"
        num, part, ans = int(m.group(1)), m.group(2).lower(), m.group(3).strip()
        if not 36 <= num <= 45:
            return None, f"{num}{part}: misol raqami 36 dan 45 gacha bo'lishi kerak."
        out[f"{num}{part}"] = ans
    missing = [it for it in SECTIONS[2][1] if it not in out]
    if missing:
        return None, f"Yetishmayotgan javoblar ({len(missing)} ta): " + ", ".join(missing)
    return out, ""


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_id = update.effective_user.id
    text = (update.message.text or "").strip()

    with _db() as c:
        mode, data = _get_state(c, tg_id)
        if not mode:
            return

        # ---- talaba: test kodi ----
        if mode == "code":
            pass
        # ---- talaba: yozma javob ----
        elif mode == "ans_text":
            tid = data.get("test_id")
            test = c.execute("SELECT * FROM rt_tests WHERE id = ?", (tid,)).fetchone()
            d = _load_draft(c, tid, tg_id) if test else None
            if not d or d["view"] != "q" or item_kind(ITEMS[d["cur"]]) != "text":
                _clear_state(c, tg_id)
                return
            if len(text) > MAX_INPUT_LEN:
                await update.message.reply_text("Javob juda uzun. Qisqaroq yozing.")
                return
            d["answers"][ITEMS[d["cur"]]] = text
            d["buf"] = ""
            if d["cur"] < N_ITEMS - 1:
                d["cur"] += 1
            else:
                d["view"] = "ov"
            shown, markup = render(test, d)
            ok = False
            if d["chat_id"] and d["msg_id"]:
                ok = await _safe_edit(context.bot, d["chat_id"], d["msg_id"], shown, markup)
            if not ok:
                sent = await update.message.reply_text(shown, reply_markup=markup)
                d["chat_id"], d["msg_id"] = sent.chat_id, sent.message_id
            _save_draft(c, tid, tg_id, d)
            _sync_state(c, tg_id, tid, d)
            try:
                await update.message.delete()
            except Exception:  # noqa: BLE001
                pass
            return
        # ---- admin: yaratish bosqichlari ----
        elif mode.startswith("a_"):
            if not _deps["is_admin"](tg_id):
                _clear_state(c, tg_id)
                return
            await _admin_step(update, c, tg_id, mode, data, text, context)
            return
        else:
            _clear_state(c, tg_id)
            return

    # mode == "code" (DB ulanishi yopilgach)
    ok = await _begin_test(update, context, text)
    if not ok:
        await update.message.reply_text("Test kodi topilmadi. Qayta yuboring yoki /rcancel ni bosing.")


# --------------------------------------------------------------------------- #
# Admin
# --------------------------------------------------------------------------- #
def _find_test(c, arg: str):
    arg = (arg or "").strip()
    row = c.execute("SELECT * FROM rt_tests WHERE title = ?", (f"R-{arg}",)).fetchone()
    return row or c.execute("SELECT * FROM rt_tests WHERE access_code = ?", (arg.upper(),)).fetchone()


def _gen_code(c) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    while True:
        code = "".join(secrets.choice(alphabet) for _ in range(6))
        if not c.execute("SELECT 1 FROM rt_tests WHERE access_code = ?", (code,)).fetchone():
            return code


async def _admin_step(update, c, tg_id: int, mode: str, data: dict, text: str, context) -> None:
    msg = update.message
    if mode == "a_results":
        t = _find_test(c, text)
        if not t:
            await msg.reply_text("Bunday Rasch test topilmadi. Test nomini qayta kiriting (yoki /rcancel):")
            return
        _clear_state(c, tg_id)
        await _send_results(update, c, t, text)
        await _back_to_admin_panel(update, context)
        return

    if mode == "a_name":
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", text):
            await msg.reply_text("Nom faqat harf, raqam, - yoki _ dan iborat bo'lsin (masalan: 55). Qayta kiriting:")
            return
        if c.execute("SELECT 1 FROM rt_tests WHERE title = ?", (f"R-{text}",)).fetchone():
            await msg.reply_text("Bu nomdagi Rasch test mavjud. Boshqa nom kiriting:")
            return
        _set_state(c, tg_id, "a_k1", {"name": text})
        await msg.reply_text(
            "1-32 savollar kalitini yuboring: 32 ta harf (faqat a, b, c, d).\n"
            "Masalan: abcdabcdabcdabcdabcdabcdabcdabcd"
        )
        return

    if mode == "a_k1":
        keys = re.sub(r"[\s,]+", "", text).lower()
        if not re.fullmatch(r"[abcd]{32}", keys):
            await msg.reply_text(f"Aynan 32 ta harf kerak (a, b, c, d). Siz {len(keys)} ta yubordingiz. Qayta yuboring:")
            return
        data["k1"] = keys
        _set_state(c, tg_id, "a_k2", data)
        await msg.reply_text("33-35 savollar kalitini yuboring: 3 ta harf (a, b, c, d, e, f).\nMasalan: ecf")
        return

    if mode == "a_k2":
        keys = re.sub(r"[\s,]+", "", text).lower()
        if not re.fullmatch(r"[a-f]{3}", keys):
            await msg.reply_text("Aynan 3 ta harf kerak (a-f oralig'ida). Qayta yuboring:")
            return
        data["k2"] = keys
        _set_state(c, tg_id, "a_k3", data)
        await msg.reply_text(
            "36-45 misollar javoblarini yuboring. Har qatorga bittadan:\n\n"
            "36a=5\n36b=3/4\n37a=-2\n37b=0.5\n...\n45b=12\n\n"
            "Jami 20 ta qator (36a, 36b, ... 45a, 45b). Kasr va o'nlik ekvivalent hisoblanadi "
            "(3/4 = 0.75). Bir nechta to'g'ri javob bo'lsa | bilan ajrating: 36a=2|-2"
        )
        return

    if mode == "a_k3":
        written, err = parse_written_keys(text)
        if written is None:
            await msg.reply_text(f"❗ {err}\nQayta yuboring:")
            return
        keys = {}
        for i, ch in enumerate(data["k1"], start=1):
            keys[str(i)] = ch
        for i, ch in enumerate(data["k2"], start=33):
            keys[str(i)] = ch
        keys.update(written)
        code = _gen_code(c)
        c.execute(
            "INSERT INTO rt_tests (title, access_code, keys_json, created_at) VALUES (?, ?, ?, ?)",
            (f"R-{data['name']}", code, json.dumps(keys), _now()),
        )
        _clear_state(c, tg_id)
        await msg.reply_text(
            f"✅ Rasch test yaratildi: R-{data['name']}\n"
            f"Jami {N_ITEMS} ta band (1-32 A-D, 33-35 A-F, 36-45 a/b qism).\n\n"
            f"Test kodi: {code}\n"
            f"Talabalar uchun: /start → «🎯 Rasch test» tugmasi → mini ilovada kodni kiriting: {code}\n"
            f"Natijalar: admin paneldagi «🎯 Rasch natijalari» tugmasi"
        )
        await _back_to_admin_panel(update, context)


async def cmd_rcreate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tg_id = update.effective_user.id
    if not _deps["is_admin"](tg_id):
        await update.message.reply_text("Kechirasiz, sizda admin huquqi yo'q ⛔")
        return
    context.user_data.pop("admin_state", None)  # asosiy admin panel holatini tozalaymiz
    with _db() as c:
        _set_state(c, tg_id, "a_name")
    await update.message.reply_text("Yangi Rasch test. Test nomini/raqamini kiriting (masalan: 55):\nBekor qilish: /rcancel")


async def cmd_rtests(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _deps["is_admin"](update.effective_user.id):
        await update.message.reply_text("Kechirasiz, sizda admin huquqi yo'q ⛔")
        return
    with _db() as c:
        rows = c.execute(
            "SELECT t.title, t.access_code, (SELECT COUNT(*) FROM rt_submissions s WHERE s.test_id = t.id) AS n "
            "FROM rt_tests t ORDER BY t.id DESC"
        ).fetchall()
    if not rows:
        await update.message.reply_text("Hali Rasch test yo'q. /rcreate bilan yarating.")
        return
    await update.message.reply_text(
        "Rasch testlar:\n" + "\n".join(f"{r['title']} | kod: {r['access_code']} | topshirgan: {r['n']}" for r in rows)
    )


async def cmd_rdelete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _deps["is_admin"](update.effective_user.id):
        await update.message.reply_text("Kechirasiz, sizda admin huquqi yo'q ⛔")
        return
    if not context.args:
        await update.message.reply_text("Foydalanish: /rdelete 55")
        return
    with _db() as c:
        t = _find_test(c, context.args[0])
        if not t:
            await update.message.reply_text("Test topilmadi.")
            return
        delete_test(c, t["id"])
    await update.message.reply_text(f"{t['title']} o'chirildi.")


async def cmd_rcalib(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _deps["is_admin"](update.effective_user.id):
        await update.message.reply_text("Kechirasiz, sizda admin huquqi yo'q ⛔")
        return
    if not context.args:
        await update.message.reply_text("Foydalanish: /rcalib 55  (savol qiyinliklarini qayta hisoblaydi)")
        return
    with _db() as c:
        t = _find_test(c, context.args[0])
        if not t:
            await update.message.reply_text("Test topilmadi.")
            return
        info = calibrate(c, t["id"], min_students=10)
    if not info:
        await update.message.reply_text(
            f"Kalibrlash uchun kamida 10 ta topshiruv kerak. (Avtomatik hisoblash {MIN_STUDENTS} tadan keyin yoqiladi.)"
        )
        return
    lines = [f"✅ {t['title']} kalibrlandi ({info['n']} ta ishtirokchi).", "Qiyinlik (logit, + = qiyinroq):"]
    row = []
    for it in ITEMS:
        row.append(f"{it}: {info['difficulty'][it]:+.2f}")
        if len(row) == 4:
            lines.append("  ".join(row))
            row = []
    if row:
        lines.append("  ".join(row))
    if info["n"] < MIN_STUDENTS:
        lines.append(f"\n⚠️ Ishtirokchilar {MIN_STUDENTS} tadan kam, natija taxminiy.")
    await update.message.reply_text("\n".join(lines))


def build_results_workbook(c, t):
    """Natijalar Excel fayli. (BytesIO, fayl_nomi, ishtirokchilar_soni, rasch_bor) yoki (None, xabar, 0, False)."""
    if Workbook is None:
        return None, "openpyxl o'rnatilmagan.", 0, False
    subs = c.execute(
        "SELECT s.id, s.telegram_id, s.raw_score, s.submitted_at, u.first_name, u.last_name, u.region "
        "FROM rt_submissions s LEFT JOIN users u ON u.telegram_id = s.telegram_id WHERE s.test_id = ?",
        (t["id"],),
    ).fetchall()
    if not subs:
        return None, f"{t['title']} uchun hali natija yo'q.", 0, False
    table = score_table(c, t["id"])
    ok_by_sub: dict[int, dict[str, int]] = {}
    for r in c.execute(
        "SELECT a.submission_id, a.item, a.is_correct FROM rt_answers a "
        "JOIN rt_submissions s ON s.id = a.submission_id WHERE s.test_id = ?",
        (t["id"],),
    ).fetchall():
        ok_by_sub.setdefault(r["submission_id"], {})[r["item"]] = r["is_correct"]
    diff = {
        r["item"]: r["difficulty"]
        for r in c.execute("SELECT item, difficulty FROM rt_items WHERE test_id = ?", (t["id"],)).fetchall()
    }

    subs = sorted(subs, key=lambda r: (-r["raw_score"], r["submitted_at"]))
    wb = Workbook()
    ws = wb.active
    ws.title = "Natijalar"
    ws.append(
        ["#", "Ism", "Familiya", "Viloyat", "Telegram ID", "To'g'ri (xom)"]
        + [s_[0] for s_ in SECTIONS]
        + ["Rasch ball", "Sana"]
    )
    for i, r in enumerate(subs, start=1):
        secs = _section_scores(ok_by_sub.get(r["id"], {}))
        ball = table.get(r["raw_score"]) if table else None
        ws.append(
            [i, r["first_name"], r["last_name"], r["region"], r["telegram_id"], f"{r['raw_score']}/{N_ITEMS}"]
            + [f"{g}/{tot}" for _, g, tot in secs]
            + [ball if ball is not None else "-", r["submitted_at"]]
        )

    ws2 = wb.create_sheet("Savol tahlili")
    ws2.append(["Band", "To'g'ri javob %", "Qiyinlik (logit)"])
    n = len(subs)
    for it in ITEMS:
        got = sum(ok_by_sub.get(r["id"], {}).get(it, 0) for r in subs)
        ws2.append([it, round(100 * got / n, 1), round(diff[it], 2) if it in diff else "-"])

    ws3 = wb.create_sheet("Javoblar matritsasi")
    ws3.append(["Telegram ID"] + ITEMS)
    for r in subs:
        ws3.append([r["telegram_id"]] + [ok_by_sub.get(r["id"], {}).get(it, 0) for it in ITEMS])

    stream = io.BytesIO()
    wb.save(stream)
    stream.seek(0)
    return stream, f"{t['title']}-natijalar.xlsx", n, table is not None


async def _send_results(update: Update, c, t, arg: str) -> None:
    stream, name, n, has_rasch = build_results_workbook(c, t)
    if stream is None:
        await update.effective_message.reply_text(name)
        return
    cap = f"📊 {t['title']}: {n} ta ishtirokchi"
    if not has_rasch:
        cap += f"\nRasch ball hali hisoblanmadi (kamida {MIN_STUDENTS} ta ishtirokchi kerak yoki /rcalib {arg})."
    await update.effective_message.reply_document(document=InputFile(stream, filename=name), caption=cap)


async def cmd_rresults(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _deps["is_admin"](update.effective_user.id):
        await update.message.reply_text("Kechirasiz, sizda admin huquqi yo'q ⛔")
        return
    if not context.args:
        await update.message.reply_text("Foydalanish: /rresults 55")
        return
    with _db() as c:
        t = _find_test(c, context.args[0])
        if not t:
            await update.message.reply_text("Test topilmadi.")
            return
        await _send_results(update, c, t, context.args[0])


# --------------------------------------------------------------------------- #
# Admin (veb) uchun yordamchilar
# --------------------------------------------------------------------------- #
NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,20}")


def validate_keys(mc, written):
    """Veb formadan kelgan kalitlarni tekshiradi -> (keys, xato)."""
    if not isinstance(mc, dict) or not isinstance(written, dict):
        return None, "Noto'g'ri ma'lumot."
    keys: dict[str, str] = {}
    missing: list[str] = []
    for it in ITEMS:
        if item_kind(it) == "text":
            v = str(written.get(it, "")).strip()
            if not v:
                missing.append(it)
            elif not _ANSWER_RE.fullmatch(v):
                return None, f"{it}: javobda ruxsat etilmagan belgi bor yoki juda uzun (60 belgigacha)."
            else:
                keys[it] = v
        else:
            v = str(mc.get(it, "")).strip().lower()
            if v not in item_options(it):
                missing.append(it)
            else:
                keys[it] = v
    if missing:
        shown = ", ".join(missing[:15]) + (" …" if len(missing) > 15 else "")
        return None, f"{len(missing)} ta kalit kiritilmagan: {shown}"
    return keys, ""


def create_test(c, name: str, keys: dict):
    name = (name or "").strip()
    if not NAME_RE.fullmatch(name):
        return None, "Test nomi faqat harf, raqam, - yoki _ dan iborat bo'lsin (20 tagacha)."
    if c.execute("SELECT 1 FROM rt_tests WHERE title = ?", (f"R-{name}",)).fetchone():
        return None, f"R-{name} nomli test allaqachon mavjud."
    code = _gen_code(c)
    c.execute(
        "INSERT INTO rt_tests (title, access_code, keys_json, created_at) VALUES (?, ?, ?, ?)",
        (f"R-{name}", code, json.dumps(keys), _now()),
    )
    return c.execute("SELECT * FROM rt_tests WHERE access_code = ?", (code,)).fetchone(), ""


def regrade_test(c, test_id: int) -> int:
    """Kalitlar o'zgargach, topshirilgan javoblarni qaytadan tekshiradi. O'zgargan natijalar sonini qaytaradi."""
    t = c.execute("SELECT keys_json FROM rt_tests WHERE id = ?", (test_id,)).fetchone()
    keys = json.loads(t["keys_json"])
    changed = 0
    for sub in c.execute("SELECT id, raw_score FROM rt_submissions WHERE test_id = ?", (test_id,)).fetchall():
        raw = 0
        for a in c.execute("SELECT item, answer, is_correct FROM rt_answers WHERE submission_id = ?", (sub["id"],)).fetchall():
            ok = int(is_correct(a["item"], a["answer"], keys.get(a["item"], "")))
            raw += ok
            if ok != a["is_correct"]:
                c.execute(
                    "UPDATE rt_answers SET is_correct = ? WHERE submission_id = ? AND item = ?",
                    (ok, sub["id"], a["item"]),
                )
        if raw != sub["raw_score"]:
            changed += 1
            c.execute("UPDATE rt_submissions SET raw_score = ? WHERE id = ?", (raw, sub["id"]))
    c.execute("DELETE FROM rt_items WHERE test_id = ?", (test_id,))  # qayta kalibrlanadi
    return changed


def update_test_keys(c, test_id: int, keys: dict) -> int:
    c.execute("UPDATE rt_tests SET keys_json = ? WHERE id = ?", (json.dumps(keys), test_id))
    return regrade_test(c, test_id)


def delete_test(c, test_id: int) -> None:
    c.execute("DELETE FROM rt_answers WHERE submission_id IN (SELECT id FROM rt_submissions WHERE test_id = ?)", (test_id,))
    for tbl in ("rt_submissions", "rt_drafts", "rt_items"):
        c.execute(f"DELETE FROM {tbl} WHERE test_id = ?", (test_id,))
    c.execute("DELETE FROM rt_tests WHERE id = ?", (test_id,))


def list_tests(c) -> list[dict]:
    rows = c.execute(
        "SELECT t.id, t.title, t.access_code, t.created_at, "
        "(SELECT COUNT(*) FROM rt_submissions s WHERE s.test_id = t.id) AS n, "
        "(SELECT COUNT(*) FROM rt_items i WHERE i.test_id = t.id) AS cal "
        "FROM rt_tests t ORDER BY t.id DESC"
    ).fetchall()
    return [dict(r) | {"calibrated": r["cal"] > 0} for r in rows]


# --------------------------------------------------------------------------- #
# Ulash
# --------------------------------------------------------------------------- #
def register(application, *, db_conn, is_admin, get_user, admin_keyboard=None) -> None:
    """Handlerlarni mavjud Application ga qo'shadi (asosiy handlerlardan keyin chaqiring)."""
    configure(db_conn=db_conn, is_admin=is_admin, get_user=get_user, admin_keyboard=admin_keyboard)
    application.add_handler(CommandHandler("rtest", cmd_rtest))
    application.add_handler(CommandHandler("rcancel", cmd_rcancel))
    application.add_handler(CommandHandler("rcreate", cmd_rcreate))
    application.add_handler(CommandHandler("rtests", cmd_rtests))
    application.add_handler(CommandHandler("rdelete", cmd_rdelete))
    application.add_handler(CommandHandler("rcalib", cmd_rcalib))
    application.add_handler(CommandHandler("rresults", cmd_rresults))
    application.add_handler(CallbackQueryHandler(on_callback, pattern=r"^rt:"))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & _PendingText(), on_text))
