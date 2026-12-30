"""
Новые карточки в цветах сайта школы (зелёный, розовый, жёлтый, мятный).

Каждая карточка — маленькая веб-страница 1080x1080, которую снимает Chrome (на серверах GitHub
он уже установлен). Если Chrome недоступен, cards.py нарисует карточку старым способом.
Шрифты лежат в fonts_web.css. У каждого вида три цветовых варианта, они меняются по неделям.
"""
import base64
import html
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from PIL import Image

BASE = Path(__file__).resolve().parent
GREEN, MID, DARK, MINT = "#0b4332", "#17694c", "#072e22", "#eaf4ec"
PINK, ROSE, YEL, CREAM, WHITE = "#ff4f8b", "#ffe4ee", "#ffd447", "#fff4cc", "#ffffff"
HOT = "#e8246c"  # розовый потемнее, для мелкого текста
GLYPH = {"k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟"}
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
esc = html.escape


def _b64(path):
    return base64.b64encode(Path(path).read_bytes()).decode()


@lru_cache(maxsize=None)
def _base_css():
    logo = "data:image/png;base64," + _b64(BASE / "logo_white.png")
    return ((BASE / "fonts_web.css").read_text(encoding="utf-8")
            + "@font-face{font-family:PC;src:url(data:font/ttf;base64," + _b64(BASE / "fonts" / "DejaVuSans.ttf") + ")}"
            + """
*{box-sizing:border-box;margin:0}html,body{width:1080px;height:1080px;overflow:hidden}
body{position:relative;font-family:Man}
.a{position:absolute}.fit{overflow:hidden}
.pc{font-family:PC;line-height:1;position:absolute;display:flex;align-items:center;justify-content:center}
.w{color:#fff;-webkit-text-stroke:9px #072e22;paint-order:stroke fill}
.b{color:#072e22;-webkit-text-stroke:7px #fff;paint-order:stroke fill}
.logo{position:absolute;background:var(--c);-webkit-mask:url(LOGO) center/contain no-repeat;mask:url(LOGO) center/contain no-repeat}
""".replace("LOGO", logo))


# Уменьшает шрифт в блоках .fit, пока текст не поместится
FIT_JS = """<script>document.fonts.ready.then(()=>{document.querySelectorAll('.fit').forEach(e=>{
let s=parseFloat(getComputedStyle(e).fontSize);
while(s>20&&(e.scrollHeight>e.clientHeight+1||e.scrollWidth>e.clientWidth+1)){s-=1;e.style.fontSize=s+'px'}})})</script>"""


def _logo(x, y, h, c):
    return f'<div class="logo" style="left:{x}px;top:{y}px;width:{h}px;height:{h}px;--c:{c}"></div>'


def _pc(ch, x, y, s, k=0.9):
    return (f'<div class="pc {"w" if ch.isupper() else "b"}" style="left:{x}px;top:{y}px;width:{s}px;'
            f'height:{s}px;font-size:{int(s * k)}px">{GLYPH[ch.lower()]}</div>')


def _week(meta):
    """Номер недели поста: по нему по очереди меняются цветовые варианты."""
    try:
        return datetime.strptime(meta["when"][:10], "%Y-%m-%d").toordinal() // 7
    except (KeyError, ValueError):
        return sum(map(ord, meta.get("title", "")))


