"""
loaniq_benchmark_store.py - the EDITABLE lending benchmark behind Market Watch (no Streamlit import).

The numbers live in one Excel file, `loaniq_benchmarks.xlsx`, that the owner can open and edit:

  Meta              as-of date, RBI repo rate, disclaimer
  Lenders           one row per lender per product: ROI min/max, LTV, processing fee, foreclosure, part-payment, tenure,
                    as-of date, source link, confidence (verified / likely / unverified), notes
  Product_Benchmarks  the four product-level numbers the eligibility calculators use. A BLANK ROI cell means
                    "calculate it from the Lenders sheet" (median of the verified / likely rows); a typed number overrides it
  FOIR_Norms        FOIR by income slab, Bank vs NBFC (feeds the calculators)
  FOIR_Evidence     what lenders actually publish (information only)
  RBI_Rules         repo rate, prepayment, LTV, KFS and other rules with dates and sources

Rules this module keeps:
  * a bad cell never crashes the app: it is dropped and listed in `warnings`
  * nothing is invented: a blank stays blank and is shown as "n/a"
  * only http(s) links are kept as sources (no javascript: or file: links)
"""
from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import pandas as pd

WORKBOOK_NAME = "loaniq_benchmarks.xlsx"
PDF_NAME = "loaniq_quarterly_bank_nbfc_benchmarks.pdf"
STALE_AFTER_DAYS = 90

PRODUCTS = ["HL_PURCHASE", "HL_CONSTRUCTION", "LAP", "PL", "UBL"]
PRODUCT_LABEL = {
    "HL_PURCHASE": "Home loan - purchase",
    "HL_CONSTRUCTION": "Home loan - construction",
    "LAP": "Loan against property",
    "PL": "Personal loan",
    "UBL": "Business loan (unsecured)",
}
APP_PRODUCT = {"HL_PURCHASE": "Home Loan", "LAP": "LAP", "PL": "Personal Loan", "UBL": "Business Loan"}
LEGACY_PRODUCT = {"HL_PURCHASE": "HL", "LAP": "LAP", "PL": "PL", "UBL": "UBL"}
CONFIDENCE = ("verified", "likely", "unverified")

LENDER_COLS = [
    "product", "lender_type", "lender", "roi_min_pct", "roi_max_pct", "ltv_max_pct", "pf_min", "pf_max", "pf_note",
    "foreclosure_floating_individual", "foreclosure_other", "part_payment_rule", "max_tenure_yrs", "min_loan_inr",
    "max_loan_inr", "as_of_date", "source_url", "confidence", "notes",
]
NUM_RANGES = {            # column -> (low, high); anything outside is dropped with a warning
    "roi_min_pct": (1.0, 60.0), "roi_max_pct": (1.0, 60.0), "ltv_max_pct": (1.0, 100.0), "pf_min": (0.0, 15.0),
    "pf_max": (0.0, 15.0), "max_tenure_yrs": (0.5, 40.0), "min_loan_inr": (0.0, 1e11), "max_loan_inr": (0.0, 1e11),
}
# Sensible bounds for each typed override. A typed value outside them is ignored (with a warning) and the derived / shipped number is used.
# ROI 1-60 catches a percent-formatted cell (Excel's 8.35% is stored as 0.0835); a 0 tenure or FOIR would otherwise zero every offer.
PRODUCT_BENCH_RANGES = {
    "roi_min_benchmark_pct": (1.0, 60.0), "roi_max_benchmark_pct": (1.0, 60.0), "foir_benchmark_pct": (10.0, 90.0),
    "ltv_benchmark_pct": (0.0, 100.0), "max_tenure_benchmark_yrs": (1.0, 40.0),
}
PRODUCT_BENCH_COLS = ["product", "roi_min_benchmark_pct", "roi_max_benchmark_pct", "foir_benchmark_pct", "ltv_benchmark_pct",
                      "max_tenure_benchmark_yrs", "note"]
