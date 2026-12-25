#!/usr/bin/env python3
"""
財務省「製造たばこの小売定価の認可」PDFを取得・解析して prices.json を更新するスクリプト。
GitHub Actions から平日の毎朝に実行される。

読めない所がある発表や、現行定価がデータと合わない発表は、まるごと載せずに「保留」にし、
実行を失敗扱いにする（黙って抜け落ちるのを防ぐ）。保留の発表は次の回にまた読む。

通常PDF: 区分・名称・製品の区分・製造国・定価 → 価格を新規登録/更新
変更PDF: 上に加えて 現行定価・変更定価・変更実施年月日 → 変更価格で更新（実施日から有効）

フォント対応:
- MS-Mincho (Identity-H): fitz が正常デコード
- MS-Mincho-90ms-RKSJ-H (Identity-H): pdfminer が (cid:XXXX) 出力 → ms_mincho_gid.json で変換
"""
import copy
import json
import os
import re
import io
import sys
import time
import logging
import unicodedata
from datetime import date, datetime
from urllib.parse import urljoin
from pathlib import Path

import requests
from bs4 import BeautifulSoup
import pdfplumber
import fitz  # PyMuPDF

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

BASE_URL = "https://www.mof.go.jp"
INDEX_URL = f"{BASE_URL}/policy/tab_salt/topics/kouriteika.html"
DATA_FILE = Path(__file__).parent.parent / "data" / "prices.json"
GID_MAP_FILE = Path(__file__).parent / "ms_mincho_gid.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ja,en-US;q=0.7,en;q=0.3",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

CATEGORY_KEYWORDS = [
    "加熱式たばこ", "葉巻たばこ", "紙巻たばこ",
    "パイプたばこ", "かぎたばこ", "刻みたばこ", "かみたばこ",
]

BRAND_OVERRIDES_FILE = Path(__file__).parent / "brand_overrides.json"
KNOWN_BRANDS_FILE    = Path(__file__).parent / "known_brands.json"

# ---------------------------------------------------------------------------
# サブカテゴリ判定定数（パイプたばこ → シーシャ / 西洋パイプ）
# ---------------------------------------------------------------------------

_SHISHA_COUNTRIES  = ["アラブ首長国連邦", "ヨルダン", "トルコ", "エジプト", "ロシア", "インド", "レバノン", "サウジ"]
_WESTERN_COUNTRIES = ["デンマーク", "イギリス", "英国", "アイルランド", "ベルギー", "オランダ", "スイス", "スウェーデン", "ドイツ"]
_SHISHA_BRANDS = [
    "AL FAKHER","ALFAKHER","DOZAJ","DARKSIDE","DARK SIDE","AFZAL",
    "FUMARI","AZURE","TRIFECTA","SOCIAL SMOKE","STARBUZZ","STAR BUZZ",
    "SERBETLI","DEBAJ","NAKHLA","AL WAHA","BUTA","MALAKI","LIRRA",
    "TANGIERS","HAZE","ODUMAN","REVOSHI","SEBERO","ELEMENT","MUSTHAVE",
    "ZODIAC","JIBAR","JIBIAR","LAVOO","CHAOS","DUFT","ARGELINI",
    "SHISHA KARTEL","ADALYA","MUST HAVE","CONSUME","BLUE MIST",
    "TWO APPLE","WHITE FOX","CHABACCO","PARADISE","KRAKEN",
    "MAZAYA","HOOKAFINA","TOKYO SHISHA","JBR","ROYAL SMOKIN",
    "アルファーヘル","ドザジ","ダークサイド","アフザル","フマリ",
    "スターバズ","セルベトリ","デバジ","ナハラ","アルワハ","マラキ","リラ",
    "ロイヤルスモーキン","BANG BANG","BONCHE","SAMURAI BLOND","BLTC",
    "NASH","MEZZA","DEUS",
]
_PIPE_KW  = ["MIXTURE","BLEND","FLAKE","CUT","CAVENDISH","LATAKIA","NAVY",
             "VIRGINIA","BURLEY","ORIENTAL","ENGLISH","SCOTTISH","AROMATIC",
             "シャグ","フレイク","ミクスチャー","ブレンド","オリエント","バージニア"]
