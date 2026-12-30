# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from __future__ import unicode_literals
from datetime import date
import io
import json
import math
import os
from urllib.parse import unquote
import frappe
from frappe.model.document import Document
import pdfplumber
from frappe.utils import get_site_path
import re
from fuzzywuzzy import fuzz
import pandas as pd
from itertools import combinations


class SaleStockDetail(Document):
    pass


class SSRSetupError(Exception):
    """Server setup ka masla (e.g. xlrd install nahi). Ye error chup nahi kiya jata,
    seedha user ko dikhaya jata hai."""


# ---------------------------------------------------------------------------
# PDF opener. Kuch PDFs (e.g. Oracle Reports) ka metadata (/Info dictionary) kharab hota
# hai (jaise "/CreatorDate (" bina band bracket ke) aur pdfplumber.open() hi fail ho jata
# hai. Aise mein file memory mein kholne ki ye koshishen hoti hain (asli file kabhi
# change nahi hoti, har tabdeeli same-length hoti hai taake xref offsets na hilen):
#   1) normal open
#   2) trailer se /Info ko chhupa kar (kharab metadata ignore)
#   3) purani /CreatorDate fix + /Info chhupa kar
#   4) pikepdf (agar install ho) se file dobara likh kar
# ---------------------------------------------------------------------------
def _repair_pdf_bytes(data):
    return re.sub(
        rb"/CreatorDate\s*\((?=\s*\r?\n\s*/)",
        lambda m: b"/CreatorDat" + b" " * (len(m.group(0)) - 13) + b"()",
        data,
    )


def _hide_pdf_info(data):
    return re.sub(rb"/Info(?=\s+\d+\s+\d+\s+R)", b"/Inf_", data)


def _try_open(source):
    pdf = pdfplumber.open(source)
    try:
        pdf.pages
    except Exception:
        try:
            pdf.close()
        except Exception:
            pass
        raise
    return pdf


def _open_pdf(path):
    last = None
    try:
        return _try_open(path)
    except Exception as e:
        last = e
    with open(path, "rb") as f:
        data = f.read()
    for variant in (_hide_pdf_info(data), _hide_pdf_info(_repair_pdf_bytes(data))):
        try:
            return _try_open(io.BytesIO(variant))
        except Exception as e:
            last = e
    try:
        import pikepdf

        buf = io.BytesIO()
        with pikepdf.open(io.BytesIO(data)) as pk:
            pk.save(buf)
        return _try_open(io.BytesIO(buf.getvalue()))
    except Exception as e:
        last = last or e
    raise last


# ---------------------------------------------------------------------------
# File URL -> disk path. Purana code sirf "/private/files/x.pdf" (4 hisse) chalata tha;
# "/files/x.pdf" (public file) ya poora URL aane par IndexError aata tha.
# Ye in sab ko sambhalta hai:
#   /private/files/x.pdf   /files/x.pdf   /public/files/x.pdf
#   https://site/private/files/x.pdf?fid=..   (spaces %20 hon to bhi)
# ---------------------------------------------------------------------------
def _resolve_pdf_path(pdf_file):
    raw = str(pdf_file or "").strip()
    if not raw:
        frappe.throw("PDF file select nahi hui")
    raw = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^/]+", "", raw)  # http://host hata do
    raw = raw.split("?")[0].split("#")[0]
    tried = []
    for variant in (raw, unquote(raw)):
        parts = [x for x in variant.split("/") if x]
        if not parts:
            continue
        if parts[0] == "private":
            cand = frappe.get_site_path(*parts)
        elif parts[0] == "public":
            cand = frappe.get_site_path(*parts)
        elif parts[0] == "files":
            cand = frappe.get_site_path("public", *parts)
        elif len(parts) >= 3 and parts[1] == "files":  # e.g. assets prefix
            cand = frappe.get_site_path(*parts)
        else:
            cand = frappe.get_site_path("private", "files", parts[-1])
        tried.append(cand)
        if os.path.exists(cand):
            return cand
    # file disk par nahi mili: private/public dono mein file ke naam se dhoondo
    name = unquote(raw.split("/")[-1])
    for folder in ("private", "public"):
        cand = frappe.get_site_path(folder, "files", name)
        if os.path.exists(cand):
            return cand
    frappe.throw(
        "PDF file server par nahi mili: %s (dhoondi gayi jagahen: %s)"
        % (pdf_file, ", ".join(tried) or "-")
    )


NET_SALE_LEGACY_CITIES = {"Timergara"}

# ---------------------------------------------------------------------------
# Item code / name normaliser
# Adds ONLY 'code' and 'item_name' to each parsed row. Prices, quantities and
# the original 'item' text are not touched.
# ---------------------------------------------------------------------------
_FORM_MAP = {
    "inj": "injection",
    "inject": "injection",
    "injection": "injection",
    "amp": "injection",
    "cap": "capsule",
    "caps": "capsule",
    "capsule": "capsule",
    "capsules": "capsule",
    "tab": "tablet",
    "tabs": "tablet",
    "tablet": "tablet",
    "tablets": "tablet",
    "syp": "syrup",
    "syr": "syrup",
    "syrup": "syrup",
    "susp": "suspension",
    "sus": "suspension",
    "suspension": "suspension",
    "drop": "drops",
    "drops": "drops",
}
_STRENGTH_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(mg|ml|gm|g|mcg|iu)\b", re.I)


_NUMERIC_TOKEN_RE = re.compile(r"^-?[\d,]*\.?\d+$|^-$")


def _trailing_numeric_count(tokens):
    n = 0
    for t in reversed(tokens):
        if _NUMERIC_TOKEN_RE.match(t):
            n += 1
        else:
            break
    return n


def _clean_pdf_name(name):
    """Remove leading product number ('191 ...') and pack size ("5'S", "6;S")."""
    s = str(name or "").strip()
    s = re.sub(r"^\d+\s+", "", s)
    s = re.sub(r"\b\d+\s*['\u2019;]\s*S\b", " ", s, flags=re.I)
    return s


def _parse_item_name(name):
    """Split a product name into (brand_squashed, dosage_form, strengths)."""
    text = str(name or "").lower()
    strengths = set(m.group(1) + m.group(2) for m in _STRENGTH_RE.finditer(text))
    text = _STRENGTH_RE.sub(" ", text)
    tokens = re.sub(r"[^a-z0-9]+", " ", text).split()

    form = None
    brand_tokens = []
    for t in tokens:
        if t in _FORM_MAP:
            form = _FORM_MAP[t]
        else:
            brand_tokens.append(t)
    # squash so "JETE PAR" == "JETEPAR"
    return "".join(brand_tokens), form, strengths


def _best_item_match(pdf_name, candidates, threshold):
    brand, form, strengths = _parse_item_name(pdf_name)
    if not brand:
        return None

    best, best_score = None, 0
    for cand in candidates:
        score = fuzz.ratio(brand, cand["brand"])

        # dosage form must agree when both sides have one (Capsule != Injection)
        if form and cand["form"] and form != cand["form"]:
            score -= 40
        # strength must agree when both sides have one (10ml != 2ml)
        if strengths and cand["strengths"]:
            if strengths != cand["strengths"]:
                score -= 40
        elif cand["strengths"] and not strengths:
            score -= 10  # PDF gave no strength but item has one -> less certain

        if score > best_score:
            best, best_score = cand, score

    if best and best_score >= threshold:
        return best
    return None


def get_item_code_by_rules(name):
    """
    Explicit if/elif rules: PDF product text -> Item code.

    Returns
      "008999" etc. -> matched, use this Item code
      ""            -> brand recognised but form/strength unclear (left empty on purpose)
      None          -> brand not covered by the rules (falls back to fuzzy matching)
    """
    u = str(name or "").upper()
    t = re.sub(r"[^A-Z0-9]", "", u)  # JETEPAR10MLINJ
    s = set(
        a + b for a, b in re.findall(r"(\d+(?:\.\d+)?)\s*(MCG|MG|ML|GM|G|CC)", u)
    )  # {"10ML"}
    # unit na likha ho ("ISRIP 4", "MINGAIR 10", "JETEPAR 10"): pehla akela number strength hai
    bare = re.findall(r"(?<![A-Z0-9.])(\d+(?:\.\d+)?)(?![A-Z0-9.])", u) if not s else []
    bare_first = bare[0] if bare else None

    def has(v, unit="MG"):
        # GM ko MG ke barabar maanein (e.g. "250GM SUSPEN")
        return (
            (v + unit) in s
            or (unit == "MG" and (v + "GM") in s)
            or (not s and bare_first == v)
        )

    def n(v):
        # number bina unit ke bhi (e.g. "125SUSPEN", "250CAP")
        return bool(re.search(r"(?<![0-9.])%s(?![0-9])" % v, u))

    inj = "INJ" in t or "AMP" in t
    cap = "CAP" in t
    tab = "TAB" in t
    syp = "SYP" in t or "SYR" in t
    susp = "SUS" in t
    drops = "DROP" in t
    ds = bool(re.search(r"\bDS\b", u)) or "CEFDS" in t or "PLUSDS" in t

    if "JETEPAR" in t or "JETEFAR" in t:  # JETEFAR = PDF ki ghalat spelling
        if (inj or not (cap or syp)) and has("10", "ML") or "10CC" in s:
            return "008999"  # Jetepar Injection 10ml (form na likhi ho to bhi 10ML = injection)
        elif (inj or not (cap or syp)) and (has("2", "ML") or "2CC" in s):
            return "004348"  # Jetepar Injection 2ml / 2CC
        elif cap:
            return "002392"  # Jetepar Capsule
        elif syp:
            return "002188"  # Jetepar Syrup
        else:
            return ""
    elif "MAIORAD" in t or "MAIROAD" in t or "MAIROD" in t:
        if inj:
            return "009072"  # Maiorad Injection
        elif tab:
            return "012961"  # Maiorad Tablet
        else:
            return ""
    elif "MALTEM" in t:
        if ds:
            return "071560"  # Maltem Plus DS Tablet
        else:
            return "085180"  # Maltem Plus Tablet
    elif "AFLOXAN" in t or "AFLOXON" in t or "AFLOXIN" in t:
        if cap:
            return "008376"  # Afloxan Capsule
        elif tab:
            return "017230"  # Afloxan Tablet
        else:
            return ""
    elif "ALOPRA" in t:
        return "029986"  # Alopra Tablet
    elif "AVOR" in t:
        if has("2"):
            return "007853"  # Avor Tablet 2mg
        elif has("1"):
            return "006584"  # Avor Tablet 1mg
        else:
            return ""
    elif "BIGUANIL" in t or "BIGUANAIL" in t:
        if has("500"):
            return "005310"  # Biguanil Tablet 500mg
        elif has("250"):
            return "003718"  # Biguanil Tablet 250mg
        else:
            return ""
    elif "BUPREGESIC" in t:
        return "009890"  # Bupregesic Injection
    elif "CODAMIN" in t:
        return "028729"  # Codamin-P Tablet
    elif "CYANORIN" in t or "CYNORIN" in t:
        return "005425"  # Cyanorin Forte Injection
    elif "DEPROGESIC" in t:
        return "081838"  # Deprogesic-P Tablet
    elif "DIAZEPAM" in t:
        return "002984"  # Diazepam Tablet 5mg
    elif "EBAST" in t:
        return "023906"  # Ebast Tablet
    elif "GILBEN" in t:
        return "012648"  # Gilben Tablet
    elif "HISTAFEX" in t:
        if has("180"):
            return "031038"  # Histafex Tablet 180mg
        elif has("120"):
            return "031037"  # Histafex Tablet 120mg
        else:
            return ""
    elif "HISTOFAX" in t:
        if has("180"):
            return "031038"  # Histafex Tablet 180mg
        elif has("120"):
            return "031037"  # Histafex Tablet 120mg
        else:
            return ""
    elif "ISRIP" in t:
        if has("4"):
            return "035297"  # Isrip Tablets 4mg
        elif has("3"):
            return "035296"  # Isrip Tablets 3mg
        elif has("2"):
            return "035295"  # Isrip Tablets 2mg
        elif has("1"):
            return "035294"  # Isrip Tablets 1mg
        else:
            return ""
    elif "METRONIDAZOLE" in t:
        if has("400"):
            return "081274"  # Metronidazole Tablet 400mg
        elif has("200"):
            return "008909"  # Metronidazole Tablet 200mg
        else:
            return ""
    elif "MINGAIR" in t or "MINQAIR" in t:  # MINQAIR = PDF ki alag spelling
        if has("10"):
            return "038427"  # Mingair Tablets 10mg
        elif has("5"):
            return "038426"  # Mingair Tablets 5mg
        else:
            return ""
    elif "MOXILIUM" in t:
        if drops:
            return "006782"  # Moxilium Drops
        elif cap and (has("500") or n("500")):
            return "008908"  # Moxilium Capsule 500mg
        elif cap and (has("250") or n("250")):
            return "006784"  # Moxilium Capsule 250mg
        elif (susp or syp) and (has("250") or n("250")):
            return "012649"  # Moxilium Suspension 250mg
        elif (susp or syp) and (has("125") or n("125")):
            if "45ML" in s:
                return "006783 - 45ml"  # Moxilium Suspension 125mg 45ml
            elif "90ML" in s:
                return "006783 - 90ml"  # Moxilium Suspension 125mg 90ml
            return "006783"  # Moxilium Suspension 125mg 60ml
        else:
            return ""
    elif "OBEXIL" in t:
        return "032259"  # Obexil Tablet
    elif "PCLAC" in t:
        return "019133"  # PC-Lac Syrup
    elif "PROBITOR" in t or "PROBITAR" in t:
        return "016654"  # Probitor Capsule 20mg
    elif "SAVELOX" in t:
        if has("500"):
            return "029328"  # Savelox Tablet 500mg
        elif has("250"):
            return "032255"  # Savelox Tablet 250mg
        else:
            return ""
    elif "SUPRACEF" in t:
        if cap:
            return "024820"  # Supracef Capsule 400mg
        elif (susp or syp or ds) and (ds or "200MG" in s):
            return "028727"  # Supracef DS Suspension 200mg
        elif susp or syp:
            return "024819"  # Supracef Suspension 100mg
        else:
            return ""
    elif "SUPRALOX" in t:
        return "028728"  # Supralox Suspension 40mg
    elif "TRAMAGESIC" in t or "TRAMGESIC" in t:
        if inj:
            return "026920"  # Tramagesic Injection 100mg
        elif cap:
            return "029327"  # Tramagesic Capsule 50mg
        else:
            return ""
    elif "VIGROL" in t or "VIGORAL" in t:  # VIGORAL = PDF ki alag spelling
        return "007018"  # Vigrol Forte Tablet
    elif "VIKONON" in t or "VIKONAN" in t:  # VIKONAN = PDF ki alag spelling
        return "006406"  # Vikonon Forte Syrup

    return None  # brand not in rules -> fuzzy fallback