FOIR_NORM_COLS = ["borrower_category", "slab", "product", "bank_foir_pct", "nbfc_foir_pct", "note"]
FOIR_EVIDENCE_COLS = ["category", "segment", "product", "lender_type", "foir_min_pct", "foir_max_pct", "income_recognised_pct",
                      "basis", "source_url", "confidence", "notes"]
RULE_COLS = ["key", "value", "as_of_date", "source_url", "confidence", "notes"]
META_COLS = ["key", "value"]

# Same numbers the app shipped with, used only when the workbook gives nothing usable.
DEFAULT_PRODUCT_BENCH = {
    "Home Loan": {"roi_min_benchmark_pct": 8.35, "roi_max_benchmark_pct": 9.60, "foir_benchmark_pct": 65, "ltv_benchmark_pct": 80, "max_tenure_benchmark_yrs": 30},
    "LAP": {"roi_min_benchmark_pct": 10.15, "roi_max_benchmark_pct": 11.75, "foir_benchmark_pct": 60, "ltv_benchmark_pct": 65, "max_tenure_benchmark_yrs": 20},
    "Personal Loan": {"roi_min_benchmark_pct": 11.50, "roi_max_benchmark_pct": 16.50, "foir_benchmark_pct": 55, "ltv_benchmark_pct": 0, "max_tenure_benchmark_yrs": 5},
    "Business Loan": {"roi_min_benchmark_pct": 14.50, "roi_max_benchmark_pct": 18.50, "foir_benchmark_pct": 55, "ltv_benchmark_pct": 0, "max_tenure_benchmark_yrs": 5},
}
MIN_LENDERS_FOR_AUTO = 3


class BenchmarkError(Exception):
    """The workbook cannot be used at all (missing / unreadable / no Lenders sheet)."""


@dataclass
class Benchmarks:
    path: str
    mtime: float
    meta: dict
    lenders: pd.DataFrame
    products: pd.DataFrame
    foir_norms: pd.DataFrame
    foir_evidence: pd.DataFrame
    rules: pd.DataFrame
    warnings: list = field(default_factory=list)

    @property
    def as_of(self) -> date | None:
        return _parse_date(self.meta.get("as_of_date"))

    @property
    def repo_rate_pct(self) -> float:
        v = _to_float(self.meta.get("repo_rate_pct"))
        return v if v is not None and 0 < v < 25 else 5.50

    @property
    def label(self) -> str:
        d = self.as_of
        return f"Benchmark as of {d.day} {d:%b %Y}" if d else "Benchmark (date not set)"


# ---------------------------------------------------------------- small helpers

def _to_float(v) -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if not s or s.lower() in ("nan", "none", "n/a", "na", "-", "nil"):
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _clean_text(v, limit: int = 4000) -> str:
    s = "" if v is None else str(v)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s).strip()
    return "" if s.lower() == "nan" else s[:limit]


def _parse_date(v) -> date | None:
    s = _clean_text(v)[:10]
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def safe_url(v) -> str:
    """Only plain http(s) links survive; everything else (javascript:, file:, data:) becomes empty."""
    s = _clean_text(v, 500)
    return s if re.match(r"^https?://[^\s<>\"']+$", s, re.IGNORECASE) else ""


def find_workbook(*dirs) -> Path | None:
    for d in dirs:
        if not d:
            continue
        p = Path(d) / WORKBOOK_NAME
        if p.is_file():
            return p
    return None


# ---------------------------------------------------------------- reading + validating

def _sheet(raw: dict, name: str, cols: list[str], warns: list, required: bool = False) -> pd.DataFrame:
    df = raw.get(name)
    if df is None:
        if required:
            raise BenchmarkError(f"The workbook has no '{name}' sheet.")
        warns.append(f"Sheet '{name}' is missing; defaults are used for it.")
        return pd.DataFrame(columns=cols)
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    missing = [c for c in cols if c not in df.columns]
    if missing:
        if required:
            raise BenchmarkError(f"Sheet '{name}' is missing columns: {', '.join(missing)}")
        warns.append(f"Sheet '{name}' is missing columns {', '.join(missing)}; they are treated as blank.")
        for c in missing:
            df[c] = ""
    return df[cols]