_SHISHA_KW = ["HOOKAH","MOLASSES","FLAVORED","ICE","MOJITO","FIZZ"]


def _get_pipe_subcat(p: dict) -> str:
    country  = p.get("country", "")
    name_up  = (p.get("name", "") + " " + p.get("product_type", "")).upper()
    if any(b in name_up for b in (b.upper() for b in _SHISHA_BRANDS)):
        return "シーシャ"
    if any(c in country for c in _SHISHA_COUNTRIES):
        return "シーシャ"
    if any(c in country for c in _WESTERN_COUNTRIES):
        return "西洋パイプ"
    if any(k in name_up for k in _PIPE_KW):
        return "西洋パイプ"
    if any(k in name_up for k in _SHISHA_KW):
        return "シーシャ"
    return "西洋パイプ"


# ---------------------------------------------------------------------------
# ブランド抽出
# ---------------------------------------------------------------------------

def _load_brand_overrides() -> dict[str, str]:
    overrides: dict[str, str] = {}
    # brand_overrides.json（手動補正）
    if BRAND_OVERRIDES_FILE.exists():
        with open(BRAND_OVERRIDES_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        overrides.update({k: v for k, v in raw.items() if not k.startswith("_")})
    # known_brands.json の brand_normalization（自動生成）で追加補正
    if KNOWN_BRANDS_FILE.exists():
        with open(KNOWN_BRANDS_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        norm = raw.get("brand_normalization", {})
        overrides.update({k: v for k, v in norm.items() if not k.startswith("_")})
    return overrides


def _load_all_brand_names() -> list[tuple[str, str]]:
    """known_brands.json から全ブランド名を収集して (大文字キー, 正規名) タプルを長い順に返す。
    ja を正規名として優先し、en はキー追加のみに使用する（英語名商品のマッチング用）。"""
    if not KNOWN_BRANDS_FILE.exists():
        return []
    with open(KNOWN_BRANDS_FILE, encoding="utf-8") as f:
        raw = json.load(f)

    lookup: dict[str, str] = {}  # upper_key → canonical

    # brands[].ja を正規名として登録、brands[].en を英語キーとして追加
    for entry in raw.get("brands", []):
        if not isinstance(entry, dict):
            continue
        ja = entry.get("ja", "").strip()
        en = re.sub(r"\s*\(.*?\)", "", entry.get("en", "")).strip()
        if ja and not ja.startswith("_"):
            lookup[ja.upper()] = ja          # ja が正規名（優先）
        if en and len(en) >= 3 and not en.startswith("_"):
            en_key = en.upper()
            if en_key not in lookup:         # ja と被らない英語キーのみ追加
                lookup[en_key] = en

    # multi_segment_brand_names のキーも登録（上書き優先で正確な表記を保持）
    for key in raw.get("multi_segment_brand_names", {}):
        if not key.startswith("_"):
            lookup[key.upper()] = key

    # 長い順にソート（長いブランド名を優先してマッチ）
    return sorted(lookup.items(), key=lambda x: len(x[0]), reverse=True)


def _is_brand_boundary(rest: str, known_is_ascii: bool) -> bool:
    """ブランド名の後が単語境界かどうかを判定する"""
    if not rest:
        return True
    c = rest[0]
    if c in (" ", "・", "\u30fb", "\t", "(", "（", "【", "「"):
        return True
    # ASCII文字のブランドの後に全角文字（日本語等）が続く場合も境界とみなす
    # 例: "RAWクラシックシャグ" → "RAW" がブランド
    if known_is_ascii and ord(c) > 127:
        return True
    # 全角文字のブランドの後にASCII英数字が続く場合も境界とみなす
    # 例: "プレミアムNo.6" → "プレミアム" がブランド
    if not known_is_ascii and c.isascii() and (c.isalpha() or c.isdigit()):
        return True
    return False


_BRAND_OVERRIDES: dict[str, str] = _load_brand_overrides()
_ALL_BRAND_NAMES: list[tuple[str, str]] = _load_all_brand_names()
_BRAND_SKIP_WORDS = {"hookah", "tobacco", "cigars", "cigar", "pipe", "shisha",
                     "premium", "classic", "original", "special",
                     # 日本語カタカナ一般名詞
                     "パイプ", "パイプたばこ", "パイプタバコ", "シャグ", "シーシャ",
                     "フレイク", "タバコ", "たばこ"}


def extract_brand(name: str) -> str:
    """商品名からブランド名を抽出する"""
    name = name.replace("\n", " ").strip()

    # カンマ前がブランド+製品（例: "Azure hookah tobacco, Black Line..."）
    if "," in name:
        name = name.split(",")[0].strip()

    # ─── Step 1: known_brands との前方一致（全商品名に適用） ───────────────
    # ・区切り・スペース区切り・直接連結（RAW+カタカナ等）すべてに対応
    name_upper = name.upper()
    for upper_key, canonical in _ALL_BRAND_NAMES:
        if name_upper.startswith(upper_key):
            rest = name[len(upper_key):]
            known_is_ascii = upper_key.isascii()
            if _is_brand_boundary(rest, known_is_ascii):
                return _BRAND_OVERRIDES.get(canonical, canonical)

    # ─── Step 2: フォールバック ヒューリスティック ─────────────────────────
    # ・区切り: 先頭セグメントをブランドとする
    if "・" in name:
        candidate = name.split("・")[0].strip()
        return _BRAND_OVERRIDES.get(candidate, candidate)

    parts = name.split()
    if not parts:
        return name
    if len(parts) == 1:
        return _BRAND_OVERRIDES.get(parts[0], parts[0])

    # 先頭の全大文字単語の連続を抽出（AL FAKHER, EP CARRILLO 等）
    caps_prefix = []
    for p in parts:
        if p.isupper() and len(p) >= 2:
            caps_prefix.append(p)
        else:
            break

    if len(caps_prefix) >= 2:
        candidate = " ".join(caps_prefix[:2])
    elif len(caps_prefix) == 1 and len(caps_prefix[0]) >= 3:
        candidate = caps_prefix[0]
    else:
        second = parts[1]
        if re.match(r"^[\d\(（【]", second) or second.lower() in _BRAND_SKIP_WORDS:
            candidate = parts[0]
        else:
            candidate = f"{parts[0]} {parts[1]}"

    return _BRAND_OVERRIDES.get(candidate, candidate)


# ---------------------------------------------------------------------------
# 商品データ付加情報の計算
# ---------------------------------------------------------------------------

def enrich_products(products: list[dict]) -> None:
    """全商品に subcategory・brand フィールドを付加（in-place）"""
    for p in products:
        # subcategory: パイプたばこのみ設定、他はNone
        if p.get("category") == "パイプたばこ":
            p["subcategory"] = _get_pipe_subcat(p)
        else:
            p["subcategory"] = None
        # brand
        p["brand"] = extract_brand(p.get("name", ""))


# ---------------------------------------------------------------------------
# GlyphID → Unicode マップ (MS-Mincho-90ms-RKSJ-H 用)
# ---------------------------------------------------------------------------

def load_gid_map() -> dict[int, int]:
    if GID_MAP_FILE.exists():
        with open(GID_MAP_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        return {int(k): v for k, v in raw.items()}
    return {}

GID2UNICODE: dict[int, int] = load_gid_map()


def decode_cids(text: str | None) -> str:
    """
    pdfminer が出力する (cid:XX) を Unicode に変換。
    - CID < 200: CID + 29 = ASCII
    - CID >= 200: ms_mincho_gid.json の GlyphID→Unicode で変換
    """
    if not text:
        return ""

    def _replace(m: re.Match) -> str:
        cid = int(m.group(1))
        if cid < 200:
            ch = chr(cid + 29)
            return ch if 0x20 <= ord(ch) <= 0x7E else ""
        if cid in GID2UNICODE:
            return chr(GID2UNICODE[cid])
        return ""

    result = re.sub(r"\(cid:(\d+)\)", _replace, text)
    return unicodedata.normalize("NFKC", result).strip()


# ---------------------------------------------------------------------------
# データIO
# ---------------------------------------------------------------------------

def load_data() -> dict:
    if DATA_FILE.exists():
        with open(DATA_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"updated_at": "", "products": []}


def save_data(data: dict):
    data["updated_at"] = date.today().isoformat()
    enrich_products(data["products"])  # subcategory・brand を全商品に付加
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    log.info("Saved %d products to %s", len(data["products"]), DATA_FILE)


def fetch_with_retry(url: str, **kwargs) -> requests.Response:
    delays = [2, 4, 8, 16]
    for i, delay in enumerate(delays):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=30, **kwargs)
            if resp.status_code == 200:
                return resp
            log.warning("HTTP %d for %s", resp.status_code, url)
        except requests.RequestException as e:
            log.warning("Request error: %s", e)
        if i < len(delays) - 1:
            log.info("Retry in %ds...", delay)
            time.sleep(delay)
    raise RuntimeError(f"Failed to fetch: {url}")


def fetch_pdf_links() -> tuple[list[dict], list[str]]:
    """(発表の一覧, 日付が分からず扱えないファイル名) を返す"""
    log.info("Fetching index page: %s", INDEX_URL)
    resp = fetch_with_retry(INDEX_URL)
    soup = BeautifulSoup(resp.content, "html.parser")  # 文字コードはHTMLの指定に従う

    links, unknown = [], []
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "kouriteika" not in href or not href.endswith(".pdf"):
            continue
        if not href.startswith("http"):
            href = urljoin(INDEX_URL, href)
        filename = href.split("/")[-1]
        if filename in seen:
            continue
        seen.add(filename)
        # 日付はリンクの文字（令和8年6月11日変更認可）から取る。ファイル名は桁の誤りがある
        approval_date = parse_reiwa_date("".join(re.findall(r"令和(.+?日)", norm(a.get_text()))[:1]), "")
        if not approval_date:
            m = re.search(r"(?<!\d)(\d{8})_kouriteika", filename)
            try:
                approval_date = datetime.strptime(m.group(1), "%Y%m%d").strftime("%Y-%m-%d")
            except (AttributeError, ValueError):
                unknown.append(filename)
                continue
        links.append({
            "url": href,
            "filename": filename,
            "date": approval_date,
        })

    links.sort(key=lambda x: x["date"])
    log.info("Found %d PDF links", len(links))
    return links, unknown


# ---------------------------------------------------------------------------
# テキスト正規化
# ---------------------------------------------------------------------------

def norm(s: str | None) -> str:
    return unicodedata.normalize("NFKC", (s or "").strip())


def normalize_price(s: str) -> int | None:
    if not s:
        return None
    m = re.search(r"[\d,]{2,}", s)
    if not m:
        return None
    try:
        v = int(m.group().replace(",", ""))
        return v if 10 <= v <= 99_999_999 else None
    except ValueError:
        return None


def combine_brand_variant(brand: str, variant: str) -> str:
    """
    銘柄名と品名（バリアント）を結合。
    variant が '・' で始まる場合は直接結合 ('ブランド・バリアント')、
    そうでなければスペース結合 ('Brand Flavor')。
    """
    brand = norm(brand)
    variant = norm(variant)
    if not variant:
        return brand
    if variant.startswith("・"):
        return brand + variant
    return (brand + " " + variant).strip()


def normalize_category(s: str) -> str:
    s = norm(s)
    for kw in CATEGORY_KEYWORDS:
        if kw in s:
            return kw
    return s


def parse_reiwa_date(s: str, fallback: str) -> str:
    """
    令和年月日 '7.5.1' / '7年5月1日' → '2025-05-01'
    令和N年 = 2018 + N
    """
    s = norm(s)
    m = re.match(r"(\d+)\s*[.年]\s*(\d+)\s*[.月]\s*(\d+)", s)
    if not m:
        return fallback
    era_year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    year = 2018 + era_year
    return f"{year:04d}-{month:02d}-{day:02d}"


def has_garbled_font(pdf_bytes: bytes) -> bool:
    """PDFが MS-Mincho-90ms-RKSJ-H フォントを使用しているか確認。"""
    try:
        pdf = fitz.open(stream=pdf_bytes, filetype="pdf")
        for page in pdf:
            for font in page.get_fonts():
                if "90ms-RKSJ-H" in (font[3] or ""):
                    pdf.close()
                    return True
        pdf.close()
    except Exception:
        pass
    return False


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
            "old_price": normalize_price(cell(4, y)) if is_change else None,
            "date": parse_reiwa_date(cell(6, y), approval_date) if is_change else approval_date,
        })
    return products, problems, carry