# Item master mein ye Item na mile to row ka naam PDF ka lamba naam ke bajaye ye dikhao
# (key: item code, spaces/dash ka farq nahi parta)
FALLBACK_ITEM_NAMES = {
    "006783 - 45ml": "Moxilium Suspension 125mg - 45ml",
    "006783": "Moxilium Suspension 125mg - 60ml",
    "006783 - 90ml": "Moxilium Suspension 125mg - 90ml",
    "012649": "Moxilium Suspension 250mg",
}


def _fallback_item_name(code):
    k = re.sub(r"[^a-z0-9]", "", str(code or "").lower())
    for c, nm in FALLBACK_ITEM_NAMES.items():
        if re.sub(r"[^a-z0-9]", "", c.lower()) == k:
            return nm
    return None


def _resolve_item_code(code, name_by_code, text=None):
    """Rule se aaya code Item master ke naam se bilkul hubahu na ho (e.g. '006783 - 45ml'
    vs '006783-45ml' / '006783 – 45 ML') to bhi dhoondta hai. Na mile to None."""
    if code in name_by_code:
        return code

    def sq(v):
        return re.sub(r"[^a-z0-9]", "", str(v or "").lower())

    c = sq(code)
    for k in name_by_code:
        if sq(k) == c:
            return k
    # "006783 - 45ml": base code + size. Base se shuru hone wale item jin ke code ya
    # naam mein wo size ho
    m = re.match(r"^\s*(\d+)\s*[-\u2013\u2014]\s*(\S.*)$", str(code))
    if m:
        base, size = m.group(1), sq(m.group(2))
        hits = [
            k
            for k, nm in name_by_code.items()
            if sq(k).startswith(base) and size in (sq(k) + sq(nm))
        ]
        if len(hits) == 1:
            return hits[0]
        # master ka code bilkul alag ho: PDF ke brand + size wale item ke naam se dhoondein
        b = re.match(r"[A-Za-z]+", str(text or "").strip())
        if b and len(b.group(0)) >= 4:
            brand = b.group(0).lower()
            hits = [
                k
                for k, nm in name_by_code.items()
                if brand in sq(nm) and size in sq(nm)
            ]
            if len(hits) == 1:
                return hits[0]
    return None


def add_item_code_and_name(info, item_list=None, threshold=80):
    """
    Adds 'code' and 'item_name' (correct spelling from the Item master) to every row.
    1) explicit if/elif rules (get_item_code_by_rules)
    2) fuzzy matching only for brands the rules do not cover
    Rows may carry 'item_full' (full PDF product text incl. strength); it is used
    for matching when present, otherwise 'item'.
    """
    if item_list is None:
        item_list = frappe.db.get_all(
            "Item",
            fields=["name", "item_name", "trade_price", "item_type", "item_power"],
            as_list=True,
        )

    name_by_code = {}
    candidates = []
    for row in item_list:
        name_by_code[row[0]] = (row[1] or "").strip()
        brand, form, strengths = _parse_item_name(row[1])
        candidates.append(
            {
                "code": row[0],
                "name": (row[1] or "").strip(),
                "brand": brand,
                "form": form,
                "strengths": strengths,
            }
        )

    for x in info:
        text = _clean_pdf_name(x.get("item_full") or x.get("item"))
        code = get_item_code_by_rules(text)
        if code:
            code = _resolve_item_code(code, name_by_code, text) or code
        if code and code in name_by_code:
            x["code"] = code
            x["item_name"] = name_by_code[code]
        elif code is None:
            match = _best_item_match(text, candidates, threshold)
            if match:
                x["code"] = match["code"]
                x["item_name"] = match["name"]
            else:
                x["code"] = ""
                x["item_name"] = x.get("item")
        else:
            # "" = rule ne form/strength unclear kaha; warna rule ka code dikhayein
            # (master mein na ho to validation error degi)
            x["code"] = code or ""
            x["item_name"] = (_fallback_item_name(code) if code else None) or x.get(
                "item"
            )
    return info


# In brands ki rows PDF mein hon to bhi output aur validation se bilkul hata di jati hain
# (spaces/symbols ka farq nahi parta: "DEKOF TABLET" == "dekof-tablet")
IGNORED_ITEMS = [
    "MILID",
    "SUPRALOX 100MG",  # Supralox 100mg Tab
    "DEKOF TAB",  # Dekof Tablet
    "VIRTIL-S CAP",
    "POP-C TAB",
    "MILD 400F TABS",
]


def _is_ignored_item(name):
    t = re.sub(r"[^a-z0-9]", "", str(name or "").lower())
    return any(re.sub(r"[^a-z0-9]", "", b.lower()) in t for b in IGNORED_ITEMS)


def _is_header_row(x):
    """PDF ki header lines ('Product Name Expiry', 'Description' etc.) ko row na banne do."""
    t = re.sub(r"[^a-z0-9]", "", str(x.get("item") or "").lower())
    if not t:
        return True
    if t.startswith("productname") or t in (
        "product",
        "description",
        "item",
        "itemname",
        "name",
        "total",
        "grandtotal",
    ):
        return True
    # trade price maujood ho lekin number na ho (e.g. "T.P.", "Rate") to header hai
    tp = x.get("trade_price")
    if tp not in (None, ""):
        try:
            float(str(tp).replace(",", "").strip())
        except ValueError:
            return True
    return False


def _check_duplicate_dates(from_date, to_date):
    if frappe.db.get_list(
        "Sale Stock Detail", filters={"from": from_date, "to": to_date}, as_list=True
    ):
        frappe.throw("Same dates record already exist")
    if frappe.db.get_list(
        "Sale Stock Detail", filters={"from": from_date}, as_list=True
    ):
        frappe.throw("Same From date record already exist")
    if frappe.db.get_list("Sale Stock Detail", filters={"to": to_date}, as_list=True):
        frappe.throw("Same To date record already exist")


_LAHORE_RATE_RE = re.compile(r"^\d+\.\d{2}$")


def _parse_lahore_new(path):
    """Lahore 'Sale Invoice' (4M Technologies) format.
    Row: <code> <name...> <rate> + 18 values:
      0 opening,1 -,2 purchase,3 -,4 return,5 -,6 total,7 -,8 net sale,9 bonus,10 sale value,
      11 closing,12 -,13 closing value,14 today sale,15 today return,16 last month qty,17 last month value
    '-' means 0, minus numbers (-6) are kept as they are.
    Returns [] if the PDF is not in this format."""
    # Swift Sales / Muslim Traders (Quirky Tech) format Lahore ka nahi hai
    txt = re.sub(r"[^a-z0-9]", "", _first_page_text(path).lower())
    if "netsales" in txt and "adjustment" in txt:
        return []
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in (page.extract_text() or "").split("\n"):
                tok = ln.split()
                if len(tok) < 20 or not re.match(r"^\d{4,}$", tok[0]):
                    continue
                ri = next(
                    (i for i in range(2, len(tok)) if _LAHORE_RATE_RE.match(tok[i])),
                    None,
                )
                if ri is None:
                    continue
                vals = ["0" if t == "-" else t for t in tok[ri + 1 :]]
                if len(vals) < 18:
                    continue
                # pack ("1X5", "112ML") wali PDF (e.g. Muslim Traders) is format ki nahi
                if not all(_G_NUM_RE.match(v) for v in vals[:18]):
                    continue
                name = " ".join(tok[1:ri])
                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "trade_price": tok[ri],
                        "opening_stock": vals[0],
                        "purchase": vals[2],
                        "return": vals[4],
                        "sale": vals[8],
                        "bonus": vals[9],
                    }
                )
    return rows


PARSER_VERSION = "stock-sale-v18"


def _page_lines(page):
    """Page ki lines ko words ki y-position se banata hai (extract_text ki tarteeb par
    bharosa nahi). Har line = words x0 ke hisab se sorted."""
    words = page.extract_words(keep_blank_chars=False) or []
    words.sort(key=lambda w: (w["top"], w["x0"]))
    lines, cur, cur_top = [], [], None
    for w in words:
        if cur_top is None or abs(w["top"] - cur_top) <= 3:
            cur.append(w)
            cur_top = w["top"] if cur_top is None else cur_top
        else:
            lines.append(cur)
            cur, cur_top = [w], w["top"]
    if cur:
        lines.append(cur)
    return [
        " ".join(w["text"] for w in sorted(ln, key=lambda w: w["x0"])) for ln in lines
    ]


def _page_word_lines(page):
    """_page_lines jaisa, lekin words (x0/x1 ke saath) wapas karta hai."""
    words = page.extract_words(keep_blank_chars=False) or []
    words.sort(key=lambda w: (w["top"], w["x0"]))
    lines, cur, cur_top = [], [], None
    for w in words:
        if cur_top is None or abs(w["top"] - cur_top) <= 3:
            cur.append(w)
            cur_top = w["top"] if cur_top is None else cur_top
        else:
            lines.append(cur)
            cur, cur_top = [w], w["top"]
    if cur:
        lines.append(cur)
    return [sorted(ln, key=lambda w: w["x0"]) for ln in lines]


def _first_page_text(path):
    if _is_excel_file(path):
        return ""
    try:
        with _open_pdf(path) as pdf:
            return (pdf.pages[0].extract_text() or "") if pdf.pages else ""
    except Exception:
        return ""


_G_NUM_RE = re.compile(r"^-?\d[\d,]*(?:\.\d+)?$|^-$")
_G_RATE_RE = re.compile(r"^\d[\d,]*\.\d{2}$")
_G_EXP_RE = re.compile(r"^[A-Za-z]{3}-\d{4}$")


def _parse_gujrat(path):
    """Gujrat 'STOCK & SALE REPORT' (Ahmad Enterprises).
    Row: <rate> <product name...> <expiry Mon-YYYY> + 12 values:
      0 open, 1 purchase, 2 purchase bonus, 3 total, 4 sale, 5 sale bonus,
      6 sale value, 7 return, 8 return(-), 9 expired, 10 balance, 11 balance value
    Returns [] if the PDF is not in this format."""
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                tok = ln.split()
                if len(tok) < 14 or not _G_RATE_RE.match(tok[0]):
                    continue
                vals = tok[-12:]
                if not all(_G_NUM_RE.match(v) for v in vals):
                    continue
                name_tok = tok[1:-12]
                if name_tok and _G_EXP_RE.match(name_tok[-1]):
                    name_tok = name_tok[:-1]
                if not name_tok:
                    continue
                name = " ".join(name_tok)
                if _is_ignored_item(name):
                    continue
                v = ["0" if t == "-" else t.replace(",", "") for t in vals]
                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "trade_price": tok[0].replace(",", ""),
                        "opening_stock": v[0],
                        "purchase": v[1],
                        "purchase_bonus": v[2],
                        "total": v[3],
                        "sale": v[4],
                        "bonus": v[5],
                        "return": v[7],
                        "balance": v[10],
                        "gujrat_stock": True,
                    }
                )
    return rows


_M_GROUP_RE = re.compile(r"^[A-Za-z]$")


def _parse_multan(path):
    """Multan 'SALES & STOCK REPORT' (Haris Traders).
    Row: <group> <code> <description...> <T.P.> + 8 values:
      0 opening, 1 purchase, 2 sale qty, 3 sale value, 4 bonus, 5 S.E.P.,
      6 closing stock, 7 closing value
    '-0' means 0, a minus sale (e.g. -2) is kept as it is.
    Returns [] if the PDF is not in this format (old table parser is used then)."""
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                tok = ln.split()
                if (
                    len(tok) < 12
                    or not _M_GROUP_RE.match(tok[0])
                    or not re.match(r"^\d+$", tok[1])
                    or not _G_RATE_RE.match(tok[-9])
                ):
                    continue
                vals = tok[-8:]
                if not all(_G_NUM_RE.match(v) for v in vals):
                    continue
                name = " ".join(tok[2:-9])
                if not name or _is_ignored_item(name):
                    continue
                v = ["0" if t in ("-", "-0") else t.replace(",", "") for t in vals]
                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "pdf_code": tok[1],
                        "trade_price": tok[-9].replace(",", ""),
                        "opening_stock": v[0],
                        "purchase": v[1],
                        "sale": v[2],
                        "bonus": v[4],
                        "balance": v[6],
                        "multan_stock": True,
                    }
                )
    return rows


def _parse_thatta(path):
    """Thatta 'SALES, STOCK & RETURN REPORT' (Noorani Medicos).
    Table, 17 columns (khali cell = 0):
      0 item, 1 rate, 2 open, 3 rcvd, 4 total, 5 transfered, 6 last month, 7 today,
      8 sale qty, 9 sale bonus, 10 return qty, 11 return bonus,
      12 net sale qty, 13 net sale bonus, 14 amount, 15 closing qty, 16 closing amt
    sale = NET sale (return pehle hi minus ho chuka hota hai).
    Returns [] if the PDF is not in this format (old table parser is used then)."""
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables() or []:
                for r in table:
                    if not r or len(r) < 17 or not r[0] or not r[1]:
                        continue
                    name = re.sub(r"\s+", " ", str(r[0]).replace("\n", " ")).strip()
                    rate = str(r[1]).replace(",", "").strip()
                    if not name or not _G_RATE_RE.match(rate):
                        continue
                    v = []
                    for c in r[2:17]:
                        c = str(c or "").replace(",", "").strip()
                        v.append("0" if c in ("", "-") else c)
                    if not all(_G_NUM_RE.match(c) for c in v):
                        continue
                    if _is_ignored_item(name):
                        continue
                    rows.append(
                        {
                            "item": name,
                            "item_full": name,
                            "trade_price": rate,
                            "opening_stock": v[0],
                            "purchase": v[1],
                            "total": v[2],
                            "sale": v[10],
                            "bonus": v[11],
                            "return": v[8],
                            "balance": v[13],
                            "thatta_stock": True,
                            "sale_is_net": True,
                        }
                    )
    return rows