def _clean_lenders(df: pd.DataFrame, warns: list, ref: date | None) -> pd.DataFrame:
    rows = []
    for idx, r in df.iterrows():
        xl_row = int(idx) + 2
        prod = _clean_text(r["product"]).upper().replace(" ", "_")
        lender = _clean_text(r["lender"], 80)
        if not prod and not lender:
            continue                                    # blank line
        if prod not in PRODUCTS:
            warns.append(f"Lenders row {xl_row}: product '{prod or '(blank)'}' is not one of {', '.join(PRODUCTS)}; row skipped.")
            continue
        if not lender:
            warns.append(f"Lenders row {xl_row}: lender name is blank; row skipped.")
            continue
        ltype_raw = _clean_text(r["lender_type"]).lower()
        ltype = "Bank" if ltype_raw.startswith("bank") else ("NBFC" if ltype_raw.startswith(("nbfc", "hfc", "housing", "non")) else "")
        if not ltype:
            warns.append(f"Lenders row {xl_row} ({lender}): lender_type must be Bank or NBFC; row skipped.")
            continue
        out = {"product": prod, "lender_type": ltype, "lender": lender}
        for col, (lo, hi) in NUM_RANGES.items():
            raw_v = _clean_text(r[col])
            f = _to_float(raw_v)
            if f is None:
                if raw_v and raw_v.lower() not in ("nan", "none", "n/a", "na", "-"):
                    warns.append(f"Lenders row {xl_row} ({lender}): {col} '{raw_v[:20]}' is not a number; left blank.")
                out[col] = float("nan")
            elif not (lo <= f <= hi):
                warns.append(f"Lenders row {xl_row} ({lender}): {col} {f:g} is outside {lo:g}-{hi:g}; left blank.")
                out[col] = float("nan")
            else:
                out[col] = f
        if not math.isnan(out["roi_min_pct"]) and not math.isnan(out["roi_max_pct"]) and out["roi_max_pct"] < out["roi_min_pct"]:
            warns.append(f"Lenders row {xl_row} ({lender}): roi_max is below roi_min; roi_max left blank.")
            out["roi_max_pct"] = float("nan")
        for col in ("pf_note", "foreclosure_floating_individual", "foreclosure_other", "part_payment_rule", "notes"):
            out[col] = _clean_text(r[col])
        out["source_url"] = safe_url(r["source_url"])
        conf = _clean_text(r["confidence"]).lower()
        if conf not in CONFIDENCE:
            if conf:
                warns.append(f"Lenders row {xl_row} ({lender}): confidence '{conf[:20]}' is not verified / likely / unverified; treated as unverified.")
            conf = "unverified"
        out["confidence"] = conf
        d = _parse_date(r["as_of_date"])
        out["as_of_date"] = d.isoformat() if d else _clean_text(r["as_of_date"], 20)
        out["stale"] = bool(d and ref and (ref - d).days > STALE_AFTER_DAYS)
        rows.append(out)
    cols = LENDER_COLS + ["stale"]
    return pd.DataFrame(rows, columns=cols)


def _clean_products(df: pd.DataFrame, warns: list) -> pd.DataFrame:
    rows = []
    for idx, r in df.iterrows():
        name = _clean_text(r["product"])
        key = next((k for k in DEFAULT_PRODUCT_BENCH if k.lower() == name.lower()), None)
        if key is None:
            if name:
                warns.append(f"Product_Benchmarks row {int(idx) + 2}: '{name[:30]}' is not Home Loan / LAP / Personal Loan / Business Loan; skipped.")
            continue
        row = {"product": key, "note": _clean_text(r["note"], 600)}
        for col in PRODUCT_BENCH_COLS[1:-1]:
            raw_v = _clean_text(r[col])
            f = _to_float(raw_v)
            if raw_v and f is None:
                warns.append(f"Product_Benchmarks {key}: {col} '{raw_v[:20]}' is not a number; auto/default used.")
            lo, hi = PRODUCT_BENCH_RANGES[col]
            if f is not None and not (lo <= f <= hi):
                hint = " (a percent-formatted cell? type 8.35, not 8.35%)" if col.startswith("roi_") and 0 < f < 1 else ""
                warns.append(f"Product_Benchmarks {key}: {col} {f:g} is outside {lo:g}-{hi:g}{hint}; auto/default used.")
                f = None
            row[col] = f
        if row["roi_min_benchmark_pct"] is not None and row["roi_max_benchmark_pct"] is not None \
                and row["roi_max_benchmark_pct"] < row["roi_min_benchmark_pct"]:
            warns.append(f"Product_Benchmarks {key}: roi_max_benchmark_pct is below roi_min_benchmark_pct; both ignored (auto/default used).")
            row["roi_min_benchmark_pct"] = row["roi_max_benchmark_pct"] = None
        rows.append(row)
    return pd.DataFrame(rows, columns=PRODUCT_BENCH_COLS)


