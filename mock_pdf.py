from io import BytesIO
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.pagesizes import A4
from reportlab.lib.colors import HexColor
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.graphics.barcode import createBarcodeDrawing

MODES = {
    "V": "Vaznli T-ball (sinov)",
    "F": "Taxminiy • teng qiyinlik",
    "T": "Rasch 1PL • qotirilgan shkala (0–75)",
    "W": "Murakkablik bo‘yicha vaznli",
    "R": "Rasch 1PL",
}
for face, path in [("D", "DejaVuSans.ttf"), ("B", "dejavu-sans-bold.ttf")]:
    pdfmetrics.registerFont(TTFont(face, str(Path(__file__).with_name(path))))
W, H = A4
ink = "#122D49"
blue = "#2157A1"
pine = "#075649"
muted = "#466579"
white = "#FFFFFF"


def write(c, x, y, s, size=10, face="D", color=ink, center=False, width=490):
    s = str(s)
    size = min(size, width * size / max(1, pdfmetrics.stringWidth(s, face, size)))
    if size < 6:
        size = 6
        while pdfmetrics.stringWidth(s + "…", face, size) > width:
            s = s[:-1]
        s += "…"
    c.setFillColor(HexColor(color))
    c.setFont(face, size)
    (c.drawCentredString if center else c.drawString)(x, H - y, s)


def box(c, x, y, w, h, color, r=0):
    c.setFillColor(HexColor(color))
    c.roundRect(x, H - y - h, w, h, r, stroke=0, fill=1)


from base64 import b64decode
from math import sin, cos, pi, sqrt
from reportlab.lib.utils import ImageReader

# Original neutral avatar provided for PRIME TEST.
AVATAR = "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"


def ornament(c, radius):
    path = c.beginPath()
    for k in range(6):
        a = k * pi / 3

        def pt(x, y):
            return radius * (x * cos(a) - y * sin(a)), radius * (
                y * cos(a) + x * sin(a)
            )

        path.moveTo(*pt(0, 0))
        path.curveTo(*pt(0.32, 0.04), *pt(0.38, 0.29), *pt(0.5, 1 / sqrt(12)))
        path.curveTo(*pt(0.62, 0.29), *pt(0.68, 0.04), *pt(1, 0))
        path.curveTo(*pt(0.68, -0.04), *pt(0.62, -0.29), *pt(0.5, -1 / sqrt(12)))
        path.curveTo(*pt(0.38, -0.29), *pt(0.32, -0.04), *pt(0, 0))
        path.close()
    c.drawPath(path)


def paper(c):
    c.radialGradient(
        W / 2,
        H * 0.51,
        490,
        [HexColor(x) for x in ("#fffefa", "#f7f0db", "#e4cf94", "#c7a958")],
        [0, 0.43, 0.84, 1],
        extend=True,
    )
    c.beginForm("silk", -10, -10, 105, 105)
    c.setStrokeColor(HexColor("#fffdf4"))
    c.setLineWidth(0.32)
    for j in range(8):
        for i in range(6):
            c.saveState()
            c.translate(15 * i + 7.5 * (j % 2), j * 7.5 * sqrt(3))
            ornament(c, 7.5)
            c.restoreState()
    c.endForm()
    for j in range(9):
        for i in range(7):
            c.saveState()
            c.translate(90 * i, 60 * sqrt(3) * j)
            c.doForm("silk")
            c.restoreState()
    for d, w, col in [
        (12, 2.6, "#fffeef"),
        (15, 1.2, "#98752e"),
        (18, 1.6, "#fffdf0"),
        (21, 0.45, "#b6984c"),
    ]:
        c.setLineWidth(w)
        c.setStrokeColor(HexColor(col))
        c.rect(d, d, W - 2 * d, H - 2 * d)
    for flip in (0, 1):
        c.saveState()
        if flip:
            c.translate(W, H)
            c.rotate(180)
        clip = c.beginPath()
        clip.rect(17, 17, 165, 165)
        c.clipPath(clip, stroke=0)
        c.setStrokeColor(HexColor("#fffff6"))
        c.setLineWidth(2.6)
        for x, y in [(17, 17), (91, 17), (54, 17 + 37 * sqrt(3))]:
            c.saveState()
            c.translate(x, y)
            ornament(c, 37)
            c.restoreState()
        c.restoreState()