def parse_pdf_table(pdf_bytes: bytes, approval_date: str) -> tuple[list[dict], list[str]]:
    """PDF全ページを読み、(商品, 読めなかった行の説明) を返す。定価の変更かどうかは見出しで決まる。"""
    products, problems = [], []
    carry = None
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            words = [(w["x0"], w["top"], w["x1"], w["bottom"], decode_cids(w["text"]))
                     for w in page.extract_words()]
            edges = [(e["orientation"], e["x0"], e["top"], e["x1"], e["bottom"]) for e in page.edges]
            found, bad, carry = parse_table_by_position(words, edges, approval_date, carry)
            products += found
            problems += bad
    return products, problems


# ---------------------------------------------------------------------------
# DB マージ
# ---------------------------------------------------------------------------

def make_product_key(p: dict) -> tuple[str, str, str]:
    """空白・改行・「・」と「50g／50.0g」の違いを無視した照合キー（年によって表記が揺れるため）"""
    def squeeze(t: str) -> str:
        return re.sub(r"[\s・]|(?<=\d)\.0(?=\D|$)", "", norm(t)).upper()
    return (p.get("category", ""), squeeze(p.get("name", "")), squeeze(p.get("product_type", "")))


def refresh_current_price(p: dict, today: str) -> bool:
    """今日の時点で有効な価格を current_price にする。先の日付の改定は履歴にだけ置く。"""
    history = p.get("price_history") or []
    if not history:
        return False
    history.sort(key=lambda h: h["date"], reverse=True)
    now = next((h for h in history if h["date"] <= today), history[-1])
    changed = (p.get("current_price"), p.get("last_changed")) != (now["price"], now["date"])
    p["current_price"], p["last_changed"] = now["price"], now["date"]
    return changed