def _clean_foir_norms(df: pd.DataFrame, warns: list) -> pd.DataFrame:
    rows = []
    for idx, r in df.iterrows():
        cat, slab, prod = _clean_text(r["borrower_category"]), _clean_text(r["slab"]), _clean_text(r["product"])
        if not (cat and slab and prod):
            continue
        b, n = _to_float(r["bank_foir_pct"]), _to_float(r["nbfc_foir_pct"])
        if b is None or n is None or not (10 <= b <= 90) or not (10 <= n <= 90):
            warns.append(f"FOIR_Norms row {int(idx) + 2} ({cat} {slab} {prod}): bank/NBFC FOIR must be 10-90; row skipped.")
            continue
        rows.append({"borrower_category": cat, "slab": slab, "product": prod, "bank_foir_pct": b, "nbfc_foir_pct": n,
                     "note": _clean_text(r["note"], 400)})
    return pd.DataFrame(rows, columns=FOIR_NORM_COLS)


def read_workbook(path) -> Benchmarks:
    """Read + validate the benchmark workbook. Raises BenchmarkError only when nothing usable can be built."""
    p = Path(path)
    if not p.is_file():
        raise BenchmarkError(f"Benchmark workbook not found: {p.name}")
    try:
        raw = pd.read_excel(p, sheet_name=None, dtype=str, keep_default_na=False, engine="openpyxl")
    except Exception as exc:                                    # corrupt zip, wrong format, locked file ...
        raise BenchmarkError(f"The benchmark workbook could not be opened ({type(exc).__name__}).") from exc
    warns: list[str] = []

    meta_df = _sheet(raw, "Meta", META_COLS, warns)
    meta = {_clean_text(k): _clean_text(v, 1500) for k, v in zip(meta_df["key"], meta_df["value"]) if _clean_text(k)}
    as_of = _parse_date(meta.get("as_of_date"))
    if as_of is None:
        warns.append("Meta: as_of_date is missing or not a date (use YYYY-MM-DD).")
    repo = _to_float(meta.get("repo_rate_pct"))
    if repo is None or not (0 < repo < 25):
        warns.append("Meta: repo_rate_pct is missing or not a number; 5.50 is used.")

    lenders = _clean_lenders(_sheet(raw, "Lenders", LENDER_COLS, warns, required=True), warns, as_of)
    if lenders.empty:
        raise BenchmarkError("The Lenders sheet has no usable rows.")
    products = _clean_products(_sheet(raw, "Product_Benchmarks", PRODUCT_BENCH_COLS, warns), warns)
    foir_norms = _clean_foir_norms(_sheet(raw, "FOIR_Norms", FOIR_NORM_COLS, warns), warns)
    ev = _sheet(raw, "FOIR_Evidence", FOIR_EVIDENCE_COLS, warns)
    ev["source_url"] = ev["source_url"].map(safe_url)
    rules = _sheet(raw, "RBI_Rules", RULE_COLS, warns)
    rules["source_url"] = rules["source_url"].map(safe_url)
    return Benchmarks(str(p), p.stat().st_mtime, meta, lenders, products, foir_norms,
                      ev.reset_index(drop=True), rules.reset_index(drop=True), warns)