PRIME_LOGO = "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"


def certificate(title, date, mode, r):
    out = BytesIO()
    c = Canvas(out, pagesize=A4, pageCompression=1)
    c.setTitle("PRIME TEST • Sinov sertifikati • " + title)
    c.setAuthor("PRIME TEST")
    paper(c)
    black = "#21190e"
    gold = "#89661f"

    def txt(x, y, s, size=12, b=False, mid=False, w=480, color=black):
        s = str(s).replace("ʻ", "‘").replace("ʼ", "’")
        face = "Times-Bold" if b else "Times-Roman"
        try:
            s.encode("cp1252")
        except UnicodeEncodeError:
            face = "B" if b else "D"
        write(c, x, y, s, size, face, color, mid, w)

    def rule(y, heavy=False):
        box(c, 50, y, W - 100, 1.7 if heavy else 0.5, black if heavy else "#b7a77c")

    cx = W / 2
    c.saveState()
    c.setBlendMode("Multiply")
    c.drawImage(ImageReader(BytesIO(b64decode(PRIME_LOGO))), cx - 65, H - 154, 130, 130)
    c.restoreState()
    txt(cx, 145, "PRIME TEST", 17, True, True)
    txt(cx, 163, "MATEMATIKA TEST PLATFORMASI", 12, True, True)
    rule(184, True)
    txt(cx, 211, "MATEMATIKA FANIDAN SINOV IMTIHONI", 14, True, True)
    txt(cx, 231, "NATIJASI TO‘G‘RISIDA SERTIFIKAT", 14, True, True)
    txt(53, 261, "Sertifikat raqami")
    txt(354, 261, "PT–" + r["code"], 12, True, w=183)
    rule(274)
    for j, (a, b) in enumerate(
        [
            ("Test nomi", title),
            ("Familiyasi", r["last_name"].upper()),
            ("Ismi", r["first_name"].upper()),
            ("Hudud", r["region"].upper()),
        ]
    ):
        txt(53, 301 + 23 * j, a)
        txt(220, 301 + 23 * j, b, 12, True, w=237)
    c.drawImage(ImageReader(BytesIO(b64decode(AVATAR))), 470, H - 376, 69, 88)
    c.setStrokeColor(HexColor("#8a8065"))
    c.setLineWidth(0.7)
    c.rect(470, H - 376, 69, 88)
    rule(388)
    scored = r["score"] is not None
    result = f"{r['score']:.2f}" if scored else f"{r['raw']} / {len(r['bits'])}"
    for j, (a, b) in enumerate(
        [
            ("Umumta’lim fani", "Matematika (O‘zbek)"),
            ("Umumiy to‘plagan bali" if scored else "To‘g‘ri javoblar", result),
            ("Umumiy ballga nisbatan foiz ko'rsatkichi" if scored else
             "To‘g‘ri javoblar ulushi", f"{r['pct']:.2f} %"),
            ("Sertifikat darajasi", r["level"] if scored else "Hisoblanmadi"),
        ]
    ):
        txt(53, 413 + j * 25, a, 13)
        txt(347, 413 + j * 25, b, 14, True, w=190)
    rule(504)
    for j, (a, b) in enumerate(
        [
            
            ("Algebra", f"{r['alg']:.2f}" if scored else f"{r['alg']} ta to‘g‘ri"),
            ("Geometriya", f"{r['geo']:.2f}" if scored else f"{r['geo']} ta to‘g‘ri"),
            
        ]
    ):
        txt(54, 530 + j * 23, a)
        txt(347, 530 + j * 23, b, 12, True, w=190)
    rule(636)
    txt(53, 659, "Berilgan sana")
    txt(140, 659, date, 12, True)
    txt(369, 659, "@Matematika_prime", 12, True)
    code = createBarcodeDrawing(
        "QR",
        value=f"PRIME TEST | {title} | {r['code']} | {date} | {result} | {r['level']}",
        width=94,
        height=94,
    )
    box(c, cx - 47, 672, 94, 94, white)
    code.drawOn(c, cx - 47, H - 766)
    txt(
        cx,
        789,
        "Sinov natijasi. Davlat sertifikati o‘rnini bosmaydi.",
        11,
        True,
        True,
        380,
    )
    c.save()
    return out.getvalue()