def price_before(p: dict, day: str) -> int | None:
    """day の直前まで有効だった価格（履歴が無ければ None）"""
    past = [h for h in p.get("price_history", []) if h["date"] < day]
    return max(past, key=lambda h: h["date"])["price"] if past else None


def merge_into_db(data: dict, new_products: list[dict], pdf_filename: str,
                  conflicts: list[str] | None = None) -> int:
    """conflicts を渡すと、発表の「現行定価」がデータの価格と合わない商品をそこに書き出す"""
    existing = {make_product_key(p): p for p in data["products"]}
    # 製品の区分の書き方だけが変わった場合のための、名称での索引（このPDFより前の商品だけ）
    by_name: dict[tuple, list[tuple]] = {}
    for key in existing:
        by_name.setdefault(key[:2], []).append(key)

    today = date.today().isoformat()
    changed = 0
    for np in new_products:
        key = make_product_key(np)
        ep = existing.get(key)
        if ep is None:
            near = [k for k in by_name.get(key[:2], [])
                    if k[2].startswith(key[2]) or key[2].startswith(k[2])]
            if not near and np.get("old_price"):
                # 長さの書き方が変わった場合など（96.5mm→97mm）: 現行定価が一致する同名の商品
                near = [k for k in by_name.get(key[:2], [])
                        if k in existing and existing[k]["price_history"][0]["price"] == np["old_price"]]
            if len(near) == 1 and near[0] in existing:
                ep = existing[key] = existing.pop(near[0])
                ep["product_type"] = np["product_type"] or ep["product_type"]
        entry = {"price": np["price"], "date": np["date"], "pdf": pdf_filename}
        if ep is not None and np.get("old_price") and conflicts is not None:
            known = price_before(ep, np["date"])
            if known is not None and known != np["old_price"]:
                conflicts.append(f"{np['name']}（{np['product_type']}）: "
                                 f"発表の現行定価 {np['old_price']}円、データは {known}円")
        if ep is None:
            ep = existing[key] = {
                "category": np["category"],
                "name": np["name"],
                "product_type": np["product_type"],
                "country": np["country"],
                "current_price": np["price"],
                "last_changed": np["date"],
                "discontinued": False,
                "price_history": [entry],
            }
            if np.get("old_price"):
                # 変更の発表で初めて出た商品: 変更前の定価も残す（いつからかは不明）
                ep["price_history"].append({"price": np["old_price"], "date": "", "pdf": pdf_filename})
        elif any(h["date"] == np["date"] and h["price"] == np["price"] for h in ep["price_history"]):
            continue
        else:
            ep["price_history"].append(entry)
        refresh_current_price(ep, today)
        changed += 1

    data["products"] = list(existing.values())
    return changed