def _sahiwal_columns(words):
    """Header words ki x-position se columns ke centers. Na mile to None."""

    def find(t):
        return [w for w in words if w["text"].upper() == t]

    def cx(w):
        return (w["x0"] + w["x1"]) / 2

    opn, rc, bonus = find("OPEN"), find("RCVD"), find("BONUS")
    if not opn or not rc or len(bonus) < 3:
        return None
    tot = [w for w in find("TOTAL") if abs(w["top"] - opn[0]["top"]) <= 4]
    if not tot:
        return None
    sub = sorted(
        [
            w
            for w in words
            if w["text"].upper() in ("QTY", "BONUS", "AMOUNT", "AMT")
            and abs(w["top"] - bonus[0]["top"]) <= 4
        ],
        key=lambda w: w["x0"],
    )
    if len(sub) < 9:
        return None
    names = [
        "sale_qty",
        "sale_bonus",
        "return",
        "return_bonus",
        "net_qty",
        "net_bonus",
        "net_amount",
        "closing",
        "closing_amt",
    ]
    cols = [
        ("opening_stock", cx(opn[0])),
        ("purchase", cx(rc[0])),
        ("total", cx(tot[0])),
    ]
    cols += [(n, cx(w)) for n, w in zip(names, sub[:9])]
    return cols


def _parse_sahiwal(path):
    """Sahiwal 'SALES, STOCK & RETURN REPORT' (ZMS Distributors, DevoTech software).
    Text PDF, khali cells chhoti hui hain, isliye har number ko header ki x-position se
    column milta hai. Row: <name...> <rate> + numbers.
    sale = NET sale qty, bonus = net bonus, balance = closing qty.
    Returns [] agar PDF is format ki na ho (purana Sahiwal parser chalega)."""
    rows = []
    with _open_pdf(path) as pdf:
        cols = None
        for page in pdf.pages:
            words = page.extract_words(keep_blank_chars=False) or []
            cols = _sahiwal_columns(words) or cols
            if not cols:
                continue
            for line in _page_word_lines(page):
                texts = [w["text"] for w in line]
                ri = next(
                    (
                        i
                        for i in range(1, len(line) - 2)
                        if _G_RATE_RE.match(texts[i])
                        and all(_G_NUM_RE.match(t) for t in texts[i + 1 :])
                    ),
                    None,
                )
                if ri is None:
                    continue
                name = " ".join(texts[:ri]).strip()
                if not name or _is_ignored_item(name):
                    continue
                v = {}
                for w in line[ri + 1 :]:
                    c = (w["x0"] + w["x1"]) / 2
                    col = min(cols, key=lambda k: abs(k[1] - c))[0]
                    t = w["text"].replace(",", "")
                    if col not in v:
                        v[col] = "0" if t in ("-", "-0") else t

                def g(k):
                    return v.get(k, "0")

                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "trade_price": texts[ri].replace(",", ""),
                        "opening_stock": g("opening_stock"),
                        "purchase": g("purchase"),
                        "total": g("total"),
                        "sale": g("net_qty") if "net_qty" in v else g("sale_qty"),
                        "bonus": g("net_bonus"),
                        "return": g("return"),
                        "balance": g("closing"),
                        "sahiwal_stock": True,
                        "sale_is_net": True,
                    }
                )
    return rows


def _parse_okara(path):
    """Okara / Vehari 'Stock And Sales' (Life Line Distributor).
    Text PDF. Row: <code> <product name... pack> <rate> + 12 values:
      0 OB, 1 purchase, 2 total, 3 sale, 4 bonus, 5 net sale, 6 sale value,
      7 trf in, 8 trf out, 9 exp/brk, 10 closing qty, 11 closing value
    Pehle wale Okara mapping jaisa: sale = 'Sale' (3), bonus = 'Bon' (4).
    Product naam ke aakhir ka pack ("1", "1'S", "20'S") strength na samjha jaye isliye
    'item_full' mein se hata diya jata hai ('item' mein poora naam rehta hai).
    Transfer IN/OUT: tin = trf in (7), tout = trf out (8).
    Returns [] agar PDF is format ki na ho (purana Okara parser chalega)."""
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                tok = ln.split()
                if len(tok) < 15 or not re.match(r"^\d+$", tok[0]):
                    continue
                if not _G_RATE_RE.match(tok[-13]):
                    continue
                vals = tok[-12:]
                if not all(_G_NUM_RE.match(v) for v in vals):
                    continue
                name_tok = tok[1:-13]
                if not name_tok:
                    continue
                name = " ".join(name_tok).strip()
                if _is_ignored_item(name):
                    continue
                full_tok = list(name_tok)
                if len(full_tok) >= 2 and re.match(
                    r"^\d+(?:['\u2019;]S)?$", full_tok[-1], re.I
                ):
                    full_tok = full_tok[:-1]
                v = ["0" if t in ("-", "-0") else t.replace(",", "") for t in vals]
                transfer = (_num(v[7]) or 0) - (_num(v[8]) or 0)
                rows.append(
                    {
                        "item": name,
                        "item_full": " ".join(full_tok),
                        "pdf_code": tok[0],
                        "trade_price": tok[-13].replace(",", ""),
                        "opening_stock": v[0],
                        "purchase": v[1],
                        "total": v[2],
                        "sale": v[3],
                        "bonus": v[4],
                        "return": "0",
                        "balance": v[10],
                        "tin": v[7],
                        "tout": v[8],
                        "transfer_net": _fmt_num(transfer),
                        "okara_stock": True,
                    }
                )
    return rows


_MUSLIM_PACK_RE = re.compile(r"^(?=.*\d)(?=.*[A-Za-z])\S+$")  # 1X5, 112ML, 10X10


def _fmt_num(n):
    return str(int(n)) if n == int(n) else str(n)


def _parse_muslim(path):
    """'Sale And Stock Report' (Muslim Traders / Swift Sales, Quirky Tech software).
    Row: <code> <name...> <rate> [<pack>] + 18 values (qty, bonus ke jode):
      0-1 opening, 2-3 purchase, 4-5 return, 6-7 total, 8-9 net sale (qty, bonus),
      10 sale value, 11-12 adjustment, 13-14 closing, 15 closing value,
      16 today sale, 17 today return
    sale = NET sale. Bonus stock alag column mein hai, isliye validation ke liye
    purchase_bonus = opening bonus + purchase bonus, total/balance = qty + bonus.
    Pack kabhi khali hota hai (e.g. Jetepar Syp 112ML). Header mein 'Net Sales' aur
    'Adjustment' ho to pack optional hai; warna pack zaroori (Lahore format se
    confusion se bachne ke liye).
    Returns [] agar PDF is format ki na ho."""
    txt = re.sub(r"[^a-z0-9]", "", _first_page_text(path).lower())
    header_ok = "netsales" in txt and "adjustment" in txt
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                tok = ln.split()
                if len(tok) < 21 or not re.match(r"^\d+$", tok[0]):
                    continue
                vals = tok[-18:]
                if not all(_G_NUM_RE.match(v) for v in vals):
                    continue
                head = tok[1:-18]
                if (
                    len(head) >= 3
                    and _G_RATE_RE.match(head[-2])
                    and _MUSLIM_PACK_RE.match(head[-1])
                ):
                    # rate + pack maujood: <name> <rate> <pack>
                    rate, name = head[-2], " ".join(head[:-2]).strip()
                elif header_ok and len(head) >= 2 and _G_RATE_RE.match(head[-1]):
                    # pack khali: <name> <rate>
                    rate, name = head[-1], " ".join(head[:-1]).strip()
                else:
                    continue
                if not name or _is_ignored_item(name):
                    continue
                v = ["0" if t in ("-", "-0") else t.replace(",", "") for t in vals]
                n = [_num(t) or 0 for t in v]
                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "pdf_code": tok[0],
                        "trade_price": rate.replace(",", ""),
                        "opening_stock": v[0],
                        "purchase": _fmt_num(
                            n[2] - n[4]
                        ),  # net purchase (return minus)
                        "purchase_bonus": _fmt_num(n[1] + n[3]),
                        "total": _fmt_num(n[6] + n[7]),
                        "sale": v[8],
                        "bonus": v[9],
                        "return": "0",
                        "balance": _fmt_num(n[13] + n[14]),
                        "muslim_stock": True,
                        "sale_is_net": True,
                    }
                )
    return rows


def _parse_okara_any(path):
    """Okara/Vehari: purana (Life Line) format, warna naya (Muslim Traders)."""
    return _parse_okara(path) or _parse_muslim(path)


_MW_PACK_RE = re.compile(r"^\d+(?:\*\d+)?\.?s$", re.I)  # 5.s, 20.s, 2*10.s
_MW_GROUP_ROWS = {
    "BLUE",
    "RED",
    "GREEN",
    "YELLOW",
    "WHITE",
    "ORANGE",
    "PINK",
    "TOTAL",
    "GRAND",
}


def _parse_mianwali(path):
    """Mianwali 'SALES PICTURE' (Aman Medicine Company).
    Row: <name...> [<form>] [<pack e.g. 2*10.s>] + 8 values:
      0 opening, 1 purchase rece., 2 purchase ret., 3 total stock, 4 net sales,
      5 bonus given, 6 closed balance, 7 net sales value
    Rate PDF mein nahi hota (Item master se aata hai). Pack naam se hata diya jata hai.
    Returns [] agar PDF is format ki na ho."""
    txt = re.sub(r"[^a-z0-9]", "", _first_page_text(path).lower())
    if "salespicture" not in txt:
        return []
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                tok = ln.split()
                if len(tok) < 9:
                    continue
                vals = tok[-8:]
                if not all(_G_NUM_RE.match(v) for v in vals):
                    continue
                name_tok = tok[:-8]
                if not name_tok or not re.search(r"[A-Za-z]", " ".join(name_tok)):
                    continue
                # group total row ("BLUE 239531 ...")
                if len(name_tok) == 1 and name_tok[0].upper() in _MW_GROUP_ROWS:
                    continue
                if len(name_tok) >= 2 and _MW_PACK_RE.match(name_tok[-1]):
                    name_tok = name_tok[:-1]
                name = " ".join(name_tok).strip()
                if not name or _is_ignored_item(name):
                    continue
                v = ["0" if t in ("-", "-0") else t.replace(",", "") for t in vals]
                n = [_num(t) or 0 for t in v]
                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "opening_stock": v[0],
                        "purchase": _fmt_num(n[1] - n[2]),  # net purchase
                        "total": v[3],
                        "sale": v[4],
                        "bonus": v[5],
                        "return": "0",
                        "balance": v[6],
                        "mianwali_stock": True,
                        "sale_is_net": True,
                    }
                )
    return rows


_K_PACK_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:ML|L|GM)?(?:[xX*]\d+(?:\.\d+)?)?(?:['\u2019]?[sS])?$", re.I
)  # 1x20's, 10MLX5's, 112ML, 3x10'S
_K_VOLUME_RE = re.compile(r"^\d+(?:\.\d+)?(?:ML|GM|L)$", re.I)  # 45ML, 112ML


def _karachi_columns(words):
    """Header ke words ki x-position se 6 columns ke centers:
    opening, purchase qty, purchase bonus, sales qty, sales bonus, closing.
    Na mile to None."""

    def cx(w):
        return (w["x0"] + w["x1"]) / 2

    opn = [w for w in words if w["text"].lower() == "opening"]
    cls = [w for w in words if w["text"].lower() == "closing"]
    if not opn or not cls:
        return None
    top = opn[0]["top"]
    # title ("Monthly Sales & Stock Report") ka 'Sales' na pakda jaye: header ki line ke qareeb
    pur = sorted(
        [
            w
            for w in words
            if w["text"].lower() == "purchase" and abs(w["top"] - top) <= 6
        ],
        key=lambda w: w["x0"],
    )
    sal = sorted(
        [w for w in words if w["text"].lower() == "sales" and abs(w["top"] - top) <= 6],
        key=lambda w: w["x0"],
    )
    if len(pur) < 2 or len(sal) < 2:
        return None
    return [cx(opn[0]), cx(pur[0]), cx(pur[1]), cx(sal[0]), cx(sal[1]), cx(cls[0])]


def _karachi_assign(nums, xs, anchors):
    """Khali cells PDF mein likhe hi nahi hote, isliye numbers kam ho sakte hain.
    Har number ko 6 columns mein se kaunsa column milta hai:
      1) x-position (number ka right edge) ke hisaab se sab se qareeb combination
      2) agar us se Open+Purchase+PurchaseBonus-Sales-SalesBonus = Closing na bane to
         aisa combination jo hisaab poora kare (aur x-position ke itna hi qareeb ho)
    PDF ka apna hisaab kabhi kabhi 1-10 se ghalat hota hai (breakage/adjustment); us
    surat mein x-position wala jawab hi rakha jata hai aur validation warning degi.
    Returns (values, combo): values = [open, purchase, p.bonus, sales, s.bonus, closing],
    combo = har number ka column index."""
    k = len(nums)
    spacing = max(min(b - a for a, b in zip(anchors, anchors[1:])), 10.0)
    best = None  # (cost, vals, ok, combo)
    best_ok = None
    for combo in combinations(range(6), k):
        v = [0.0] * 6
        for ci, val in zip(combo, nums):
            v[ci] = val
        ok = abs(v[0] + v[1] + v[2] - v[3] - v[4] - v[5]) <= 0.5
        cost = sum(abs(x - anchors[ci]) for ci, x in zip(combo, xs))
        if best is None or cost < best[0]:
            best = (cost, v, ok, combo)
        if ok and (best_ok is None or cost < best_ok[0]):
            best_ok = (cost, v, ok, combo)
    if best[2] or best_ok is None:
        return best[1], best[3]
    if best_ok[0] <= best[0] + spacing:
        return best_ok[1], best_ok[3]
    return best[1], best[3]


def _karachi_anchors(cols, samples):
    """Numbers right-aligned hote hain jabke header center mein: har column ka asli
    anchor (right edge) pehle pass ki assignment ke numbers se nikalte hain.
    samples = [(col_index, right_edge_x), ...]. Jis column mein koi number na mile uska
    anchor = header center + baaqi columns ka median farq."""
    by_col = {}
    for ci, x in samples:
        by_col.setdefault(ci, []).append(x)

    def med(vals):
        vals = sorted(vals)
        return vals[len(vals) // 2]

    offsets = [med(v) - cols[ci] for ci, v in by_col.items()]
    default = med(offsets) if offsets else 0.0
    return [med(by_col[i]) if i in by_col else cols[i] + default for i in range(6)]


def _parse_karachi(path):
    """Karachi 'Monthly Sales & Stock Report' (Noor Distributors).
    Text PDF, khali cells likhe nahi hote. Row:
      <code> <product description...> <packing> + numbers (1 se 6):
      0 opening, 1 purchase qty, 2 purchase bonus, 3 sales qty, 4 sales bonus, 5 closing
    Har number ko header ki x-position se column milta hai (pehle header center se,
    phir numbers ke asli right edge se calibrate kar ke); hisaab
    (open + purchase + bonus - sales - sales bonus = closing) se bhi check hota hai.
    Rate PDF mein nahi hota (Item master se aata hai).
    Packing naam se alag kar di jati hai; sirf volume wali (45ML, 112ML) 'item_full' mein
    rehti hai (Moxilium Syrup 45ml / 60ml / 90ml pehchanne ke liye).
    Returns [] agar PDF is format ki na ho."""
    entries = []  # (code, name, pack, tail_words)
    cols = None
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            words = page.extract_words(keep_blank_chars=False) or []
            cols = _karachi_columns(words) or cols
            if not cols:
                continue
            for line in _page_word_lines(page):
                texts = [w["text"] for w in line]
                if len(texts) < 3 or not re.match(r"^\d+$", texts[0]):
                    continue
                k = 0
                while k < 6 and k < len(texts) - 2 and _G_NUM_RE.match(texts[-1 - k]):
                    k += 1
                if k < 1:
                    continue
                name_tok = texts[1 : len(texts) - k]
                if not name_tok or not re.search(r"[A-Za-z]", " ".join(name_tok)):
                    continue
                pack = ""
                if len(name_tok) >= 2 and _K_PACK_RE.match(name_tok[-1]):
                    pack = name_tok[-1]
                    name_tok = name_tok[:-1]
                name = " ".join(name_tok).strip()
                if not name or _is_ignored_item(name):
                    continue
                entries.append((texts[0], name, pack, line[len(texts) - k :]))
    if not entries:
        return []

    def vals_of(tail):
        return [_num(w["text"]) or 0.0 for w in tail]

    # pass 1: header center se; pass 2: numbers ke asli right edge se calibrate kar ke
    anchors = list(cols)
    for pass_no in (1, 2):
        samples = []
        for _, _, _, tail in entries:
            if pass_no == 1:
                xs = [(w["x0"] + w["x1"]) / 2 for w in tail]
            else:
                xs = [w["x1"] for w in tail]
            _v, combo = _karachi_assign(vals_of(tail), xs, anchors)
            for ci, w in zip(combo, tail):
                samples.append((ci, w["x1"]))
        if samples:
            anchors = _karachi_anchors(cols, samples)

    rows = []
    for code, name, pack, tail in entries:
        xs = [w["x1"] for w in tail]
        v, _combo = _karachi_assign(vals_of(tail), xs, anchors)
        v = [_fmt_num(n) for n in v]
        full = name + (" " + pack if pack and _K_VOLUME_RE.match(pack) else "")
        rows.append(
            {
                "item": name,
                "item_full": full,
                "pdf_code": code,
                "opening_stock": v[0],
                "purchase": v[1],
                "purchase_bonus": v[2],
                "sale": v[3],
                "bonus": v[4],
                "return": "0",
                "balance": v[5],
                "karachi_stock": True,
                "sale_is_net": True,
            }
        )
    return rows


def _parse_mingora(path):
    """Mingora 'STOCK & SALE REPORT (SSR)' (Habib Medicine Company).
    Row: <code> <product name...> <T.P.> + 13 values (aakhir ka prev-month qty / Dev% ignore):
      0 opening, 1 purchase, 2 transfer IN, 3 transfer OUT, 4 total,
      5 net sale qty, 6 bonus, 7 sale amount, 8 fresh, 9 short, 10 expired,
      11 closing total, 12 closing amount
    sale = NET sale (return pehle hi minus ho chuka hota hai, e.g. -1).
    Transfer IN/OUT: tin = v[2], tout = v[3].
    Returns [] if the PDF is not in this format."""
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                tok = ln.split()
                if len(tok) < 16 or not re.match(r"^\d+$", tok[0]):
                    continue
                ri = next(
                    (
                        i
                        for i in range(2, len(tok) - 13)
                        if _G_RATE_RE.match(tok[i])
                        and all(_G_NUM_RE.match(t) for t in tok[i + 1 : i + 14])
                    ),
                    None,
                )
                if ri is None:
                    continue
                name = " ".join(tok[1:ri]).strip()
                if not name or _is_ignored_item(name):
                    continue
                v = [
                    "0" if t in ("-", "-0") else t.replace(",", "")
                    for t in tok[ri + 1 : ri + 14]
                ]
                transfer = (_num(v[2]) or 0) - (_num(v[3]) or 0)
                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "pdf_code": tok[0],
                        "trade_price": tok[ri].replace(",", ""),
                        "opening_stock": v[0],
                        "purchase": v[1],
                        "tin": v[2],
                        "tout": v[3],
                        "transfer_net": str(transfer),
                        "total": v[4],
                        "sale": v[5],
                        "bonus": v[6],
                        "return": "0",
                        "balance": v[11],
                        "mingora_stock": True,
                        "sale_is_net": True,
                    }
                )
    return rows