# ---------------------------------------------------------------- derived numbers

def _trusted(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["confidence"].isin(["verified", "likely"])]


def product_benchmarks(bm: Benchmarks) -> dict:
    """The four product-level rows the eligibility maths uses. Typed override > median of trusted lenders > shipped default."""
    out: dict[str, dict] = {}
    inv = {v: k for k, v in APP_PRODUCT.items()}
    for app_name, dflt in DEFAULT_PRODUCT_BENCH.items():
        row = dict(dflt)
        manual = bm.products[bm.products["product"] == app_name]
        man = manual.iloc[0].to_dict() if not manual.empty else {}
        sub = _trusted(bm.lenders[bm.lenders["product"] == inv[app_name]])
        basis = {}
        for col, src in (("roi_min_benchmark_pct", "roi_min_pct"), ("roi_max_benchmark_pct", "roi_max_pct")):
            typed = man.get(col)
            vals = sub[src].dropna().tolist()
            if typed is not None and not (isinstance(typed, float) and math.isnan(typed)):
                row[col], basis[col] = float(typed), "typed in Product_Benchmarks"
            elif len(vals) >= MIN_LENDERS_FOR_AUTO:
                row[col], basis[col] = round(float(statistics.median(vals)), 2), f"median of {len(vals)} lenders"
            else:
                basis[col] = "shipped default (too few lender rows)"
        if row["roi_max_benchmark_pct"] < row["roi_min_benchmark_pct"]:
            row["roi_max_benchmark_pct"] = row["roi_min_benchmark_pct"]
        for col in ("foir_benchmark_pct", "ltv_benchmark_pct", "max_tenure_benchmark_yrs"):
            typed = man.get(col)
            if typed is not None and not (isinstance(typed, float) and math.isnan(typed)):
                row[col], basis[col] = (int(typed) if float(typed).is_integer() else float(typed)), "typed in Product_Benchmarks"
            else:
                basis[col] = "shipped default"
        row["basis"] = basis
        row["lenders_counted"] = int(len(sub))
        out[app_name] = row
    return out