def report(title, date, mode, rows, stats):
    """Draw the participant list. Keep the existing bot callback signature."""
    out = BytesIO()
    c = Canvas(out, pagesize=A4)
    c.setTitle(title + " • Test natijalari")
    c.setAuthor("Matematika Prime")
    scored = not rows or rows[0]["score"] is not None
    columns = ("O‘rin", "Ism Familiya (hudud)", "Algebra", "Geometriya",
               "Ball" if scored else "To‘g‘ri", "Daraja", "Foiz")
    widths = (28.8, 171.15, 49.1, 57.96, 44.04, 45.03, 49.08)
    width = sum(widths)
    left = (W - width) / 2
    row_min = 26.28
    size = 8.52
    leading = 10.6
    bottom = H - 54

    def heading():
        # The channel name is a real Telegram link in every page header.
        x, y = 157.94, 64.2
        channel = "@matematika_prime"
        for part in ("Bu mock test ", channel, " telegram kanalida olindi!"):
            end = x + pdfmetrics.stringWidth(part, "Times-Roman", 9.96)
            color = "#AFCDD5" if part == channel else "#000000"
            write(c, x, y, part, 9.96, "Times-Roman", color)
            if part == channel:
                c.setStrokeColor(HexColor(color))
                c.setLineWidth(0.48)
                c.line(x, H - y - 1.32, end, H - y - 1.32)
                c.linkURL("https://t.me/matematika_prime",
                          (x, H - y - 3, end, H - y + 10), relative=0)
            x = end
        top = 93.26
        box(c, left, top, width, row_min, "#000000")
        x = left
        for i, (label, w) in enumerate(zip(columns, widths)):
            write(c, x + (5.28 if i == 1 else w / 2), top + 15.72, label,
                  8.04, "Times-Bold", white, i != 1, w - 5)
            x += w
        return top + row_min

    def participant(r):
        name = " ".join(f"{r['first_name']} {r['last_name']}".split())
        region = " ".join(str(r["region"] or "").split())
        if region:
            name += f" ({region})"
        face = "Times-Roman"
        try:
            name.encode("cp1252")
        except UnicodeEncodeError:
            face = "D"  # Cyrillic and Uzbek letters outside WinAnsi.
        limit = widths[1] - 10.56
        lines, current = [], ""
        for word in name.split():
            part = (current + " " + word).strip()
            if pdfmetrics.stringWidth(part, face, size) <= limit:
                current = part
                continue
            if current:
                lines.append(current)
            current = ""
            for char in word:
                if pdfmetrics.stringWidth(current + char, face, size) > limit:
                    lines.append(current)
                    current = ""
                current += char
        return face, lines + [current]

    y = heading()
    if not rows:
        write(c, W / 2, y + 16, "Hech kim javob topshirmagan.", size,
              "Times-Roman", ink, True)
    for index, r in enumerate(rows):
        face, lines = participant(r)
        height = max(row_min, 7 + len(lines) * leading)
        if y + height > bottom:
            c.showPage()
            y = heading()
        if index % 2 == 0:
            box(c, left, y, width, height, "#F0F3F7")
        baseline = y + height / 2 + 2.70
        x = left
        values = (r["rank"], None, f"{r['alg']:.2f}" if scored else str(r["alg"]),
                  f"{r['geo']:.2f}" if scored else str(r["geo"]),
                  f"{r['score']:.2f}" if scored else f"{r['raw']}/{len(r['bits'])}",
                  r["level"], f"{r['pct']:.2f}%")
        for i, (value, w) in enumerate(zip(values, widths)):
            if i == 1:
                first = baseline - (len(lines) - 1) * leading / 2
                for j, part in enumerate(lines):
                    write(c, x + 5.28, first + j * leading, part, size, face,
                          ink, False, w - 10.56)
            else:
                font = "Times-Bold" if i in (4, 5) else "Times-Roman"
                write(c, x + w / 2, baseline, value, size, font, ink, True, w - 5)
            x += w
        y += height
    c.save()
    return out.getvalue()