def get_processed_pdfs(data: dict) -> set[str]:
    processed = set()
    for p in data["products"]:
        for h in p.get("price_history", []):
            if h.get("pdf"):
                processed.add(h["pdf"])
    return processed


# ---------------------------------------------------------------------------
# 発表ごとの確認
# ---------------------------------------------------------------------------

def apply_pdf(data: dict, products: list[dict], problems: list[str],
              filename: str) -> tuple[dict, int, list[str]]:
    """
    1つの発表を取り込む。戻り値は (データ, 変更件数, 保留の理由)。
    理由が1つでもあれば、その発表は1件も載せず、元のデータをそのまま返す。
    """
    reasons = [f"読めない行: {p}" for p in problems]
    if not products:
        reasons.append("1件も読めない")
    if reasons:
        return data, 0, reasons
    trial = copy.deepcopy(data)
    conflicts: list[str] = []
    changed = merge_into_db(trial, products, filename, conflicts)
    if conflicts:
        return data, 0, [f"現行定価が合わない: {c}" for c in conflicts]
    if len(trial["products"]) < len(data["products"]):
        return data, 0, ["取り込むと商品の数が減る"]
    return trial, changed, []


def report_held(held: dict[str, list[str]]) -> None:
    """保留を GitHub Actions の画面と、後の手順（実行を失敗にする）へ伝える"""
    lines = ["## 載せなかった発表"]
    for filename, reasons in held.items():
        print(f"::error::{filename}: {reasons[0]}" + (f" ほか{len(reasons) - 1}件" if len(reasons) > 1 else ""))
        lines += [f"### {filename}"] + [f"- {r}" for r in reasons[:30]]
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"held={len(held)}\n")


