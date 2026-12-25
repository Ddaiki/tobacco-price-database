# ---------------------------------------------------------------------------
# パーサー: 罫線と文字の位置から読む
# ---------------------------------------------------------------------------
# 2026年ごろから、銘柄名の欄が「ラーク」→「・メンソール」→「・1・100ボックス」のように
# 入れ子で分かれた表が増えた。列の数で判定すると読み飛ばすので、見出しの行の縦線で
# 大きな列（区分・名称・製品の区分・製造国・定価…）を決め、名称の中だけ左から順にたどる。

_TOL = 2.0


def _merge_lines(edges: list[tuple]) -> tuple[list, list]:
    """二重に描かれた罫線をまとめる。縦: (x, y0, y1) / 横: (y, x0, x1)"""
    out = {"v": [], "h": []}
    for kind in ("v", "h"):
        segs = []
        for o, x0, top, x1, bottom in edges:
            if o != kind:
                continue
            segs.append((x0, top, bottom) if kind == "v" else (top, x0, x1))
        segs.sort()
        groups: list[list] = []
        for s in segs:
            if groups and s[0] - groups[-1][-1][0] <= _TOL:
                groups[-1].append(s)
            else:
                groups.append([s])
        for g in groups:
            pos = sum(s[0] for s in g) / len(g)
            spans = sorted((s[1], s[2]) for s in g)
            merged = [list(spans[0])]
            for a, b in spans[1:]:
                if a <= merged[-1][1] + _TOL:
                    merged[-1][1] = max(merged[-1][1], b)
                else:
                    merged.append([a, b])
            out[kind].extend((pos, a, b) for a, b in merged if b - a > 4)
    return out["v"], out["h"]


def _join_words(words: list[tuple], line_sep: str = "") -> str:
    """枠の中の文字を、行→左から右の順につなぐ。折り返しの改行は残さない。"""
    lines: list[list] = []
    for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        cy = (w[1] + w[3]) / 2
        if lines and abs(cy - lines[-1][0]) <= 4:
            lines[-1][1].append(w)
        else:
            lines.append([cy, [w]])
    text = ""
    for _, ws in lines:
        ws.sort(key=lambda w: w[0])
        line = ws[0][4]
        for prev, cur in zip(ws, ws[1:]):
            line += (" " if cur[0] - prev[2] > 1.5 else "") + cur[4]
        if text and line_sep:
            text += line_sep
        elif text and line and text[-1].isascii() and text[-1].isalnum() \
                and line[0].isascii() and line[0].isalnum():
            text += " "
        text += line
    return norm(text)


def _join_name(parts: list[str]) -> str:
    name = ""
    for part in parts:
        if part:
            name = combine_brand_variant(name, part) if name else part
    return name


def parse_table_by_position(words: list, edges: list, approval_date: str,
                            carry: dict | None = None) -> tuple[list[dict], list[str], dict]:
    """
    1ページ分を読む。戻り値は (商品, 読めなかった行の説明, 次ページへ引き継ぐ情報)。
    words: (x0, top, x1, bottom, 文字) / edges: ('v'|'h', x0, top, x1, bottom)
    """
    words = [tuple(w[:4]) + (w[4],) for w in words if w[4]]
    vs, hs = _merge_lines(edges)
    carry = dict(carry or {})

    # 見出しの「製品の区分」の高さを通る縦線が、大きな列の境目
    head = next((w for w in words if re.sub(r"\s", "", w[4]) == "製品の区分"), None)
    if head:
        hy = (head[1] + head[3]) / 2
        xs = sorted({round(x) for x, a, b in vs if a - _TOL <= hy <= b + _TOL})
        below = [y for y, a, b in hs if y > hy and a <= head[0] and b >= head[2]]
        if not below or len(xs) not in (6, 8):
            return [], [f"見出しの列数が想定外: {len(xs) - 1}"], carry
        carry.update(xs=xs, category="")
        body_top = min(below)
    elif carry.get("xs"):
        xs = carry["xs"]
        body_top = min(y for y, _, _ in hs) if hs else 0
    else:
        return [], ["見出しが見つからない"], carry

    n = len(xs) - 1
    is_change = n == 7
    cat_c, name_c, type_c, country_c = 0, 1, 2, 3
    price_c = 5 if is_change else 4
    nx0, nx1 = xs[name_c], xs[name_c + 1]

    def bounds(x: float, y: float) -> tuple[float, float]:
        ys = [h for h, a, b in hs if a - _TOL <= x <= b + _TOL]
        up = [h for h in ys if h <= y]
        dn = [h for h in ys if h > y]
        return (max(up) if up else body_top, min(dn) if dn else float("inf"))

    def text_in(x0, x1, y0, y1, line_sep="") -> str:
        return _join_words([w for w in words
                            if x0 - _TOL < (w[0] + w[2]) / 2 < x1 + _TOL
                            and y0 - 1 < (w[1] + w[3]) / 2 < y1 + 1], line_sep)

    def cell(col: int, y: float, line_sep="") -> str:
        cx = (xs[col] + xs[col + 1]) / 2
        y0, y1 = bounds(cx, y)
        return text_in(xs[col], xs[col + 1], max(y0, body_top), y1, line_sep)

    def name_parts(x: float, y: float) -> list[str]:
        y0, y1 = bounds(x + 4, y)
        y0 = max(y0, body_top)
        inner = [(vx, a, b) for vx, a, b in vs
                 if x + 5 < vx < nx1 - 5 and min(b, y1) - max(a, y0) > 4]
        if not inner:
            return [text_in(x, nx1, y0, y1)]
        child_x = min(vx for vx, _, _ in inner)
        parts = [text_in(x, child_x, y0, y1)]
        if any(abs(vx - child_x) <= _TOL and a - _TOL <= y <= b + _TOL for vx, a, b in inner):
            return parts + name_parts(child_x, y)
        # この行だけ縦線が無い（「マールボロ」そのものの行など）: 右側に文字があれば足す
        ry0, ry1 = bounds((child_x + nx1) / 2, y)
        return parts + [text_in(child_x, nx1, max(ry0, body_top), ry1)]

    # 商品1つ＝1行。名称の右端・製品の区分・製造国・定価のどれかに届く横線で区切る
    probes = [nx1 - 4] + [(xs[c] + xs[c + 1]) / 2 for c in range(type_c, n)]
    ys = sorted({round(h, 1) for h, a, b in hs if h >= body_top - _TOL
                 and any(a - _TOL <= p <= b + _TOL for p in probes)})
    products, problems = [], []
    for y0, y1 in zip(ys, ys[1:]):
        if y1 - y0 < 5:
            continue
        y = (y0 + y1) / 2
        raw_price = cell(price_c, y)
        name = _join_name(name_parts(nx0, y))
        category = normalize_category(re.sub(r"\s", "", cell(cat_c, y))) or carry.get("category", "")
        if category in CATEGORY_KEYWORDS:
            carry["category"] = category
        if not name and not raw_price:
            continue
        price = normalize_price(raw_price)
        if category not in CATEGORY_KEYWORDS or not name or price is None:
            problems.append(f"区分={category!r} 名称={name!r} 定価={raw_price!r}")
            continue
        products.append({
            "category": category,
            "name": name,
            "product_type": cell(type_c, y, " "),
            "country": cell(country_c, y, "\n"),
            "price": price,
            "date": parse_reiwa_date(cell(6, y), approval_date) if is_change else approval_date,
        })
    return products, problems, carry