def legacy_frames(bm: Benchmarks) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(lenders_df, foir_df) in the column layout pdf_market_watch_engine and the two calculators already read."""
    pb = product_benchmarks(bm)
    rows = []
    for _, r in bm.lenders.iterrows():
        if r["product"] not in LEGACY_PRODUCT:
            continue                                            # construction rows are shown in Market Watch only
        cap = float(pb[APP_PRODUCT[r["product"]]]["max_tenure_benchmark_yrs"])
        tenure = r["max_tenure_yrs"]
        tenure = cap if pd.isna(tenure) else min(float(tenure), cap)     # calculators never exceed the owner's product tenure cap
        fc = r["foreclosure_floating_individual"] or "n/a"
        pp = r["part_payment_rule"] or "n/a"
        rows.append({
            "product": LEGACY_PRODUCT[r["product"]], "lender_type": r["lender_type"], "lender_name": r["lender"],
            "roi_start_pct": r["roi_min_pct"], "roi_end_pct": r["roi_max_pct"], "max_tenure_yrs": float(tenure),
            "ltv_max_pct": r["ltv_max_pct"], "pf_notes": (r["pf_note"] or "n/a")[:160],
            "charges_notes": f"Foreclosure (floating, individual): {fc[:90]} | Part-payment: {pp[:90]}",
            "confidence": r["confidence"], "as_of_date": r["as_of_date"], "source_url": r["source_url"],
        })
    lenders_df = pd.DataFrame(rows)
    foir_rows = [{"borrower_category": r["borrower_category"], "slab": r["slab"], "product": r["product"],
                  "bank_foir": r["bank_foir_pct"] / 100.0, "nbfc_foir": r["nbfc_foir_pct"] / 100.0}
                 for _, r in bm.foir_norms.iterrows()]
    return lenders_df, pd.DataFrame(foir_rows, columns=["borrower_category", "slab", "product", "bank_foir", "nbfc_foir"])


RULE_GROUPS = [
    ("Repo rate and policy", ("repo_", "sdf_", "msf_", "bank_rate", "policy_", "last_mpc", "next_mpc", "cpi_", "gdp_")),
    ("Prepayment and foreclosure (RBI)", ("prepayment_",)),
    ("Loan-to-value (LTV) rules", ("hl_ltv", "lap_ltv", "unsecured_loan_ltv", "gold_")),
    ("Disclosure and charges", ("kfs_", "gst_", "processing_fee")),
    ("Risk weights", ("rw_",)),
    ("Bank rate linkage", ("eblr_", "rllr_", "mclr_", "sbi_", "bob_", "hl_rate_from", "icici_hl")),
]


def rules_grouped(bm: Benchmarks) -> list[tuple[str, pd.DataFrame]]:
    used = set()
    groups = []
    for title, prefixes in RULE_GROUPS:
        mask = bm.rules["key"].astype(str).str.startswith(prefixes)
        sub = bm.rules[mask & ~bm.rules.index.isin(used)]
        used.update(sub.index)
        if not sub.empty:
            groups.append((title, sub))
    rest = bm.rules[~bm.rules.index.isin(used)]
    if not rest.empty:
        groups.append(("Other", rest))
    return groups


def fmt_range(lo, hi, suffix: str = "%") -> str:
    a = None if pd.isna(lo) else float(lo)
    b = None if pd.isna(hi) else float(hi)
    if a is None and b is None:
        return "n/a"
    if a is None:
        return f"up to {b:.2f}{suffix}"
    if b is None or abs(a - b) < 1e-9:
        return f"{a:.2f}{suffix}"
    return f"{a:.2f}-{b:.2f}{suffix}"


def compact_rule(text: str, n: int = 110) -> str:
    """Display-only shortening: the long RBI boilerplate that most rows share becomes one short phrase (the cell itself is unchanged)."""
    t = re.sub(r"\s+", " ", _text_or_empty(text)).strip()
    if t.lower().startswith("no charge on part or full prepayment (rbi"):
        return "Nil (RBI rule for floating loans to individuals); minimum amount / frequency not published"
    return short(t, n)


def _text_or_empty(v) -> str:
    """Blank cells arrive as NaN/None; they must read as empty text, never as the word 'nan'."""
    if v is None:
        return ""
    try:
        if pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return str(v)


def short(text: str, n: int = 110) -> str:
    s = re.sub(r"\s+", " ", _text_or_empty(text)).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "..."


# ---------------------------------------------------------------- writing

def write_workbook(path, *, meta: dict, lenders: pd.DataFrame, products: pd.DataFrame, foir_norms: pd.DataFrame,
                   foir_evidence: pd.DataFrame, rules: pd.DataFrame) -> None:
    """Write the editable workbook with headers, dropdowns, widths and a plain-English README sheet."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="012D5D")
    head_font = Font(bold=True, color="FFFFFF")

    def add(title, df: pd.DataFrame, widths: dict, wrap: set = frozenset()):
        ws = wb.create_sheet(title)
        ws.append(list(df.columns))
        for c in ws[1]:
            c.fill, c.font, c.alignment = head_fill, head_font, Alignment(vertical="center", wrap_text=True)
        for rec in df.itertuples(index=False):
            ws.append([None if (isinstance(v, float) and math.isnan(v)) else v for v in rec])
        ws.freeze_panes = "A2" if title != "Lenders" else "D2"
        for i, col in enumerate(df.columns, start=1):
            ws.column_dimensions[get_column_letter(i)].width = widths.get(col, 14)
            if col in wrap:
                for cell in ws[get_column_letter(i)][1:]:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.auto_filter.ref = ws.dimensions
        return ws

    readme = wb.active
    readme.title = "README"
    for line in README_LINES:
        readme.append([line])
    readme.column_dimensions["A"].width = 130
    for row in readme.iter_rows():
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    readme["A1"].font = Font(bold=True, size=14, color="012D5D")

    meta_df = pd.DataFrame({"key": list(meta.keys()), "value": list(meta.values())})
    add("Meta", meta_df, {"key": 26, "value": 100}, {"value"})
    ws = add("Lenders", lenders[LENDER_COLS], {
        "product": 16, "lender_type": 10, "lender": 28, "roi_min_pct": 10, "roi_max_pct": 10, "ltv_max_pct": 10, "pf_min": 8,
        "pf_max": 8, "pf_note": 40, "foreclosure_floating_individual": 36, "foreclosure_other": 36, "part_payment_rule": 40,
        "max_tenure_yrs": 10, "min_loan_inr": 12, "max_loan_inr": 12, "as_of_date": 12, "source_url": 40, "confidence": 12, "notes": 70,
    }, {"pf_note", "foreclosure_floating_individual", "foreclosure_other", "part_payment_rule", "notes"})
    n = ws.max_row + 300                                         # dropdowns also cover rows the owner adds later
    for col_letter, options in (("A", ",".join(PRODUCTS)), ("B", "Bank,NBFC"), ("R", ",".join(CONFIDENCE))):
        dv = DataValidation(type="list", formula1=f'"{options}"', allow_blank=True, showErrorMessage=True,
                            errorTitle="Pick from the list", error="Please choose one of the listed values.")
        ws.add_data_validation(dv)
        dv.add(f"{col_letter}2:{col_letter}{n}")
    add("Product_Benchmarks", products[PRODUCT_BENCH_COLS], {"product": 16, "note": 90}, {"note"})
    add("FOIR_Norms", foir_norms[FOIR_NORM_COLS], {"borrower_category": 18, "slab": 12, "product": 10, "bank_foir_pct": 14, "nbfc_foir_pct": 14, "note": 80}, {"note"})
    add("FOIR_Evidence", foir_evidence[FOIR_EVIDENCE_COLS], {"category": 14, "segment": 26, "product": 9, "lender_type": 11, "source_url": 40, "notes": 90}, {"notes", "segment"})
    add("RBI_Rules", rules[RULE_COLS], {"key": 38, "value": 60, "as_of_date": 12, "source_url": 40, "confidence": 12, "notes": 80}, {"value", "notes"})
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(path))