def _var(meta, options, weeks=1):
    """weeks: раз в сколько недель выходит рубрика (чтобы цвет менялся от выпуска к выпуску)."""
    return options[_week(meta) // weeks % len(options)]


def _split(s, sep="|"):
    return [x.strip() for x in (s or "").split(sep) if x.strip()]


# ---------- доска во весь кадр ----------

def _cells(fen, flip):
    out = {}
    for r, row in enumerate(fen.split()[0].split("/")):
        f = 0
        for ch in row:
            if ch.isdigit():
                f += int(ch)
            else:
                out[(7 - f, 7 - r) if flip else (f, r)] = ch
                f += 1
    return out


def _xy(name, flip):
    f, r = ord(name[0]) - 97, 8 - int(name[1])
    return (7 - f, 7 - r) if flip else (f, r)


def _free_box(busy):
    """Самое удобное пустое место на доске для плашки с условием."""
    for w, h in ((5, 2), (4, 2), (8, 1), (7, 1), (3, 3), (6, 1), (3, 2), (2, 4), (2, 3)):
        best = None
        for x in range(9 - w):
            for y in range(9 - h):
                if any(x <= bx < x + w and y <= by < y + h for bx, by in busy):
                    continue
                gap = min((max(x - bx, bx - x - w + 1, 0) + max(y - by, by - y - h + 1, 0) for bx, by in busy), default=9)
                score = (gap, -(x == 0) - (y + h == 8))  # не закрываем подписи клеток без нужды
                if best is None or score > best[0]:
                    best = (score, (x, y, w, h))
        if best:
            return best[1]
    return None


def _board(meta, text, marks=(), arrow=None):
    text = re.sub(r"(\d) (?=ход)", "\\1\u00a0", text)  # «2 хода» не разрываем переносом
    light, dark, box, ink = _var(meta, [(MINT, MID, PINK, WHITE), (ROSE, PINK, GREEN, WHITE), (CREAM, "#f2b90f", GREEN, WHITE)])
    flip = meta.get("flip", "").lower() in ("yes", "да", "1", "true")
    cells = _cells(meta["fen"], flip)
    busy = set(cells) | {_xy(m, flip) for m in marks}
    if arrow:
        (x0, y0), (x1, y1) = (_xy(a, flip) for a in arrow)
        n = max(abs(x1 - x0), abs(y1 - y0), 1) * 3
        busy |= {(int(x0 + (x1 - x0) * i / n + 0.5), int(y0 + (y1 - y0) * i / n + 0.5)) for i in range(n + 1)}
    spot = _free_box(busy)
    s, ox, oy = (135, 0, 0) if spot else (108, 108, 196)
    out = ""
    for y in range(8):
        for x in range(8):
            c = light if (x + y) % 2 == 0 else dark
            out += f'<div class=a style="left:{ox + x * s}px;top:{oy + y * s}px;width:{s}px;height:{s}px;background:{c}"></div>'
    for m in marks:
        x, y = _xy(m, flip)
        out += (f'<div class=a style="left:{ox + x * s}px;top:{oy + y * s}px;width:{s}px;height:{s}px;'
                f'box-shadow:inset 0 0 0 12px {box}"></div>')
    lab = "position:absolute;font:800 24px Man;opacity:.75;color:"
    for i in range(8):
        f, r = "abcdefgh"[7 - i if flip else i], i + 1 if flip else 8 - i
        out += f'<div style="{lab}{light if (i + 7) % 2 else GREEN};left:{ox + (i + 1) * s - 24}px;top:{oy + 8 * s - 34}px">{f}</div>'
        out += f'<div style="{lab}{light if i % 2 else GREEN};left:{ox + 8}px;top:{oy + i * s + 3}px">{r}</div>'
    if arrow:
        ax, ay, bx, by = (v for p in ((x0, y0), (x1, y1)) for v in (ox + p[0] * s + s / 2, oy + p[1] * s + s / 2))
        d = max(((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5, 1)
        ux, uy = (bx - ax) / d, (by - ay) / d
        ex, ey = bx - ux * s * 0.42, by - uy * s * 0.42
        hx, hy, k = ex - ux * s * 0.36, ey - uy * s * 0.36, s * 0.27
        arrow_svg = (f'<svg class=a style="left:0;top:0;opacity:.88" width=1080 height=1080><path d="M{ax} {ay}L{hx} {hy}" stroke="{box}" '
                     f'stroke-width="{s * 0.17:.0f}"/><path d="M{ex} {ey}L{hx - uy * k} {hy + ux * k}L{hx + uy * k} {hy - ux * k}z" fill="{box}"/></svg>')
    else:
        arrow_svg = ""
    out += arrow_svg + "".join(_pc(ch, ox + x * s, oy + y * s, s) for (x, y), ch in cells.items())
    if spot:
        x, y, w, h = spot
        pad = 14 if h == 1 else 30
        out += (f'<div class="a fit" style="left:{x * s}px;top:{y * s}px;width:{w * s}px;height:{h * s}px;background:{box};color:{ink};'
                f'padding:{pad}px 38px;font:700 {84 if h > 1 else 72}px/1.18 Oswald">{esc(text)}</div>')
        taken = busy | {(x + i, y + j) for i in range(w) for j in range(h)}
        free = [(cx, cy) for cx, cy in ((7, 0), (6, 1), (5, 0), (7, 2), (3, 0), (4, 1), (6, 3), (7, 4), (6, 5), (5, 6), (4, 5))
                if (cx, cy) not in taken]
        if free and len(cells) <= 12:  # на полной доске щит можно принять за фигуру
            cx, cy = free[0]
            out += _logo(cx * s + 12, cy * s + 12, s - 24, GREEN if (cx + cy) % 2 == 0 else light)
        bg = light
    else:
        out += (f'<div class="a fit" style="left:108px;top:30px;width:700px;height:140px;color:{WHITE};font:700 66px/1.05 Oswald;'
                f'display:flex;align-items:center">{esc(text)}</div>') + _logo(840, 26, 144, WHITE)
        bg = GREEN
    return f"body{{background:{bg}}}", out


def _puzzle(meta):
    sub = meta.get("subtitle") or meta.get("goal", "Мат в 1 ход")
    return _board(meta, sub.replace(" начинают и ", " "))


def _answer(meta):
    mv = meta.get("move", "")
    res = meta.get("result", "").strip().lower()
    text = meta.get("san", "").strip() + (" " + re.sub(r"(^|[.!] )(.)", lambda m: m[1] + m[2].upper(), res) if res else "")
    return _board(meta, text, marks=meta.get("targets", "").split(), arrow=(mv[:2], mv[2:4]) if len(mv) >= 4 else None)


# ---------- бланк партии и листок с советами ----------

def _game(meta):
    bg = _var(meta, [PINK, YEL, MID], 3)
    moves = [m.split() for m in _split(meta.get("moves"))]
    mark = re.match(r"(\d+)([wb])", meta.get("mark", ""))
    n = max(8, len(moves))
    rh = 690 / n
    row = "".join(
        f'<div class=a style="left:0;top:{i * rh}px;width:560px;height:{rh + 2}px;border:2px solid #a9cdb6"></div>'
        f'<div class=a style="left:0;top:{i * rh}px;width:70px;line-height:{rh}px;text-align:center;font-size:28px;color:#5f726a">{i + 1}</div>'
        + "".join(f'<div class=a style="left:{92 + 245 * j}px;top:{i * rh}px;font:700 {min(58, rh * 0.68):.0f}px/{rh}px Caveat;color:{MID}">{esc(m)}</div>'
                  for j, m in enumerate(moves[i] if i < len(moves) else [])) for i in range(n))
    row += "".join(f'<div class=a style="left:{x}px;top:0;width:2px;height:690px;background:#a9cdb6"></div>' for x in (70, 315))
    note = ""
    if mark:
        i, j = int(mark[1]) - 1, "wb".index(mark[2])
        cy, cx = (i + 0.5) * rh, 92 + 245 * j + 62
        low = cy > 430  # у нижних строк подпись ставим так, чтобы она заканчивалась у стрелки
        ty = min(cy + 60, 670) - 290 if low else max(cy - 60, 0)
        note = (f'<svg class=a style="left:0;top:0;overflow:visible" width=900 height=690 fill=none stroke="{HOT}" stroke-width=7 stroke-linecap=round>'
                f'<ellipse cx={cx} cy={cy} rx=106 ry={rh * 0.47} transform="rotate(-3 {cx} {cy})"/>'
                f'<path d="M{cx + 92} {cy + rh * 0.3}Q{(cx + 640) / 2} {cy + rh * 0.62} 572 {cy + 6}m-34 -14l36 13-24 32"/></svg>'
                f'<div class="a fit" style="left:586px;top:{ty}px;width:266px;height:290px;font:700 50px/1.1 Caveat;color:{HOT};'
                f'display:flex;align-items:{"flex-end" if low else "flex-start"};padding:0 4px 16px 0"><span>{esc(meta.get("note", ""))}</span></div>')
    return (f"body{{background:{bg}}}",
            f'<div class=a style="left:70px;top:56px;width:940px;height:1090px;background:#fdfefc;box-shadow:0 20px 50px #021a1255;transform:rotate(-1.6deg)">'
            f'<div class="a fit" style="left:50px;top:36px;width:840px;height:104px;font:700 68px/1.35 Oswald;color:{GREEN};white-space:nowrap">{esc(meta["title"])}</div>'
            f'<div class=a style="left:46px;top:158px;width:860px;height:690px">{row}{note}</div></div>' + _logo(836, 880, 140, GREEN))


def _tips(meta):
    bg, pen = _var(meta, [(YEL, MID), (MID, HOT), (PINK, MID)], 3)
    items = [x.partition("::") for x in _split(meta.get("lines"))][:6]
    li = "".join(f'<div style="display:flex;gap:.35em;margin-bottom:.32em"><b style="color:{HOT if pen == MID else MID}">{i}.</b><div>{esc(m)}'
                 + (f'<div style="font-size:.74em;line-height:1.05;color:#33473f">{esc(d)}</div>' if d else "") + "</div></div>"
                 for i, (m, _, d) in enumerate(items, 1))
    holes = "".join(f'<div class=a style="left:26px;top:{70 + i * 108}px;width:30px;height:30px;border-radius:50%;background:{bg}"></div>' for i in range(9))
    note = meta.get("note", "")
    return (f"body{{background:{bg}}}",
            f'<div class=a style="left:80px;top:48px;width:920px;height:984px;background:#fdfefc repeating-linear-gradient(#0000 0 58px,#cfe3d6 58px 60px);'
            f'box-shadow:0 20px 50px #021a1255;transform:rotate(1.2deg)">{holes}'
            f'<div class="a fit" style="left:96px;top:38px;width:770px;height:172px;font:700 76px/1.1 Oswald;color:{GREEN}">{esc(meta["title"])}</div>'
            f'<div class="a fit" style="left:96px;top:222px;width:780px;height:560px;font:700 62px/1.02 Caveat;color:{pen}">{li}</div>'
            + (f'<div class="a fit" style="left:96px;top:812px;width:610px;height:124px;font:800 36px/1.28 Man;color:{GREEN};display:flex;align-items:center">{esc(note)}</div>' if note else "")
            + "</div>" + _logo(832, 852, 140, GREEN))


# ---------- часы, термин, переписка, газета ----------

def _quiz(meta):
    bg, shade, ring, ink = _var(meta, [(YEL, "#f2bd1f", PINK, DARK), (PINK, "#e93f7b", YEL, WHITE), (ROSE, "#ffc4d8", YEL, DARK)], 3)
    k = _week(meta)

    def dial(x, m, h):
        t = "".join(f'<line x1=0 y1=-150 x2=0 y2={-116 if i % 5 == 0 else -130} stroke="#222" stroke-width={9 if i % 5 == 0 else 4} transform="rotate({i * 6})"/>' for i in range(60))
        return (f'<g transform="translate({x},560)"><circle r=182 fill="{ring}"/><circle r=166 fill="#fffdf6"/>{t}'
                f'<line y2=-78 stroke="#222" stroke-width=15 stroke-linecap=round transform="rotate({h * 30 + m / 12})"/>'
                f'<line y2=-118 stroke="#222" stroke-width=9 stroke-linecap=round transform="rotate({m})"/>'
                f'<path d="M0 -150l-13 -4 0 34 13 -8z" fill="{HOT}" transform="rotate(352)"/><circle r=13 fill="#222"/></g>')
    opt = "".join(f'<div class=a style="left:{x}px;top:768px;width:430px;text-align:center;font:800 60px Man;color:{YEL}">{n}</div>'
                  f'<div class="a fit" style="left:{x}px;top:846px;width:430px;height:124px;text-align:center;font:800 42px/1.18 Man;color:#fff">{esc(meta.get(v, ""))}</div>'
                  for x, n, v in ((85, "А", "a"), (565, "Б", "b")))
    return (f"body{{background:{bg};color:{ink}}}",
            f'<div class="a fit" style="left:60px;top:42px;width:810px;height:224px;font:700 96px/1.12 Oswald">{esc(meta["title"])}</div>'
            f'<svg class=a width=1080 height=1080 style="left:0;top:0"><rect y=975 width=1080 height=105 fill="{shade}"/>'
            f'<rect x=225 y=286 width=150 height=70 rx=10 fill="{ring}"/><rect x=705 y=312 width=150 height=46 rx=10 fill="{ring}"/>'
            f'<rect x=60 y=346 width=960 height=652 rx=36 fill="{GREEN}"/><rect x=60 y=346 width=960 height=20 rx=10 fill="{MID}"/>'
            f'{dial(300, 300 + k * 6 % 54, 11)}{dial(780, 90 + k * 12 % 150, 11)}</svg>{opt}' + _logo(900, 46, 130, ink))


# Рисунки к терминам: фигуры (буква@столбец,ряд; заглавная — белая) и стрелки по клеткам поля 5x3
TERM_ART = {
    "Вилка": ("k@1,0 q@3,0 N@2,2", "2,2>2,0>1,0 2,2>2,0>3,0"),
    "Связка": ("B@0,2 n@1,1 q@2,0", "0,2>2,0"),
    "Рокировка": ("K@1,2 R@4,2", "1,2>1,1>3,1>3,2 4,2>4,0>2,0>2,2"),
    "Форпост": ("N@2,1 P@1,2 P@3,2", ""),
    "Проходная пешка": ("P@2,2 k@4,1 K@1,2", "2,2>2,0"),
    "Качество": ("R@1,1 n@3,1", ""),
    "Оппозиция": ("k@2,0 K@2,2", ""),
    "Гамбит": ("P@2,2 P@3,2 p@3,1", ""),
    "Пат": ("k@0,0 Q@1,2", ""),
    "Эндшпиль": ("k@1,0 K@2,2 P@3,2", ""),
    "Миттельшпиль": ("q@1,0 n@3,0 B@0,2 N@2,2 R@4,2", ""),
    "Жертва": ("R@1,2 p@1,0 k@2,0", "1,2>1,0"),
    "Зевок": ("Q@1,1 p@2,0", "2,0>1,1"),
    "Цугцванг": ("k@2,0 P@2,1 K@2,2", ""),
}


def _term(meta):
    bg, sq, box, arrow = _var(meta, [(CREAM, YEL, GREEN, HOT), (MINT, "#8cc7a5", GREEN, HOT), (ROSE, PINK, GREEN, GREEN)], 3)
    c, gx, gy = 190, 65, 226
    art, arrows = TERM_ART.get(meta["title"], ("K@1,1 q@3,1", ""))
    art, arrows = meta.get("art", art), meta.get("arrows", arrows)
    svg = "".join(f'<rect x={gx + i * c} y={gy + j * c} width={c} height={c} fill="{sq}"/>' for i in range(5) for j in range(3) if (i + j) % 2)
    pieces = [(p[0], *map(int, p[2:].split(","))) for p in art.split()]
    busy = {(x, y) for _, x, y in pieces}
    for path in arrows.split():
        pts = [tuple(map(int, q.split(","))) for q in path.split(">")]
        xy = [[gx + x * c + c / 2, gy + y * c + c / 2] for x, y in pts]
        (px, py), (ex, ey) = xy[-2], xy[-1]
        d = ((ex - px) ** 2 + (ey - py) ** 2) ** 0.5
        ux, uy = (ex - px) / d, (ey - py) / d
        cut = 104 if pts[-1] in busy else 40
        ex, ey = ex - ux * cut, ey - uy * cut
        bx, by = ex - ux * 34, ey - uy * 34
        line = " ".join(f"{x},{y}" for x, y in xy[:-1] + [[bx, by]])
        svg += (f'<polyline points="{line}" fill=none stroke="{arrow}" stroke-width=20 stroke-linejoin=round />'
                f'<path d="M{ex} {ey}L{bx - uy * 32} {by + ux * 32}L{bx + uy * 32} {by - ux * 32}z" fill="{arrow}"/>')
    return (f"body{{background:{bg}}}",
            f'<div class="a fit" style="left:62px;top:4px;width:960px;height:214px;font:700 150px/1.38 Oswald;color:{GREEN};white-space:nowrap">{esc(meta["title"])}</div>'
            f'<svg class=a style="left:0;top:0" width=1080 height=1080>{svg}</svg>'
            + "".join(_pc(p, gx + x * c, gy + y * c, c) for p, x, y in pieces)
            + f'<div class=a style="left:65px;top:826px;width:950px;height:212px;background:{box}"></div>'
              f'<div class="a fit" style="left:99px;top:846px;width:730px;height:172px;color:#fff;font:700 38px/1.32 Man;display:flex;align-items:center">{esc(meta.get("definition", ""))}</div>'
            + _logo(858, 862, 140, WHITE))


def _chat(meta):
    bg, mine, ink = _var(meta, [("#dcefe1", "#e8347a", GREEN), (ROSE, MID, GREEN), (CREAM, "#e8347a", GREEN)], 3)
    msgs = "".join(
        f'<div style="max-width:78%;width:fit-content;padding:.52em .78em;border-radius:.8em;margin-bottom:.44em;'
        + (f'margin-left:auto;background:{mine};color:#fff;border-bottom-right-radius:.15em' if m.startswith("+") else
           f'background:#fff;color:{ink};border-bottom-left-radius:.15em') + f'">{esc(m.lstrip("+ "))}</div>' for m in _split(meta.get("chat")))
    return (f"body{{background:{bg}}}",
            f'<div class=a style="left:0;top:0;width:1080px;height:122px;background:#fff"></div>'
            f'<div class=pc style="left:46px;top:16px;width:90px;height:90px;border-radius:50%;background:{YEL};color:{GREEN};font-size:64px">♟</div>'
            f'<div class="a fit" style="left:160px;top:0;width:880px;height:122px;font:800 42px/122px Man;color:{GREEN};white-space:nowrap">{esc(meta["title"])}</div>'
            f'<div class="a fit" style="left:60px;top:150px;width:960px;height:742px;font:500 42px/1.25 Man">{msgs}</div>'
            f'<div class=a style="left:0;top:912px;width:1080px;height:168px;background:{GREEN}"></div>'
            f'<div class="a fit" style="left:60px;top:926px;width:790px;height:140px;color:#fff;font:700 40px/1.3 Man;display:flex;align-items:center">{esc(meta.get("note", ""))}</div>'
            + _logo(890, 926, 130, WHITE))


def _fact(meta):
    bg, pic, ink = _var(meta, [(MINT, YEL, DARK), (ROSE, MID, DARK), (CREAM, PINK, DARK)], 3)
    try:
        d = datetime.strptime(meta["when"][:10], "%Y-%m-%d")
        date = f"{d.day} {MONTHS[d.month - 1]} {d.year} года"
    except (KeyError, ValueError):
        date = ""
    note = meta.get("note", "")
    pw = 450 if note else 968
    pc = lambda x, w, ch, col: f'<div class=pc style="left:{x}px;top:0;width:{w}px;height:460px;font-size:400px;color:{col}">{ch}</div>'
    ch = GLYPH.get((meta.get("piece") or "k").lower()[:1], "♚")
    art = pc(0, pw, ch, ink if pic != MID else bg)
    if "компьютер" in meta["title"].lower() and note:
        art = pc(-50, 330, "♚", ink) + (f'<svg class=a style="left:254px;top:80px" width=170 height=320><rect width=170 height=320 fill="{bg}"/>'
              + "".join(f'<rect x=18 y={20 + i * 34} width=134 height=16 fill="{ink}"/>' for i in range(6)) + f'<circle cx=85 cy=270 r=22 fill="{ink}"/></svg>')
    return (f"body{{background:{bg};color:{ink}}}",
            f'<div class=a style="left:56px;top:40px;width:968px;text-align:center;font:700 84px/1 PTS">Шахматный вестник</div>'
            f'<div class=a style="left:56px;top:142px;width:968px;border-top:8px double {ink};border-bottom:3px solid {ink};height:62px;'
            f'font:400 27px/50px PTS;display:flex;justify-content:space-between"><span>Интересный факт</span><span>{date}</span></div>'
            f'<div class="a fit" style="left:56px;top:214px;width:968px;height:270px;font:700 104px/1.13 Oswald;display:flex;align-items:center"><span>{esc(meta["title"])}</span></div>'
            + (f'<div class="a fit" style="left:56px;top:500px;width:476px;height:460px;font:400 46px/1.36 PTS">{esc(note)}</div>' if note else "")
            + f'<div class=a style="right:56px;top:500px;width:{pw}px;height:460px;background:{pic};overflow:hidden">'
              f'<div class=a style="inset:0;background:radial-gradient({ink} 28%,transparent 30%) 0 0/12px 12px;opacity:.2"></div>{art}</div>'
            + _logo(56, 966, 96, ink) + '<div class=a style="left:172px;top:994px;font:400 30px PTS">Рубрика школы «Тимур и его команда»</div>')


# ---------- победа ученика ----------

def _win(meta):
    dark, light, hand = _var(meta, [(GREEN, "#0f4d3a", YEL), (HOT, "#f03a7d", WHITE), (MID, "#1c7656", YEL)])
    photo = meta.get("photo")
    tape = '<div class=a style="left:{}px;top:{}px;width:170px;height:48px;background:#ff8fb5cc;transform:rotate({}deg)"></div>'
    if photo:
        p = (BASE / "posts" / photo).resolve()
        mime = "png" if p.suffix.lower() == ".png" else "jpeg"
        sheet = (f'<div class=a style="left:150px;top:54px;width:780px;height:770px;background:#fff;padding:28px;transform:rotate(-1.6deg);box-shadow:0 24px 50px #021a1288">'
                 f'<img src="data:image/{mime};base64,{_b64(p)}" style="width:724px;height:714px;object-fit:cover;object-position:50% 25%"></div>'
                 + tape.format(90, 60, -38) + tape.format(820, 40, 38))
    else:
        rows = [r.replace("5", "½") for r in _split(meta.get("table"), "/")]
        val = {"1": 1, "½": 0.5}
        n = len(rows)
        me = int(meta.get("place", "1")) - 1
        tr = ""
        for i, r in enumerate(rows):
            t = sum(val.get(ch, 0) for ch in r)
            total = (str(int(t)) if int(t) or t == 0 else "") + ("½" if t % 1 else "")
            bgc = YEL if i == me else WHITE
            name = esc(meta.get("name", "")) if i == me else f'<i style="display:block;height:20px;background:#cfe0d5;width:{[210, 170, 230, 150, 190][i % 5]}px"></i>'
            tr += (f'<tr style="background:{bgc}"><td>{i + 1}<td style="width:300px;text-align:left;padding-left:18px">{name}'
                   + "".join(f'<td style="background:{DARK if ch == "*" else "none"}">{"" if ch == "*" else ch}' for ch in r) + f"<td><b>{total}</b></tr>")
        sheet = (f'<style>td{{border:2px solid {DARK};height:{504 // max(n, 1)}px;text-align:center;font:500 38px Oswald;color:{DARK}}}</style>'
                 f'<div class=a style="left:80px;top:70px;width:920px;height:690px;background:#fff;transform:rotate(1.4deg);box-shadow:0 24px 50px #021a1288;padding:40px">'
                 f'<div style="font:500 40px Oswald;margin-bottom:22px;color:{DARK}">{esc(meta.get("subtitle", "Турнирная таблица"))}</div>'
                 f'<table style="border-collapse:collapse;width:100%">{tr}</table></div>' + tape.format(20, 62, -38) + tape.format(890, 88, 38))
    top = 846 if photo else 806
    return (f"body{{background:conic-gradient({light} 25%,{dark} 0 50%,{light} 0 75%,{dark} 0) 0 0/240px 240px}}", sheet
            + f'<div class="a fit" style="left:64px;top:{top}px;width:810px;height:{1062 - top}px;font:700 108px/.98 Caveat;color:{hand};transform:rotate(-2deg);padding-left:6px">{esc(meta["title"])}</div>'
            + _logo(900, 910, 130, WHITE))


# ---------- объявление о наборе ----------

def _notice(meta):
    wall, seam, tape = _var(meta, [(PINK, "#ff86ae", YEL), (YEL, "#f2bd1f", PINK), (MID, GREEN, PINK)])
    stub = esc(meta.get("stub", "пробное занятие::бесплатно")).replace("::", "<br>")
    torn = {(_week(meta) + 2) % 8, (_week(meta) + 5) % 8}
    tabs = "".join(
        '<div style="flex:1;height:30px;background:#fff;clip-path:polygon(0 0,100% 0,100% 40%,80% 90%,60% 50%,35% 100%,15% 55%,0 80%)"></div>' if i in torn else
        f'<div style="flex:1;height:236px;background:#fff;border-left:{"0" if i == 0 else "3px dashed #999"};display:flex;align-items:center;justify-content:center">'
        f'<span style="writing-mode:vertical-rl;transform:rotate(180deg);font:400 31px/1.1 Neucha;text-align:center;color:{DARK}">{stub}</span></div>' for i in range(8))
    return (f"body{{background:{wall};background-image:linear-gradient({seam} 8px,transparent 0),linear-gradient(90deg,{seam} 8px,transparent 0),linear-gradient(90deg,{seam} 8px,transparent 0);"
            "background-size:100% 90px,240px 180px,240px 180px;background-position:0 0,0 0,120px 90px}",
            f'<div class=a style="left:110px;top:60px;width:860px;transform:rotate(-1.2deg);filter:drop-shadow(0 14px 18px #02140e88)">'
            f'<div style="background:#fff;height:680px;position:relative;color:{DARK};font-family:Neucha">'
            f'<div class="a fit" style="left:54px;top:46px;width:756px;height:296px;font-size:84px;line-height:1.06">{esc(meta["title"])}</div>'
            f'<div class="a fit" style="left:54px;top:362px;width:570px;height:226px;font-size:44px;line-height:1.22">{esc(meta.get("subtitle", ""))}</div>'
            f'<div class="a fit" style="left:54px;top:602px;width:600px;height:50px;font-size:34px;color:{HOT};white-space:nowrap">{esc(meta.get("url", ""))}</div>'
            + _logo(660, 440, 150, DARK) +
            f'</div><div style="display:flex;border-top:3px dashed #999">{tabs}</div></div>'
            f'<div class=a style="left:470px;top:34px;width:150px;height:52px;background:{tape};opacity:.88;transform:rotate(3deg)"></div>')


KINDS = {"puzzle": _puzzle, "answer": _answer, "game": _game, "tips": _tips, "quiz": _quiz, "term": _term,
         "chat": _chat, "fact": _fact, "win": _win, "notice": _notice}


# ---------- снимок страницы ----------

def _chrome():
    for name in (os.getenv("CHROME_BIN"), "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        if name and shutil.which(name):
            return shutil.which(name)
    raise RuntimeError("Chrome не найден")


def page(meta):
    css, body = KINDS[meta["card"].strip().lower()](meta)
    return f"<!DOCTYPE html><html lang=ru><meta charset=utf-8><style>{_base_css()}{css}</style><body>{body}{FIT_JS}</body></html>"


def render(meta, out_path):
    """Рисует карточку и сохраняет PNG 1080x1080."""
    with tempfile.TemporaryDirectory() as tmp:
        src, shot = Path(tmp) / "card.html", Path(tmp) / "card.png"
        src.write_text(page(meta), encoding="utf-8")
        # окно выше карточки: Chrome может отрезать низ, лишнее обрежем сами
        subprocess.run([_chrome(), "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage", "--hide-scrollbars",
                        "--force-device-scale-factor=1", "--window-size=1080,1300", "--virtual-time-budget=4000",
                        f"--user-data-dir={tmp}/profile", f"--screenshot={shot}", src.as_uri()],
                       check=True, timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        im = Image.open(shot).convert("RGB").crop((0, 0, 1080, 1080))
        if im.getcolors(8) is not None:  # почти одноцветная картинка: что-то пошло не так
            raise RuntimeError("Chrome снял пустую страницу")
        im.save(out_path)
    return out_path