# ---------------------------------------------------------------------------
# Timergara 'Life Distributors' (Stock & Sale, May/June 2025 se naya format)
# Row: <code> <description...> <trade price> + 15 values:
#   0 open, 1 receipt qty, 2 receipt bns, 3 total, 4 sales qty, 5 sales bns,
#   6 return qty, 7 return bns, 8 net sale qty, 9 net sale bns, 10 sale value,
#   11 transfer in, 12 transfer out, 13 closing (qty+bns), 14 stock value
# sale = NET sale qty, bonus = NET bonus. Hisaab:
#   open + receipt + bns = total ;  total - net sale - net bns = closing
# Returns [] agar PDF is format ki na ho (purana legacy parser chalega).
# ---------------------------------------------------------------------------
def _parse_timergara(path):
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                tok = ln.split()
                if len(tok) < 18 or not re.match(r"^\d+$", tok[0]):
                    continue
                if not _G_RATE_RE.match(tok[-16]):
                    continue
                vals = tok[-15:]
                if not all(_G_NUM_RE.match(t) for t in vals):
                    continue
                name = re.sub(r"\s+", " ", " ".join(tok[1:-16])).strip(" :")
                if not name or not re.search(r"[A-Za-z]", name):
                    continue
                if _is_ignored_item(name):
                    continue
                v = ["0" if t in ("-", "-0") else t.replace(",", "") for t in vals]
                transfer = (_num(v[11]) or 0) - (_num(v[12]) or 0)
                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "pdf_code": tok[0],
                        "trade_price": tok[-16].replace(",", ""),
                        "opening_stock": v[0],
                        "purchase": v[1],
                        "purchase_bonus": v[2],
                        "total": v[3],
                        "sale": v[8],  # NET sale qty
                        "bonus": v[9],  # NET bonus
                        "return": v[6],
                        "tin": v[11],
                        "tout": v[12],
                        "transfer_net": _fmt_num(transfer),
                        "balance": v[13],
                        "closing_stock": v[
                            13
                        ],  # JS 'closing_stock' naam dhoondhe to bhi mile
                        "timergara_stock": True,
                        "sale_is_net": True,
                    }
                )
    return rows


# ---------------------------------------------------------------------------
# Kohat 'Sale & Stock Statment' (Farman & Brothers). Text PDF, khali cells likhe nahi hote.
# Row: <code> <description...> <rate> <open> <receipt> [sale qty] [sale bns] <sale amount>
#      <expiry> <closing> <closing amount>
# Sale amount pehla decimal (x.xx) number hota hai rate ke baad: us se pehle 2-4 numbers
# (open, receipt, sale qty, bonus), us ke baad 3 (expiry, closing, closing amount).
# 3 numbers hon to teesra sale qty hai (sale qty * rate = sale amount se check hota hai).
# Returns [] agar PDF is format ki na ho (purana Kohat table parser chalega).
# ---------------------------------------------------------------------------
_K_AMT_RE = re.compile(r"^-?\d[\d,]*\.\d{2}$")


def _parse_kohat(path):
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                tok = ln.split()
                if len(tok) < 8 or not re.match(r"^\d+$", tok[0]):
                    continue
                ri = next(
                    (i for i in range(2, len(tok)) if _G_RATE_RE.match(tok[i])), None
                )
                if ri is None:
                    continue
                rest = tok[ri + 1 :]
                # sale amount minus bhi ho sakta hai (sale return: -8404.90)
                ai = next((i for i, t in enumerate(rest) if _K_AMT_RE.match(t)), None)
                if ai is None or not (2 <= ai <= 4):
                    continue
                pre, amount, post = rest[:ai], rest[ai], rest[ai + 1 :]
                if len(post) < 2 or not all(_G_NUM_RE.match(t) for t in pre + post):
                    continue
                name = re.sub(r"\s+", " ", " ".join(tok[1:ri])).strip(" :")
                if not name or not re.search(r"[A-Za-z]", name):
                    continue
                if _is_ignored_item(name):
                    continue
                v = ["0" if t in ("-", "-0") else t.replace(",", "") for t in pre]
                v += ["0"] * (4 - len(v))  # open, receipt, sale qty, bonus
                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "pdf_code": tok[0],
                        "trade_price": tok[ri].replace(",", ""),
                        "opening_stock": v[0],
                        "purchase": v[1],
                        "sale": v[2],
                        "bonus": v[3],
                        "return": "0",
                        "balance": post[-2].replace(",", ""),
                        "closing_stock": post[-2].replace(",", ""),
                        "kohat_stock": True,
                    }
                )
    return rows


def _parse_area_sales(path):
    """'Area Wise Sales Statement' (Mandi Bahauddin / Phalia).
    Row: <product name...> <area1> <area2> ... <Total>  (khali area = likha hi nahi hota)
    sale = aakhri number (Total). Opening/purchase/rate PDF mein nahi hote
    (rate Item master se aata hai).
    Total = areas ka sum hota hai; isse name ke aakhir ka number (e.g. 'ISRIP 4')
    values se alag pehchana jata hai. Group total row ('BLUE ...') skip hoti hai.
    Returns [] agar PDF is format ki na ho."""
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                tok = ln.split()
                k = 0
                while (
                    k < len(tok) and tok[-1 - k] != "-" and _G_NUM_RE.match(tok[-1 - k])
                ):
                    k += 1
                # kam az kam 1 area + Total chahiye ("Page 1", "ISRIP 4" jaisi lines nahi)
                if k < 2 or k == len(tok):
                    continue
                name_tok = tok[: len(tok) - k]
                num_tok = tok[len(tok) - k :]
                nums = [_num(t) or 0 for t in num_tok]
                # pehla j jahan areas (nums[j:-1]) ka sum Total ke barabar ho;
                # us se pehle ke numbers product naam ka hissa hain
                j = next(
                    (
                        j
                        for j in range(len(nums) - 1)
                        if abs(sum(nums[j:-1]) - nums[-1]) <= 0.5
                    ),
                    0,
                )
                name_tok = name_tok + num_tok[:j]
                nums = nums[j:]
                name = " ".join(name_tok).strip()
                if not re.search(r"[A-Za-z]", name) or _is_ignored_item(name):
                    continue
                if re.match(r"^(total|grand|report|page|group|from)\b", name, re.I):
                    continue
                if len(name_tok) == 1 and not re.search(r"\d", name):
                    continue  # 'BLUE' jaisi group total row
                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "opening_stock": "0",
                        "purchase": "0",
                        "return": "0",
                        "sale": _fmt_num(nums[-1]),
                        "bonus": "0",
                        "area_sale": True,
                        "sale_is_net": True,
                    }
                )
    return rows


def _merge_wrapped_name(tokens):
    """Header ka wrapped naam jorta hai: ['JETEPA','R','SYP','112ML'] -> 'JETEPAR SYP 112ML'."""
    out = []
    for t in tokens:
        if (
            out
            and len(t) == 1
            and t.isalpha()
            and out[-1].isalpha()
            and len(out[-1]) >= 4
        ):
            out[-1] += t
        else:
            out.append(t)
    return " ".join(out)


def _parse_town_wise(path):
    """'SPO Town Wise Statement' (Quirky Tech software, e.g. Rahim Yar Khan / Swift Sales).
    Columns = products (header: 6 digit code + wrapped naam), rows = towns.
    Har product ki Net Sale qty aakhri 'Total' row mein hoti hai:
      Total <qty1> <qty2> ... <qtyN> <grand qty>   (neeche ki line mein amounts)
    sale = us product ki Total qty (grand total se check hota hai).
    Opening/purchase/rate PDF mein nahi hote (rate Item master se aata hai), isliye
    rows 'area_sale' flag se chalti hain (parse_pdf / validate mein wahi handling).
    Returns [] agar PDF is format ki na ho."""
    cols = []  # [{"code", "cx", "tokens"}]
    qtys = None
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            words = page.extract_words(keep_blank_chars=False) or []
            if not cols:
                codes = [w for w in words if re.match(r"^\d{6}$", w["text"])]
                if codes:
                    top = min(w["top"] for w in codes)
                    hdr = sorted(
                        [w for w in codes if abs(w["top"] - top) <= 3],
                        key=lambda w: w["x0"],
                    )
                    # header ka neeche ka hadd: pehli town row (7 digit code)
                    stops = [
                        w["top"]
                        for w in words
                        if re.match(r"^\d{7}$", w["text"]) and w["top"] > top + 3
                    ]
                    bottom = min(stops) if stops else top + 80
                    cols = [
                        {"code": w["text"], "cx": (w["x0"] + w["x1"]) / 2, "tokens": []}
                        for w in hdr
                    ]
                    hdr_ids = set(id(w) for w in hdr)
                    region = [
                        w
                        for w in words
                        if id(w) not in hdr_ids
                        and top - 1 <= w["top"] < bottom - 1
                        and w["text"] not in ("Total", "Amount")
                    ]
                    region.sort(key=lambda w: (round(w["top"]), w["x0"]))
                    for w in region:
                        c = (w["x0"] + w["x1"]) / 2
                        col = min(cols, key=lambda k: abs(k["cx"] - c))
                        col["tokens"].append(w["text"])
            if not cols:
                continue
            lines = _page_lines(page)
            for li, ln in enumerate(lines):
                tok = ln.split()
                if not tok or tok[0].lower() != "total":
                    continue
                nums = tok[1:]
                if not nums and li + 1 < len(lines):
                    nums = lines[li + 1].split()
                if not nums or not all(_G_NUM_RE.match(t) for t in nums):
                    continue
                n = len(cols)
                vals = [_num(t) or 0 for t in nums]
                cands = []
                if len(vals) == n + 1:  # qty-only line (amounts neeche alag line mein)
                    cands.append(vals[: n + 1])
                if len(vals) == 2 * n + 2:  # qty, amount ke jode
                    cands.append(vals[0 : 2 * n + 1 : 2])
                for cand in cands:
                    if abs(sum(cand[:n]) - cand[n]) <= 0.5:  # grand total se milta hai
                        qtys = cand[:n]
                        break
                if qtys is None and cands:
                    qtys = cands[0][:n]
    if not cols or qtys is None:
        return []
    rows = []
    for col, q in zip(cols, qtys):
        name = _merge_wrapped_name(col["tokens"]) or col["code"]
        if not q or _is_ignored_item(name):
            continue
        rows.append(
            {
                "item": name,
                "item_full": name,
                "pdf_code": col["code"],
                "opening_stock": "0",
                "purchase": "0",
                "return": "0",
                "sale": _fmt_num(q),
                "bonus": "0",
                "area_sale": True,  # rate Item master se, stock checks skip
                "sale_is_net": True,
            }
        )
    return rows