README_LINES = [
    "loaniq benchmark workbook - how to edit it (read this once)",
    "",
    "WHAT THIS FILE IS: the single source for the Market Watch page, the lender comparison on the eligibility result, and the quarterly benchmark PDF.",
    "Edit the numbers here, save, and put the file back on GitHub (replace the old one). The app reloads it by itself; the owner can also press Reload on Market Watch.",
    "",
    "EVERY QUARTER (about 15 minutes):",
    "  1. Meta sheet: change as_of_date (YYYY-MM-DD) and repo_rate_pct after each RBI policy meeting.",
    "  2. Lenders sheet: for each row type the new roi_min_pct / roi_max_pct, ltv_max_pct, pf_min / pf_max (in percent), max_tenure_yrs, then set as_of_date and the source link.",
    "  3. Set confidence honestly: verified = read on the lender's own official page; likely = a comparison site or an older official page; unverified = guess or conflicting sources.",
    "  4. Leave a cell BLANK when you do not know. The app shows 'n/a'. Never type a guess into a number cell.",
    "  5. Product_Benchmarks sheet: leave roi_min / roi_max BLANK to let the app use the median of the verified and likely rows. Type a number only to override it.",
    "  6. FOIR_Norms sheet: your own FOIR norms by income slab (percent). The calculators use these. FOIR_Evidence is only the published research for reference.",
    "  7. Run:  python build_benchmark.py check      (lists any cell the app would ignore)  then  python build_benchmark.py pdf   (rebuilds the benchmark PDF).",
    "",
    "RULES: product must be one of HL_PURCHASE, HL_CONSTRUCTION, LAP, PL, UBL. lender_type is Bank or NBFC. Percentages are typed as plain numbers (7.5 means 7.5%).",
    "A row with a wrong product or lender type is skipped and listed by the check command. Do not rename the sheets or the column headings.",
    "",
    "HONESTY NOTE: these are published or advertised starting figures. The rate a customer gets depends on credit score, income, loan size and lender policy. Show them as indicative.",
]