# ---------------------------------------------------------------------------
# エントリポイント
# ---------------------------------------------------------------------------

# 発表は週に何度も出る。これだけ新しい発表が無ければ、ページの引っ越しなどを疑う
STALE_DAYS = 45


def main():
    log.info("=== たばこ小売定価 更新スクリプト開始 ===")
    # --replay: 公開データを使わず、全部の発表を最初から読み直して確認する（保存しない）
    replay = "--replay" in sys.argv
    data = {"updated_at": "", "products": []} if replay else load_data()
    processed = get_processed_pdfs(data)
    log.info("既処理PDF件数: %d", len(processed))

    try:
        pdf_links, unknown = fetch_pdf_links()
    except RuntimeError as e:
        log.error("インデックスページ取得失敗: %s", e)
        sys.exit(1)

    held: dict[str, list[str]] = {name: ["発表の日付が分からない"] for name in unknown}
    today = date.today()
    if not pdf_links:
        held["財務省のページ"] = ["発表が1つも見つからない"]
    elif (today - date.fromisoformat(pdf_links[-1]["date"])).days > STALE_DAYS:
        held["財務省のページ"] = [f"最後の発表が {pdf_links[-1]['date']} で止まっている"]

    new_pdfs = [lnk for lnk in pdf_links if lnk["filename"] not in processed]
    log.info("未処理PDF件数: %d", len(new_pdfs))

    total_changed = 0
    for link in new_pdfs:
        log.info("処理中: %s (%s)", link["filename"], link["date"])
        try:
            resp = fetch_with_retry(link["url"])
            products, problems = parse_pdf_table(resp.content, link["date"])
            log.info("  抽出件数: %d", len(products))
            data, changed, reasons = apply_pdf(data, products, problems, link["filename"])
        except Exception as e:
            changed, reasons = 0, [f"エラー: {e}"]
        if reasons:
            held[link["filename"]] = reasons
        total_changed += changed
        log.info("  DB更新件数: %d", changed)

    # 実施日が来た改定を、現在の価格に反映する
    took_effect = sum(refresh_current_price(p, today.isoformat()) for p in data["products"])

    if (total_changed > 0 or took_effect) and not replay:
        save_data(data)
    log.info("完了: 商品=%d件, 追加・変更=%d件, 実施日が来た改定=%d件, 保留=%d個",
             len(data["products"]), total_changed, took_effect, len(held))
    if held:
        report_held(held)


if __name__ == "__main__":
    main()