def _is_excel_file(path):
    """Excel/CSV file (.xls/.xlsx/.csv ya OLE/ZIP header) hai ya PDF?"""
    try:
        with open(path, "rb") as f:
            head = f.read(8)
    except Exception:
        return False
    if head.startswith(b"%PDF"):
        return False
    if head.startswith(b"\xd0\xcf\x11\xe0") or head.startswith(b"PK\x03\x04"):
        return True
    return str(path).lower().endswith((".xls", ".xlsx", ".xlsm", ".csv"))


def _read_table_rows(path):
    """Excel/CSV ki har sheet ko list-of-rows banata hai (header=None, khali cell = None,
    numpy types Python types mein). Returns [rows_of_sheet1, rows_of_sheet2, ...]."""
    sheets = None
    try:
        sheets = pd.read_excel(path, sheet_name=None, header=None)
    except ImportError as e:
        raise SSRSetupError(
            "Excel (.xls) file padhne ke liye server par 'xlrd' chahiye. "
            "Terminal mein chalayen: bench pip install xlrd  (phir bench restart). (%s)"
            % e
        )
    except Exception:
        # file .xls naam ki hai lekin asal mein CSV ho sakti hai
        try:
            sheets = {"csv": pd.read_csv(path, header=None, sep=None, engine="python")}
        except Exception:
            sheets = None
    if not sheets:
        return []
    out = []
    for df in sheets.values():
        if df is None or df.empty:
            continue
        df = df.astype(object).where(pd.notnull(df), None)
        out.append(df.values.tolist())
    return out


def _cell_str(v):
    """Excel cell -> parser ki string value ('' / '-' / NaN = 0, 77.0 = '77')."""
    if v is None:
        return "0"
    if isinstance(v, str):
        t = v.strip().replace(",", "")
        return "0" if t in ("", "-", "-0") else t
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "0"
    if f != f or f in (float("inf"), float("-inf")):
        return "0"
    if f == int(f):
        return str(int(f))
    return ("%.4f" % f).rstrip("0").rstrip(".")


def _parse_dik(path):
    """Dera Ismail Khan 'SALES & STOCK STATEMENT' (Lodhi Traders) Excel.
    Header row: CODE | DESCRIPTION | Trade Price | Opening Stock | Receipt Qty |
    Receipt Bonus | Receipt Amount | Sale Qty | Sale Bonus | Sale Amount | Expiry |
    Transfer IN | Transfer Out | Closing Qty | Closing Amount.
    Columns DESCRIPTION se gin kar lete hain (offsets), isliye code ka column aage-peechay
    ho to bhi chalta hai. TOTAL row aur khali/sub-header rows chhor di jati hain.
    Transfer IN/OUT: tin = IN, tout = Out.
    Returns [] if the file is not in this format."""
    if not _is_excel_file(path):
        return []
    rows = []
    for table in _read_table_rows(path):
        hdr = c_code = c_desc = None
        for i, r in enumerate(table):
            cells = [str(c).strip().upper() if c is not None else "" for c in r]
            if "CODE" in cells and "DESCRIPTION" in cells:
                hdr, c_code, c_desc = i, cells.index("CODE"), cells.index("DESCRIPTION")
                break
        if hdr is None:
            continue
        hcells = [str(c).strip().upper() if c is not None else "" for c in table[hdr]]
        if len(hcells) < c_desc + 13 or hcells[c_desc + 10] != "IN":
            continue  # layout alag hai
        for r in table[hdr + 1 :]:
            if len(r) < c_desc + 13:
                continue
            desc = r[c_desc]
            if not isinstance(desc, str) or not desc.strip():
                continue
            name = re.sub(r"\s+", " ", desc).strip()
            if name.upper().startswith("TOTAL") or _is_ignored_item(name):
                continue
            if r[c_desc + 1] is None or _num(_cell_str(r[c_desc + 1])) is None:
                continue
            if not re.match(r"^\d+$", _cell_str(r[c_code])):
                continue
            v = [_cell_str(c) for c in r[c_desc + 1 : c_desc + 13]]
            # v: 0 rate,1 opening,2 recv qty,3 recv bonus,4 recv amt,5 sale qty,6 sale bonus,
            #    7 sale amt,8 expiry,9 IN,10 OUT,11 closing qty
            transfer = (_num(v[9]) or 0) - (_num(v[10]) or 0)
            rows.append(
                {
                    "item": name,
                    "item_full": name,
                    "pdf_code": _cell_str(r[c_code]),
                    "trade_price": v[0],
                    "opening_stock": v[1],
                    "purchase": v[2],
                    "purchase_bonus": v[3],
                    "tin": v[9],
                    "tout": v[10],
                    "transfer_net": str(
                        int(transfer) if transfer == int(transfer) else transfer
                    ),
                    "sale": v[5],
                    "bonus": v[6],
                    "return": v[8],
                    "balance": v[11],
                    "dik_stock": True,
                    "sale_is_net": True,
                }
            )
    return rows


# ---------------------------------------------------------------------------
# City -> parser. Nayi city: function likho + yahan ek line add karo.
# ---------------------------------------------------------------------------
SPECIAL_PARSERS = {
    "Gujrat": _parse_gujrat,
    "Lahore": _parse_lahore_new,
    "Thatta": _parse_thatta,
    "Multan": _parse_multan,
    "Sahiwal": _parse_sahiwal,
    "Okara": _parse_okara_any,
    "Vehari": _parse_okara_any,
    "Layyah": _parse_muslim,
    "Rahim Yar Khan": _parse_muslim,
    "RY Khan": _parse_muslim,
    "Mianwali": _parse_mianwali,
    "Karachi": _parse_karachi,
    "Mingora": _parse_mingora,
    "Swat": _parse_mingora,
    "Timergara": _parse_timergara,
    "Kohat": _parse_kohat,
    "Dera Ismail Khan": _parse_dik,
    "D.I. Khan": _parse_dik,
    "D.I.Khan": _parse_dik,
}

# In flags wali rows ka rate PDF ka hi use hota hai aur Total/Balance check hota hai
_STOCK_FLAGS = (
    "gujrat_stock",
    "multan_stock",
    "thatta_stock",
    "mingora_stock",
    "dik_stock",
    "sahiwal_stock",
    "okara_stock",
    "muslim_stock",
    "mianwali_stock",
    "karachi_stock",
    "timergara_stock",
    "kohat_stock",
)


def _run_special_parser(path, dist_city):
    fn = SPECIAL_PARSERS.get(dist_city)
    if not fn:
        return []
    # Excel file par PDF parser (aur PDF par Excel parser) chalane ka faida nahi
    if _is_excel_file(path) != (fn is _parse_dik):
        return []
    try:
        return fn(path) or []
    except SSRSetupError:
        raise
    except Exception:
        frappe.log_error(frappe.get_traceback(), "SSR parser failed: %s" % dist_city)
        return []


def _header_detect_parse(path):
    """PDF ke header se pakka pata chale (Sales Picture / Area Wise Sales / Habib Medicine /
    Stock Transfer / Muslim Traders format) to us ka parser chalao, chahe form mein koi
    bhi city select ho."""
    if _is_excel_file(path):
        try:
            return _parse_dik(path) or []
        except SSRSetupError:
            raise
        except Exception:
            frappe.log_error(frappe.get_traceback(), "SSR excel-detect failed")
            return []
    txt = re.sub(r"[^a-z0-9]", "", _first_page_text(path).lower())
    if "monthlysalesstockreport" in txt and "packing" in txt:
        try:
            return _parse_karachi(path) or []
        except Exception:
            frappe.log_error(frappe.get_traceback(), "SSR karachi-detect failed")
    if "salespicture" in txt:
        try:
            return _parse_mianwali(path) or []
        except Exception:
            frappe.log_error(frappe.get_traceback(), "SSR mianwali-detect failed")
    if "areawisesalesstatement" in txt:
        try:
            return _parse_area_sales(path) or []
        except Exception:
            frappe.log_error(frappe.get_traceback(), "SSR area-sales detect failed")
    if "spotownwisestatement" in txt:
        try:
            return _parse_town_wise(path) or []
        except Exception:
            frappe.log_error(frappe.get_traceback(), "SSR town-wise detect failed")
    if "habibmedicine" in txt or "stocktransfer" in txt:
        try:
            return _parse_mingora(path) or []
        except Exception:
            frappe.log_error(frappe.get_traceback(), "SSR header-detect failed")
    if "saleandstockreport" in txt and "netsales" in txt and "adjustment" in txt:
        try:
            return _parse_muslim(path) or []
        except Exception:
            frappe.log_error(frappe.get_traceback(), "SSR muslim-detect failed")
    return []


def _auto_parse(path):
    """City ka parser kuch na de (ya city list mein na ho) to PDF ke header/format se pehchano."""
    if _is_excel_file(path):
        order = [_parse_dik]
    else:
        txt = re.sub(r"[^a-z0-9]", "", _first_page_text(path).lower())
        order = [
            _parse_muslim,  # sab se pehle: warna lahore parser pack ko opening bana leta hai
            _parse_gujrat,
            _parse_multan,
            _parse_sahiwal,
            _parse_thatta,
            _parse_lahore_new,
        ]
        order.append(_parse_okara)
        if "habibmedicine" in txt or "stocktransfer" in txt:
            order.insert(0, _parse_mingora)
        else:
            order.append(_parse_mingora)
        if "monthlysalesstockreport" in txt and "packing" in txt:
            order.insert(0, _parse_karachi)
        if "salespicture" in txt:
            order.insert(0, _parse_mianwali)
        if "areawisesalesstatement" in txt:
            order.insert(0, _parse_area_sales)
        if "spotownwisestatement" in txt:
            order.insert(0, _parse_town_wise)
    for fn in order:
        try:
            rows = fn(path)
        except SSRSetupError:
            raise
        except Exception:
            rows = []
        if rows:
            return rows
    return []


def _apply_net_sale(info):
    """Sale = Sale - Return (net sale). Return dobara minus na ho."""

    def first_number(v):
        # "4305: 415" -> 4305 (bonus chhor do), "-" ya khali -> 0
        m = re.match(r"\s*(-?\d[\d,]*)", str(v or ""))
        return float(m.group(1).replace(",", "")) if m else 0.0

    for r in info:
        sale = first_number(r.get("sale"))
        ret = first_number(r.get("return"))
        r["sale"] = _fmt_num(sale - ret)
        r["return"] = _fmt_num(ret)
        r["sale_is_net"] = True


def _legacy_parse(path, dist_city):
    """Purane city-wise table/text parsers. Koi city match na ho to None.
    Alag function hai taake is mein koi bhi error baqi parsers ko kharab na kare
    (parse_pdf ise try/except mein chalata hai)."""
    if dist_city == "Mianwali":
        dist_city = "Mainwali"  # purane code mein spelling "Mainwali" hai
    alldata = []
    require_data = []
    info = None
    if (
        dist_city == "Abbotabad"
        or dist_city == "Bannu"
        or dist_city == "Jhelum"
        or dist_city == "Rawalpindi"
    ):
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                page = pdf.pages[x]
                data = page.extract_tables()
                alldata.append(data)
            for i in alldata[:]:
                for j in i[:]:
                    for w in j[:]:
                        arr = list(filter(None, w))
                        require_data.append(arr)
            for x in require_data[:]:
                if len(x) < 11:
                    require_data.remove(x)
            for i in require_data[:]:  # abbotabad,bannu,jhelum,rawalpindi
                i[0] = i[0].lstrip("0123456789 ")
                if i[1] == "-":
                    i[1] = re.sub("-", "0", i[1])
                i[3] = re.sub(" -", "", i[3])
                if i[3] == "-":
                    i[3] = re.sub("-", "0", i[3])
                i[4] = re.sub(" -", "", i[4])
                if i[4] == "-":
                    i[4] = re.sub("-", "0", i[4])
                i[5] = re.sub(" -", "", i[5])
                if i[5] == "-":
                    i[5] = re.sub("-", "0", i[5])
                if i[7] == "-":
                    i[7] = re.sub("-", "0", i[7])
                if i[8] == "-":
                    i[8] = re.sub("-", "0", i[8])
        info = filter_data_bannu(require_data)
    elif dist_city == "Islamabad" or dist_city == "Narowal":
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                page = pdf.pages[x]
                data = page.extract_tables()
                alldata.append(data)
            for i in alldata[:]:
                for j in i[:]:
                    for w in j[:]:
                        arr = list(filter(None, w))
                        require_data.append(arr)
            for x in require_data[:]:
                if len(x) < 11:
                    require_data.remove(x)
            for i in require_data[:]:  # islamabad,narowal
                i[0] = i[0].lstrip("0123456789 ")
                if i[1] == "-":
                    i[1] = re.sub("-", "0", i[1])
                i[2] = re.sub(r" \d+$", "", i[2])
                i[2] = re.sub(" -", "", i[2])
                if i[2] == "-":
                    i[2] = re.sub("-", "0", i[2])
                i[3] = re.sub(r" \d+$", "", i[3])
                i[3] = re.sub(" -", "", i[3])
                if i[3] == "-":
                    i[3] = re.sub("-", "0", i[3])
                i[4] = re.sub(" -", "", i[4])
                if i[4] == "-":
                    i[4] = re.sub("-", "0", i[4])
                i[6] = re.sub(r" \d+$", "", i[6])
                i[6] = re.sub(" -", "", i[6])
                if i[6] == "-":
                    i[6] = re.sub("-", "0", i[6])
                i[7] = re.sub(r" \d+$", "", i[7])
                i[7] = re.sub(" -", "", i[7])
                if i[7] == "-":
                    i[7] = re.sub("-", "0", i[7])
        info = filter_data_islamabad(require_data)
    elif dist_city == "Peshawar" or dist_city == "RY Khan":
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                page = pdf.pages[x]
                data = page.extract_tables()
                alldata.append(data)
            for i in alldata[:]:
                for j in i[:]:
                    for w in j[:]:
                        arr = list(filter(None, w))
                        require_data.append(arr)
            for x in require_data[:]:
                if len(x) < 11:
                    require_data.remove(x)
            for i in require_data[:]:  # peshawar, rahim yar khan
                i[0] = i[0].lstrip("0123456789 ")
                if i[1] == "-":
                    i[1] = re.sub("-", "0", i[1])
                i[2] = re.sub(r" \d+$", "", i[2])
                i[2] = re.sub(" -", "", i[2])
                if i[2] == "-":
                    i[2] = re.sub("-", "0", i[2])
                i[3] = re.sub(r" \d+$", "", i[3])
                i[3] = re.sub(" -", "", i[3])
                if i[3] == "-":
                    i[3] = re.sub("-", "0", i[3])
                i[6] = re.sub(r" \d+$", "", i[6])  # sale
                i[6] = re.sub(" -", "", i[6])
                if i[6] == "-":
                    i[6] = re.sub("-", "0", i[6])
                i[7] = re.sub(r" \d+$", "", i[7])  # return
                i[7] = re.sub(" -", "", i[7])
                if i[7] == "-":
                    i[7] = re.sub("-", "0", i[7])
        info = filter_data_peshawar(require_data)
        if dist_city == "Peshawar":
            _apply_net_sale(info)
    elif (
        dist_city == "Hyderabad"
        or dist_city == "Larkana"
        or dist_city == "Sukkur"
        or dist_city == "Thatta"
        or dist_city == "Mirpurkhas"
    ):
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                page = pdf.pages[x]
                data = page.extract_tables()
                alldata.append(data)
            for i in alldata[:]:
                for j in i[:]:
                    for w in j[:]:
                        if dist_city == "Larkana":
                            for x in range(0, len(w)):
                                if w[x] == "":
                                    w[x] = "0"
                        w = list(filter(None, w))
                        require_data.append(w)
            for x in require_data[:]:
                if len(x) < 13:
                    require_data.remove(x)
        if dist_city == "Hyderabad":
            info = filter_data_hyderabad(require_data)
        elif dist_city == "Larkana" or dist_city == "Sukkur" or dist_city == "Thatta":
            info = filter_data_larkana(require_data)
        elif dist_city == "Mirpurkhas":
            info = filter_data_mirpurkhas(require_data)
    elif (
        dist_city == "Chakwal"
        or dist_city == "Kohat"
        or dist_city == "M.B Din"
        or dist_city == "Multan"
        or dist_city == "Sahiwal"
        or dist_city == "Quetta"
    ):
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                page = pdf.pages[x]
                data = page.extract_tables()
                alldata.append(data)
            for i in alldata[:]:
                for j in i[:]:
                    for w in j[:]:
                        if dist_city == "Chakwal":
                            spl = re.split("  ", w[0])
                            for x in range(1, len(w)):
                                if w[x] == "":
                                    w[x] = "0"
                                spl.append(w[x])
                            arr = list(filter(None, spl))
                            require_data.append(arr)
                        elif dist_city == "Kohat":
                            w.pop(0)
                            for x in range(0, len(w)):
                                if w[x] == "":
                                    w[x] = "0"
                            w = list(filter(None, w))
                            require_data.append(w)
                        elif dist_city == "M.B Din":
                            for x in range(0, len(w)):
                                if w[x] == "":
                                    w[x] = "0"
                            require_data.append(w)
                        elif dist_city == "Multan":
                            w = list(filter(None, w))
                            require_data.append(w)
                        elif dist_city == "Sahiwal" or dist_city == "Quetta":
                            for x in range(0, len(w)):
                                if w[x] == "":
                                    w[x] = "0"
                            w = list(filter(None, w))
                            require_data.append(w)
            for x in require_data[:]:
                if dist_city == "Chakwal" or dist_city == "Kohat":
                    if len(x) < 9:
                        require_data.remove(x)
                elif dist_city == "M.B Din":
                    if x[1] == "Rate" or x[0] == "Total of BLUE" or x[0] == "Total of":
                        require_data.remove(x)
                elif dist_city == "Multan":
                    if len(x) < 9 or x[1] == "T.P.":
                        require_data.remove(x)
                elif dist_city == "Sahiwal":
                    if len(x) < 13:
                        require_data.remove(x)
                elif dist_city == "Quetta":
                    if (
                        len(x) < 11
                        or x[0] == "Product"
                        or x[0] == "Total"
                        or x[0] == "Grand Total"
                    ):
                        require_data.remove(x)
        if dist_city == "Chakwal":
            info = filter_data_chakwal(require_data)
        elif dist_city == "Kohat":
            info = filter_data_kohat(require_data)
        elif dist_city == "M.B Din":
            info = filter_data_mandibahudin(require_data)
        elif dist_city == "Multan":
            info = filter_data_multan(require_data)
        elif dist_city == "Sahiwal":
            info = filter_data_hyderabad(require_data)
        elif dist_city == "Quetta":
            info = filter_data_quetta(require_data)
    elif (
        dist_city == "D.G. Khan" or dist_city == "Okara" or dist_city == "Vehari"
    ):  # deraghazi khan
        aligndata = []
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                page = pdf.pages[x]
                data = page.extract_tables()
                alldata.append(data)
            for i in alldata[:]:
                for j in i[:]:
                    for w in j[:]:
                        data = re.split("\n", w[0])
                        aligndata.append(data)
            for x in aligndata:
                for y in x[:]:
                    require_data.append(y)
            for x in range(0, len(require_data)):
                require_data[x] = re.split(r"\s\s+", require_data[x])
                require_data[x].reverse()
            for x in require_data[:]:
                if len(x) < 14:
                    require_data.remove(x)
                elif x[0] == "Description":
                    require_data.remove(x)
        if dist_city == "D.G. Khan":
            info = filter_data_deraghazi(require_data)
        elif dist_city == "Okara" or dist_city == "Vehari":
            info = filter_data_okara(require_data)
    elif dist_city == "Bahawalnagar" or dist_city == "Bahawalpur":
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                data = pdf.pages[x].extract_text()
                data = re.sub("\n", ",", data)
                data = re.sub("Purchase.*", "", data)
                data = re.split(",", data)
                for y in range(0, len(data)):
                    arr = re.split(r"\s+", data[y])
                    require_data.append(arr)
            for x in require_data[:]:
                if len(x) < 16:
                    require_data.remove(x)
            for x in range(0, len(require_data)):
                require_data[x].reverse()
                name = (
                    require_data[x][-1]
                    + " "
                    + require_data[x][-2]
                    + " "
                    + require_data[x][-3]
                )
                require_data[x].append(name)
        info = filter_data_bahawalnagar(require_data)
    elif (
        dist_city == "Dadu"
        or dist_city == "Jacobabad"
        or dist_city == "Lahore"
        or dist_city == "Gujranwala"
        or dist_city == "Jhang"
        or dist_city == "Mardan"
        or dist_city == "Gujrat"
    ):
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                data = pdf.pages[x].extract_text()
                data = re.sub("\n", ",", data)
                data = re.split(",", data)
                for y in range(0, len(data)):
                    arr = re.split(r"\s+", data[y])
                    arr = list(filter(None, arr))
                    require_data.append(arr)
            for x in require_data[:]:
                if (
                    dist_city == "Dadu"
                    or dist_city == "Jacobabad"
                    or dist_city == "Gujranwala"
                ):
                    if len(x) < 14 or len(x) > 20 or x[0] == "Gr":
                        require_data.remove(x)
                    elif dist_city == "Gujranwala" and not re.match(r"^\d+$", x[0]):
                        require_data.remove(
                            x
                        )  # header line ("Product Name Rate ...") etc: product code se shuru nahi hoti
                if dist_city == "Lahore":
                    if len(x) < 12 or len(x) > 15:
                        require_data.remove(x)
                if dist_city == "Jhang":
                    x.pop(0)
                    if len(x) < 14 or len(x) > 20:
                        require_data.remove(x)
                if dist_city == "Mardan":
                    x.pop(0)
                    if len(x) < 20:
                        require_data.remove(x)
                if dist_city == "Gujrat":
                    x.pop(0)
                    if len(x) < 13 or x[1] == "PCW":
                        require_data.remove(x)

            if dist_city == "Jacobabad":
                require_data.pop(0)
            for x in range(0, len(require_data)):
                require_data[x].reverse()
                name = (
                    require_data[x][-1]
                    + " "
                    + require_data[x][-2]
                    + " "
                    + require_data[x][-3]
                )
                require_data[x].append(name)
        if dist_city == "Dadu" or dist_city == "Jacobabad":
            info = filter_data_dadu(require_data)
        elif dist_city == "Lahore":
            info = filter_data_lahore(require_data)
        elif dist_city == "Gujranwala":
            info = filter_data_gujranwala(require_data)
        elif dist_city == "Jhang":
            info = filter_data_jhang(require_data)
        elif dist_city == "Mardan":
            info = filter_data_mardan(require_data)
        elif dist_city == "Gujrat":
            info = filter_data_gujrat(require_data)
    elif dist_city == "Timergara":
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                data = pdf.pages[x].extract_text()
                data = re.split("\n", data)
                for y in range(0, len(data)):
                    arr = re.split(r"\s+", data[y])
                    arr = list(filter(None, arr))
                    require_data.append(arr)
            for x in require_data[:]:
                if dist_city == "Timergara":
                    x.pop(0)
                    if len(x) < 18 or x[0] == "Open" or x[0] == "Description":
                        require_data.remove(x)
            for x in range(0, len(require_data)):
                require_data[x].reverse()
                name = (
                    require_data[x][-1]
                    + " "
                    + require_data[x][-2]
                    + " "
                    + require_data[x][-3]
                )
                require_data[x].append(name)
        info = filter_data_timergara(require_data)
    elif dist_city == "Bhakkar" or dist_city == "Mainwali" or dist_city == "Sargodha":
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                data = pdf.pages[x].extract_text()
                data = re.sub("\n", ",", data)
                data = re.split(",", data)
                for y in range(0, len(data)):
                    arr = re.split(r"\s+", data[y])
                    arr = list(filter(None, arr))
                    require_data.append(arr)
            for x in require_data[:]:
                if dist_city == "Bhakkar":
                    for y in range(0, len(x)):
                        if x[y] == "-":
                            x[y] = "0"
                    x[0] = re.sub(r"[0-9]", "", x[0])
                    if len(x) < 14 or x[0] == "PR.ID":
                        require_data.remove(x)
                if dist_city == "Mainwali" or dist_city == "Sargodha":
                    if len(x) < 11 or x[0] == "Name":
                        require_data.remove(x)
            full_names = None
            if (dist_city == "Mainwali" or dist_city == "Sargodha") and require_data:
                # numbers wale columns ki tadaad (kam az kam 8): har row ke aakhir ke numbers ka
                # minimum. Is se pehle ka sara text poora product naam hai.
                ncols = max(8, min(_trailing_numeric_count(r) for r in require_data))
                full_names = [" ".join(r[:-ncols]).strip() for r in require_data]
            for x in range(0, len(require_data)):
                require_data[x].reverse()
                name = require_data[x][-1] + " " + require_data[x][-2]
                if full_names and full_names[x]:
                    name = full_names[x]
                require_data[x].append(name)
        if dist_city == "Bhakkar":
            info = filter_data_bhakkar(require_data)
        elif dist_city == "Mainwali" or dist_city == "Sargodha":
            info = filter_data_mainwali(require_data)
    elif (
        dist_city == "FAISALABAD"
        or dist_city == "Toba Tek Singh"
        or dist_city == "Sialkot"
        or dist_city == "Kasur"
    ):
        with _open_pdf(path) as pdf:
            for x in range(0, len(pdf.pages)):
                data = pdf.pages[x].extract_text()
                data = re.split("\n", data)
                for y in range(0, len(data)):
                    arr = re.sub(r"\s+", " ", data[y])
                    arr = re.split(r"\s", arr)
                    require_data.append(arr)
            for x in require_data[:]:
                if dist_city == "FAISALABAD":
                    if len(x) < 18:
                        require_data.remove(x)
                if dist_city == "Toba Tek Singh":
                    if len(x) < 12 or len(x) > 14:
                        require_data.remove(x)
                if dist_city == "Sialkot":
                    if len(x) < 16:
                        require_data.remove(x)
                if dist_city == "Kasur":
                    for y in range(0, len(x)):
                        if x[y] == "-":
                            x[y] = "0"
                    if len(x) < 11 or x[0] == "Product" or x[0] == "Group":
                        require_data.remove(x)
            for x in range(0, len(require_data)):
                require_data[x].reverse()
                name = (
                    require_data[x][-1]
                    + " "
                    + require_data[x][-2]
                    + " "
                    + require_data[x][-3]
                )
                require_data[x].append(name)
        if dist_city == "FAISALABAD":
            info = filter_data_faisalabad(require_data)
        elif dist_city == "Toba Tek Singh":
            info = filter_data_tobateksingh(require_data)
        elif dist_city == "Sialkot":
            info = filter_data_sialkot(require_data)
        elif dist_city == "Kasur":
            info = filter_data_kasur(require_data)
    elif dist_city == "Dera Ismail Khan":
        data = pd.read_excel(path)
        require_data = data.values.tolist()
        for x in require_data[:]:
            x[0] = str(x[0])
            if x[0] == "nan" or x[0] == "CODE":
                require_data.remove(x)
            x.pop(0)
        info = filter_data_deraismailkhan(require_data)
    return info


def _dedupe_rows(info):
    """Bilkul same rows (har field same) sirf ek dafa rakho. Parser double rows de
    (e.g. PDF text layer 2 dafa) to bhi table mein repeat na ho."""
    seen, out = set(), []
    for r in info:
        try:
            k = tuple(sorted((str(a), str(b)) for a, b in r.items()))
        except Exception:
            out.append(r)
            continue
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


@frappe.whitelist(allow_guest=True)
def parse_pdf(pdf_file, dist_city, from_date=None, to_date=None, skip_date_check=0):
    path = _resolve_pdf_path(pdf_file)
    if not int(skip_date_check or 0) and from_date and to_date:
        _check_duplicate_dates(from_date, to_date)
    info = None
    # 1) city ka apna parser ([] agar PDF us format ki nahi)
    special_info = _run_special_parser(path, dist_city)
    # 2) header se pehchan (e.g. Sales Picture, Area Wise Sales, Habib Medicine,
    #    Muslim Traders), chahe city kuch bhi ho
    if not special_info:
        special_info = _header_detect_parse(path)
    # 3) city special-parser wali ho lekin PDF ka format alag nikla: legacy se pehle
    #    auto-detect chalao, taake legacy ka garbage output na aaye
    if not special_info and dist_city in SPECIAL_PARSERS:
        special_info = _auto_parse(path)
    if special_info:
        info = special_info
    else:
        # 4) purane city-wise parsers (isolated: error aaye to agla step chalega)
        try:
            info = _legacy_parse(path, dist_city)
        except Exception:
            frappe.log_error(
                frappe.get_traceback(), "SSR legacy parser failed: %s" % dist_city
            )
            info = None

    # city list mein na ho ya parser kuch na de to PDF ke format se khud pehchano
    if not info:
        info = _auto_parse(path)
    if not info:
        frappe.throw(
            "City '%s' ki PDF parse nahi hui (koi parser rows nahi nikal saka). "
            "City sahi select karein ya is format ka parser add karna hoga. "
            "Error Log mein 'SSR' wale entries dekhein." % dist_city
        )

    # ignored brands (e.g. MILID) aur header lines (e.g. "Product Name Expiry") hata dein
    info = [
        x for x in info if not _is_ignored_item(x.get("item")) and not _is_header_row(x)
    ]

    # bilkul same repeat rows hata dein (parser/PDF ki wajah se double aane par)
    info = _dedupe_rows(info)

    # Legacy parsers whose "sale" column is the NET sale (return already deducted).
    # JS uses this flag so it does not subtract return a second time from closing stock.
    if dist_city in NET_SALE_LEGACY_CITIES:
        for x in info:
            x["sale_is_net"] = True

    product_list = frappe.db.get_all(
        "Item",
        fields=["item_code", "item_name", "item_type", "item_power", "trade_price"],
        as_list=True,
    )

    for x in info:
        for y in product_list:
            Token_Set_Ratio = fuzz.token_set_ratio(x["item"], y[1])
            if Token_Set_Ratio >= 67:
                x["id"] = y[0]
                x["DB_trade_price"] = y[4]

    for z in info:
        key = "DB_trade_price"
        if key not in z.keys():
            if z:
                for w in product_list:
                    Token_Set_Ratio = fuzz.token_set_ratio(z["item"], w[1])
                    if Token_Set_Ratio >= 60:
                        z["id"] = w[0]
                        z["DB_trade_price"] = w[4]

    for a in info:
        key = "DB_trade_price"
        if key not in a.keys():
            if a:
                for b in product_list:
                    Token_Set_Ratio = fuzz.token_set_ratio(a["item"], b[1] + " " + b[2])
                    if Token_Set_Ratio >= 59:
                        a["id"] = b[0]
                        a["DB_trade_price"] = b[4]

    # add correct item code + spelled name (does not touch prices)
    info = add_item_code_and_name(info)

    # Area Wise Sales (Mandi Bahauddin): PDF mein rate nahi hota, isliye rate Item master se
    price_by_code = {y[0]: y[4] for y in product_list}
    for x in info:
        if x.get("area_sale") and x.get("code"):
            x["id"] = x["code"]
            x["DB_trade_price"] = price_by_code.get(x["code"], x.get("DB_trade_price"))

    # Gujrat / Multan / Thatta / Mingora / DIK / Sahiwal / Okara / Muslim / Mianwali /
    # Timergara: rate PDF ka hi use hota hai (Item master ka rate nahi). Fuzzy matching ne
    # jo DB_trade_price daala ho wo bhi PDF ke rate se badal dein.
    for x in info:
        if not any(x.get(f) for f in _STOCK_FLAGS):
            continue
        if x.get("code"):
            x["id"] = x["code"]
        if x.get("trade_price") not in (None, ""):
            x["DB_trade_price"] = x["trade_price"]
        else:  # PDF mein rate nahi (e.g. Mianwali) -> Item master se
            x["DB_trade_price"] = price_by_code.get(
                x.get("code"), x.get("DB_trade_price")
            )

    return _json_safe_rows(info)


def _json_safe_rows(info):
    """Response JSON-safe rakho: NaN/inf (jo browser mein JSON.parse tor dete hain, aur
    output dikhna band ho jata hai) -> "0", numpy numbers -> Python numbers."""
    out = []
    for r in info:
        clean = {}
        for k, v in r.items():
            if hasattr(v, "item") and not isinstance(
                v, (str, bytes, list, dict, tuple)
            ):
                try:
                    v = v.item()
                except Exception:
                    pass
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                v = "0"
            clean[k] = v
        out.append(clean)
    return out


# ---------------------------------------------------------------------------
# Column pickers. mapping = {output_field: index_in_row}
# ---------------------------------------------------------------------------
def _pick(require_data, mapping):
    return [{field: x[i] for field, i in mapping.items()} for x in require_data]


def filter_data_bannu(d):  # abbotabad, bannu, jhelum, rawalpindi
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 3,
            "purchase": 4,
            "return": 5,
            "sale": 7,
            "bonus": 8,
        },
    )


def filter_data_islamabad(d):  # islamabad, narowal
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 2,
            "purchase": 3,
            "return": 4,
            "sale": 6,
            "bonus": 7,
        },
    )


def filter_data_peshawar(d):  # peshawar, rahim yar khan
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 2,
            "purchase": 3,
            "sale": 6,
            "return": 7,
        },
    )


def filter_data_hyderabad(d):  # hyderabad, sahiwal
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 2,
            "purchase": 3,
            "return": 9,
            "sale": 11,
            "bonus": 12,
        },
    )


def filter_data_larkana(d):  # larkana, sukkur, thatta
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 2,
            "purchase": 3,
            "return": 10,
            "sale": 12,
            "bonus": 13,
            "closing_stock": 15,
        },
    )


def filter_data_chakwal(d):
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 2,
            "purchase": 4,
            "return": 8,
            "sale": 9,
            "bonus": 10,
        },
    )


def filter_data_deraghazi(d):
    return _pick(
        d,
        {
            "item": -1,
            "trade_price": 12,
            "opening_stock": 11,
            "purchase": 10,
            "sale": 8,
            "bonus": 6,
        },
    )


def filter_data_kohat(d):
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 2,
            "purchase": 3,
            "sale": 4,
            "bonus": 5,
        },
    )


def filter_data_mandibahudin(d):
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 2,
            "purchase": 3,
            "sale": 5,
            "bonus": 7,
        },
    )


def filter_data_mirpurkhas(d):
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 2,
            "purchase": 3,
            "return": 5,
            "sale": 9,
            "bonus": 10,
        },
    )


def filter_data_multan(d):
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 2,
            "purchase": 3,
            "sale": 4,
            "bonus": 6,
            "return": 7,
        },
    )


def filter_data_okara(d):  # okara, vehari
    return _pick(
        d,
        {
            "item": -1,
            "trade_price": 12,
            "opening_stock": 11,
            "purchase": 10,
            "sale": 8,
            "bonus": 7,
        },
    )


def filter_data_bahawalnagar(d):  # bahawalnagar, bahawalpur
    return _pick(
        d,
        {
            "item": -1,
            "return": 2,
            "trade_price": 12,
            "opening_stock": 11,
            "purchase": 10,
            "sale": 6,
            "bonus": 7,
        },
    )


def filter_data_dadu(d):  # dadu, jacobabad
    return _pick(
        d,
        {
            "item": -1,
            "trade_price": 11,
            "opening_stock": 10,
            "purchase": 8,
            "return": 6,
            "sale": 5,
            "bonus": 4,
        },
    )


def filter_data_lahore(d):
    return _pick(
        d,
        {
            "item": -1,
            "trade_price": 8,
            "opening_stock": 7,
            "purchase": 6,
            "return": 4,
            "sale": 3,
            "bonus": 1,
        },
    )


def filter_data_jhang(d):  # jhang (old gujranwala indexes, unchanged)
    return _pick(
        d,
        {
            "item": -1,
            "trade_price": 12,
            "opening_stock": 11,
            "purchase": 9,
            "return": 3,
            "sale": 7,
            "bonus": 5,
        },
    )


def filter_data_gujranwala(d):
    """Gujranwala (Sunshine Traders style). Row is reversed, so:
    12=rate 11=opening 10=purchase 9=sale 4=bonus 3=return.
    Full product text (with strength) is rebuilt as 'item_full'."""
    rows = _pick(
        d,
        {
            "item": -1,
            "trade_price": 12,
            "opening_stock": 11,
            "purchase": 10,
            "return": 3,
            "sale": 9,
            "bonus": 4,
        },
    )
    for r, x in zip(rows, d):
        r["item_full"] = " ".join(reversed(x[13:-1])) if len(x) > 14 else r["item"]
    return rows


def filter_data_mardan(d):
    return _pick(
        d,
        {
            "item": -1,
            "trade_price": 18,
            "opening_stock": 17,
            "purchase": 15,
            "return": 9,
            "sale": 7,
            "bonus": 4,
        },
    )


def filter_data_timergara(d):
    return _pick(
        d,
        {
            "item": -1,
            "trade_price": 15,
            "opening_stock": 14,
            "purchase": 13,
            "return": 8,
            "sale": 6,
            "bonus": 5,
        },
    )


def filter_data_bhakkar(d):
    return _pick(
        d,
        {
            "item": -1,
            "opening_stock": 12,
            "purchase": 11,
            "return": 5,
            "sale": 4,
            "bonus": 3,
        },
    )


def filter_data_faisalabad(d):
    return _pick(
        d, {"item": -1, "opening_stock": 15, "purchase": 13, "return": 5, "sale": 4}
    )


def filter_data_gujrat(d):
    return _pick(
        d,
        {
            "item": -1,
            "opening_stock": 9,
            "purchase": 8,
            "return": 2,
            "sale": 5,
            "bonus": 4,
        },
    )


def filter_data_mainwali(d):  # mainwali, sargodha
    return _pick(
        d,
        {
            "item": -1,
            "opening_stock": 7,
            "purchase": 6,
            "return": 5,
            "sale": 3,
            "bonus": 2,
        },
    )


def filter_data_tobateksingh(d):
    return _pick(
        d,
        {
            "item": -1,
            "opening_stock": 8,
            "purchase": 7,
            "return": 3,
            "sale": 2,
            "bonus": 1,
        },
    )


def filter_data_sialkot(d):
    return _pick(
        d,
        {
            "item": -1,
            "opening_stock": 11,
            "purchase": 10,
            "return": 5,
            "sale": 4,
            "bonus": 3,
        },
    )


def filter_data_kasur(d):
    return _pick(
        d, {"item": -1, "opening_stock": 7, "purchase": 6, "return": 3, "sale": 4}
    )


def filter_data_quetta(d):
    return _pick(
        d,
        {
            "item": 0,
            "opening_stock": 1,
            "purchase": 2,
            "return": 7,
            "sale": 8,
            "bonus": 9,
        },
    )


def filter_data_deraismailkhan(d):
    return _pick(
        d,
        {
            "item": 0,
            "trade_price": 1,
            "opening_stock": 2,
            "purchase": 3,
            "sale": 6,
            "bonus": 7,
            "return": 9,
        },
    )


# ===========================================================================
# VALIDATE BUTTON
# ===========================================================================
CHILD_TABLE = "items"  # Sale Stock Detail ka child table fieldname
ITEM_TERRITORY_FIELD = "territory"  # Item doctype ka territory field (Link ya Table)
ITEM_TERRITORY_CHILD_FIELD = (
    "territory"  # agar Item mein territory child table hai to uska field
)


def _sq(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def _num(v):
    s = str(v if v is not None else "").replace(",", "").strip()
    if s in ("", "-"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return None


def _scan_pdf_rows(path):
    """PDF ki raw lines se product rows dhoondta hai (parser se alag),
    taake missing rows pakdi ja sakein."""
    header, rows = "", []
    num_re = re.compile(r"^-?[\d,]*\.?\d+$|^-$")
    with _open_pdf(path) as pdf:
        for i, page in enumerate(pdf.pages):
            text = page.extract_text() or ""
            if i == 0:
                header = text
            for ln in text.split("\n"):
                tok = ln.split()
                if not tok or re.match(r"(total|grand|report|group)", tok[0], re.I):
                    continue
                if sum(1 for t in tok if num_re.match(t)) < 9:
                    continue
                if not any(re.search(r"[A-Za-z]", t) for t in tok):
                    continue
                m = re.search(r"\s-?\d+\.\d+(\s|$)", ln)  # pehla decimal = rate
                head = ln[: m.start()] if m else " ".join(tok[:3])
                if _is_ignored_item(head):
                    continue
                if _is_header_row({"item": head}):
                    continue
                minus = [t for t in tok if re.match(r"^-\d[\d,]*\.?\d*$", t)]
                rows.append({"line": ln.strip(), "key": _sq(head), "minus": minus})
    return header, rows


def _allowed_territories(root_name):
    """Territory + uske children + uske parents."""
    if not root_name or not frappe.db.exists("Territory", root_name):
        return None
    r = frappe.db.get_value("Territory", root_name, ["lft", "rgt"], as_dict=True)
    sub = frappe.get_all(
        "Territory", filters={"lft": [">=", r.lft], "rgt": ["<=", r.rgt]}, pluck="name"
    )
    anc = frappe.get_all(
        "Territory", filters={"lft": ["<=", r.lft], "rgt": [">=", r.rgt]}, pluck="name"
    )
    return set(sub) | set(anc)


def _item_territories(code):
    f = frappe.get_meta("Item").get_field(ITEM_TERRITORY_FIELD)
    if not f:
        return None
    if f.fieldtype in ("Table", "Table MultiSelect"):
        return frappe.get_all(
            f.options,
            filters={"parent": code, "parenttype": "Item"},
            pluck=ITEM_TERRITORY_CHILD_FIELD,
        )
    v = frappe.db.get_value("Item", code, ITEM_TERRITORY_FIELD)
    return [v] if v else []


@frappe.whitelist()
def validate_sale_stock(pdf_file, dist_city, doc_territory=None, rows=None):
    issues = []

    def add(level, typ, row, item, msg):
        issues.append(
            {"level": level, "type": typ, "row": row, "item": item, "message": msg}
        )

    if not (pdf_file and dist_city):
        frappe.throw("PDF aur City zaroori hain")

    # ---- 1. Parse (existing parser, date check skip) ----
    path = _resolve_pdf_path(pdf_file)
    try:
        info = parse_pdf(pdf_file, dist_city, skip_date_check=1)
    except Exception as e:
        add(
            "error",
            "Parse",
            None,
            "",
            "PDF parse nahi hui (city format ghalat ho sakta hai): %s" % e,
        )
        return {"rows_pdf": 0, "rows_parsed": 0, "issues": issues}

    # ---- 2. Missing rows ----
    is_excel = _is_excel_file(path)
    # Area Wise Sales / Mianwali Sales Picture / Karachi format mein 9+ numbers wali rows
    # ka scan lagu nahi (rows alag shakal ki hain)
    header, raw = (
        ("", [])
        if (
            is_excel
            or any(
                x.get("area_sale")
                or x.get("mianwali_stock")
                or x.get("karachi_stock")
                or x.get("kohat_stock")
                for x in info
            )
        )
        else _scan_pdf_rows(path)
    )
    parsed_keys = [_sq(x.get("item")) for x in info]
    for r in raw:
        k = r["key"]
        if k and not any(p and (p in k or k in p) for p in parsed_keys):
            add(
                "error",
                "Missing row",
                None,
                r["line"][:70],
                "PDF mein ye row hai lekin parse nahi hui",
            )
    if not is_excel and raw and len(raw) != len(info):
        add(
            "warning",
            "Row count",
            None,
            "",
            "PDF mein %s product rows nazar aayin, parse hui %s"
            % (len(raw), len(info)),
        )

    # ---- 3. Territory tree ----
    allowed = _allowed_territories(doc_territory or dist_city)
    # agar Territory tree ya Item ka territory field maujood na ho to ye check chup-chap skip hota hai

    # ---- 4. Row-by-row checks ----
    seen = {}
    for idx, x in enumerate(info, start=1):
        pdf_item = x.get("item")
        code = x.get("code")
        label = x.get("item_name") or pdf_item

        vals = {}
        for f in (
            "trade_price",
            "opening_stock",
            "purchase",
            "return",
            "sale",
            "bonus",
        ):
            if f in x:
                n = _num(x[f])
                if n is None:
                    add(
                        "error",
                        "Bad value",
                        idx,
                        label,
                        "%s ki value number nahi hai: '%s'" % (f, x[f]),
                    )
                    n = 0.0
                vals[f] = n
                if n < 0 and f == "trade_price":
                    add(
                        "error",
                        "Negative",
                        idx,
                        label,
                        "trade price negative hai (%s)" % n,
                    )

        # product missing / inactive
        if not code:
            add(
                "error",
                "Product missing",
                idx,
                pdf_item,
                "Item master mein match nahi hua (ya form/strength unclear)",
            )
        else:
            it = frappe.db.get_value(
                "Item", code, ["disabled", "trade_price", "item_name"], as_dict=True
            )
            if not it:
                add(
                    "error",
                    "Product missing",
                    idx,
                    label,
                    "Code %s Item master mein nahi hai" % code,
                )
            else:
                if it.disabled:
                    add(
                        "error",
                        "Inactive product",
                        idx,
                        label,
                        "Item %s disabled/inactive hai" % code,
                    )
                if allowed is not None:
                    terrs = _item_territories(code)
                    if not terrs:
                        pass
                    elif not (set(terrs) & allowed):
                        add(
                            "error",
                            "Territory",
                            idx,
                            label,
                            "Item territory %s hai, jabke PDF city '%s' ke tree mein nahi aati"
                            % (", ".join(terrs), dist_city),
                        )

            rate = round(vals["trade_price"], 2) if "trade_price" in vals else None
            dkey = (code, rate)
            if dkey in seen:
                add(
                    "error",
                    "Duplicate",
                    idx,
                    label,
                    "Same product aur same rate (%s) row %s par bhi aa chuka hai"
                    % (rate, seen[dkey]),
                )
            seen[dkey] = idx

        # sale / stock sanity
        # sale / stock sanity
        op, pu = vals.get("opening_stock", 0), vals.get("purchase", 0)
        # sa, bo = vals.get("sale", 0), vals.get("bonus", 0)
        sa, bo = vals.get("sale", 0), vals.get("bonus", 0)
        if x.get("peshawar_stock"):
            bo = 0  # ye opening bonus hai, sale bonus nahi

        # net sale mein return pehle hi minus ho chuka hota hai, dobara add nahi karna
        ret = 0 if x.get("sale_is_net") else vals.get("return", 0)
        # maujood stock = opening + purchase + return (+ purchase bonus + transfer IN-OUT)
        avail = (
            op
            + pu
            + ret
            + (_num(x.get("purchase_bonus")) or 0)
            + (_num(x.get("transfer_net")) or 0)
        )
        avail += _num(x.get("adjustment")) or 0
        # Area Wise Sales mein opening/purchase PDF mein nahi hote, isliye stock check skip
        if sa + bo > avail + 0.5 and not x.get("area_sale"):
            add(
                "error",
                "Sale entry",
                idx,
                label,
                "Sale(%s)+Bonus(%s) maujood stock (%s = Opening %s + Purchase %s + Return %s + bonus/transfer) se zyada hai"
                % (sa, bo, avail, op, pu, ret),
            )
        if any(x.get(f) for f in _STOCK_FLAGS):
            tot = _num(x["total"]) if x.get("total") is not None else None
            pb = (_num(x.get("purchase_bonus")) or 0) + (
                _num(x.get("transfer_net")) or 0
            )
            if tot is not None and abs(op + pu + pb - tot) > 0.5:
                add(
                    "warning",
                    "Total",
                    idx,
                    label,
                    "Open(%s)+Purchase(%s) PDF ke Total(%s) se match nahi karta"
                    % (op, pu, tot),
                )
            bal = _num(x.get("balance"))
            ret = 0 if x.get("sale_is_net") else vals.get("return", 0)
            exp_bal = op + pu + pb - sa - bo + ret
            exp_bal += _num(x.get("adjustment")) or 0
            if bal is not None and abs(exp_bal - bal) > 0.5:
                add(
                    "warning",
                    "Balance",
                    idx,
                    label,
                    "Open+Purchase-Sale-Bonus+Return = %s, PDF Balance = %s"
                    % (exp_bal, bal),
                )
        if bo > sa and bo > 0:
            add(
                "warning",
                "Bonus",
                idx,
                label,
                "Bonus (%s) sale (%s) se zyada hai" % (bo, sa),
            )

    if info and all(_num(x.get("sale")) == 0 for x in info):
        add("warning", "Sale entry", None, "", "Saari rows mein sale 0 hai")

    # ---- 5. Form ki child table vs PDF ----
    table_rows = json.loads(rows) if isinstance(rows, str) and rows else (rows or [])
    if table_rows:
        use_rate = bool(info) and all("trade_price" in r for r in info)

        def key(r):
            k = r.get("code") or _sq(r.get("product_name") or r.get("item"))
            if use_rate:
                k = (k, round(_num(r.get("trade_price")) or 0, 2))
            return k

        tbl = {key(r): r for r in table_rows}
        pdf_map = {key(r): r for r in info}
        if len(table_rows) != len(info):
            add(
                "error",
                "Row count",
                None,
                "",
                "Table mein %s rows hain, PDF se %s nikli"
                % (len(table_rows), len(info)),
            )
        for k, r in pdf_map.items():
            if k not in tbl:
                add(
                    "error",
                    "Missing row",
                    None,
                    r.get("item_name") or r.get("item"),
                    "PDF mein hai, table mein nahi",
                )
                continue
            for f in (
                "opening_stock",
                "purchase",
                "return",
                "sale",
                "bonus",
                "tin",
                "tout",
            ):
                a, b = _num(r.get(f)), _num(tbl[k].get(f))
                if (
                    a is not None
                    and b is not None
                    and f in tbl[k]
                    and abs(a - b) > 0.001
                ):
                    add(
                        "error",
                        "Sale entry" if f == "sale" else "Mismatch",
                        None,
                        r.get("item_name") or r.get("item"),
                        "%s: PDF=%s, table=%s" % (f, a, b),
                    )
        for k, r in tbl.items():
            if k not in pdf_map:
                add(
                    "warning",
                    "Extra row",
                    None,
                    r.get("product_name") or r.get("item"),
                    "Table mein hai, PDF mein nahi",
                )

    return {
        "rows_pdf": len(info) if (is_excel or not raw) else len(raw),
        "rows_parsed": len(info),
        "issues": issues,
    }


@frappe.whitelist()
def debug_pdf_text(pdf_file, max_lines=80):
    """Naye format ka parser likhwane ke liye: PDF ki lines (jaise parser ko nazar aati hain)
    return karta hai. Bench console se:
      frappe.call / bench execute ...sale_stock_detail.debug_pdf_text --args '["/private/files/x.pdf"]'
    """
    path = _resolve_pdf_path(pdf_file)
    out = {"lines": [], "tables_page1": 0}
    with _open_pdf(path) as pdf:
        out["pages"] = len(pdf.pages)
        if pdf.pages:
            out["lines"] = _page_lines(pdf.pages[0])[: int(max_lines)]
            out["tables_page1"] = len(pdf.pages[0].extract_tables() or [])
    return out


@frappe.whitelist()
def debug_parse_rows(pdf_file, dist_city):

    rows = parse_pdf(pdf_file, dist_city, skip_date_check=1)
    out = {"parser_version": PARSER_VERSION, "rows": []}
    for r in rows:
        code = r.get("code")
        it = (
            frappe.db.get_value(
                "Item",
                code,
                ["name", "item_name", "disabled", "trade_price"],
                as_dict=True,
            )
            if code
            else None
        )
        out["rows"].append(
            {
                "pdf_item": r.get("item"),
                "sale": r.get("sale"),
                "code": code,
                "id": r.get("id"),
                "DB_trade_price": r.get("DB_trade_price"),
                "in_item_master": bool(it),
                "disabled": it.disabled if it else None,
                "master_name": it.item_name if it else None,
            }
        )
    return out


# ===========================================================================
# PESHAWAR parser  (v2: bonus alag, sirf qty ka hisaab)
# Row: <code> <name...> <rate> + values:
#    0 opening,          1 bonus
#    2 purchase,         3 bonus
#    4 purchase return,  5 bonus
#    6 total,            7 bonus
#    8 sale,             9 bonus
#   10 sales return,    11 bonus
#   12 net sale,        13 bonus
#   14 sale value,      15, 16 adjustment
#   17 closing,         18 closing bonus, ...
# Table ka closing sirf QTY se banta hai (PDF ka Balance), bonus is mein shamil nahi.
#   purchase = purchase - purchase return
#   sale     = net sale (sale - sales return)
#   closing  = opening + purchase - sale
# ===========================================================================
def _parse_peshawar(path):
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                # table ki border / dotted lines ke characters hata do
                tok = [
                    t
                    for t in ln.replace("|", " ").replace("\u00a6", " ").split()
                    if not re.match(r"^[.:_\u2026\u00b7]+$", t)
                ]
                if len(tok) < 20 or not re.match(r"^\d{4,}$", tok[0]):
                    continue
                ri = next(
                    (i for i in range(2, len(tok)) if _G_RATE_RE.match(tok[i])), None
                )
                if ri is None:
                    continue
                vals = tok[ri + 1 :]
                if len(vals) < 19 or not all(_G_NUM_RE.match(t) for t in vals):
                    continue
                n = [_num(t) or 0 for t in vals]
                # format check: net sale = sale - sales return
                if abs(n[8] - n[10] - n[12]) > 0.5:
                    continue
                name = " ".join(tok[1:ri]).strip()
                if not name or _is_ignored_item(name):
                    continue
                rows.append(
                    {
                        "item": name,
                        "item_full": name,
                        "pdf_code": tok[0],
                        "trade_price": tok[ri].replace(",", ""),
                        "opening_stock": _fmt_num(n[0]),
                        "purchase": _fmt_num(n[2]),  # poori purchase
                        "purchase_bonus": "0",
                        "total": _fmt_num(n[6]),
                        "sale": _fmt_num(n[8]),  # poori sale
                        "total_sale": _fmt_num(n[12]),  # sale - sales return
                        # bonus 0: warna form closing se bonus bhi minus kar deta hai
                        "bonus": _fmt_num(n[18]),  # closing (bacha hua) bonus
                        "return": _fmt_num(n[10]),  # sales return
                        "purchase_return": _fmt_num(n[4]),
                        "balance": _fmt_num(n[17]),
                        "closing_stock": _fmt_num(n[17]),
                        # PDF ka bonus (sirf record ke liye)
                        "adjustment": _fmt_num(n[15]),
                        "pdf_sale_bonus": _fmt_num(n[13]),
                        "pdf_closing_bonus": _fmt_num(n[18]),
                        "peshawar_stock": True,
                    }
                )
    return rows


SPECIAL_PARSERS["Peshawar"] = _parse_peshawar
_STOCK_FLAGS = _STOCK_FLAGS + ("peshawar_stock",)


# ===========================================================================
# MARDAN parser  (Kamal Medicines 'SALES & STOCK REPORT')
# Row: <code> <name...> <T.P.> + 18 values:
#   0 open qty, 1 value, 2 purchase, 3 purchase bon, 4 value, 5 B.C/S.In,
#   6 sale, 7 sale bon, 8 sale return, 9 return bon, 10 net sale, 11 net bon,
#   12 net value, 13 P.R (purchase return), 14 transfer out, 15 transfer in,
#   16 closing qty, 17 closing value
# Closing = Open + Purchase - P.R - Net Sale - Net Bonus (+ pur. bonus, transfer)
# ===========================================================================
def _parse_mardan(path):
    rows = []
    with _open_pdf(path) as pdf:
        for page in pdf.pages:
            for ln in _page_lines(page):
                tok = ln.split()
                if len(tok) < 21 or not re.match(r"^\d+$", tok[0]):
                    continue
                rate, vals = tok[-19], tok[-18:]
                if not re.match(r"^\d[\d,]*\.\d{2,4}$", rate):
                    continue
                if not all(_G_NUM_RE.match(t) for t in vals):
                    continue
                n = [_num(t) or 0 for t in vals]
                if abs(n[6] - n[8] - n[10]) > 0.5:
                    continue
                name = " ".join(tok[1:-19]).strip()
                if not name or _is_ignored_item(name):
                    continue
                tin, tout = n[15] + n[5], n[14]
                rows.append(
                    {
                        "item": name,
                        "item_full": name.replace("SAVLOX", "SAVELOX"),
                        "pdf_code": tok[0],
                        "trade_price": rate.replace(",", ""),
                        "opening_stock": _fmt_num(n[0]),
                        "purchase": _fmt_num(n[2]),
                        "purchase_return": _fmt_num(n[13]),
                        "total": _fmt_num(n[0] + n[2] - n[13] + tin - tout),
                        "sale": _fmt_num(n[6]),
                        "return": _fmt_num(n[8]),
                        "total_sale": _fmt_num(n[10]),
                        "bonus": _fmt_num(n[11]),
                        "adjustment": _fmt_num(n[3]),  # purchase bonus
                        "tin": _fmt_num(tin),
                        "tout": _fmt_num(tout),
                        "transfer_net": _fmt_num(tin - tout),
                        "balance": _fmt_num(n[16]),
                        "closing_stock": _fmt_num(n[16]),
                        "mardan_stock": True,
                    }
                )
    return rows


SPECIAL_PARSERS["Mardan"] = _parse_mardan
_STOCK_FLAGS = _STOCK_FLAGS + ("mardan_stock",)
