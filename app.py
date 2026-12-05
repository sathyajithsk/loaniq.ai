from __future__ import annotations
import base64
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import html
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import re
import sys
import time
import zlib
import pandas as pd
try:
    import pymupdf
except Exception:      # a broken PDF library must never take the whole site down; only statement reading is switched off
    pymupdf = None
import streamlit as st

try:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as pdf_canvas
    HAS_REPORTLAB = True
except ImportError:
    HAS_REPORTLAB = False

try:
    import gspread
    from google.oauth2.service_account import Credentials as GoogleCredentials
    HAS_GSPREAD = True
except ImportError:
    HAS_GSPREAD = False

try:
    import urllib.request
    HAS_URLLIB = True
except ImportError:
    HAS_URLLIB = False

from hard_eligibility import render_hard_eligibility_section, format_inr
from indian_bank_parser import parse_indian_bank_text
from transaction_normalizer import normalize_statement
from statement_validator import validate_statement
from balance_metrics import calculate_balance_metrics
from transaction_intelligence import analyze_statement, build_report
from eligibility_calculator import emi_from_principal
import pdf_market_watch_engine as mw_engine

# loaniq helper modules (all pure Python, unit-tested in tests/)
from loaniq_guard import clean_mobile, is_valid_mobile, pin_matches_state, cross_field_errors, closing_emi_total, cap_loan
import loaniq_tools as lt
from loaniq_store import SqliteLeadStore, OwnerGate, xl_safe, sanitize_tag
from st_compat import stretch
import loaniq_brand as brand
import loaniq_support as support
import loaniq_benchmark_store as bs_store

# ---------------------------------------------------------
# loaniq | CLOUD + MOBILE-FIRST ELIGIBILITY & BANKING AI
# ---------------------------------------------------------

_mw_load_fn = getattr(mw_engine, "load_pdf_market_watch", None)
_mw_render_fn = getattr(mw_engine, "render_market_watch_tab", None)
_mw_bench_fn = getattr(mw_engine, "get_mw_benchmark_for_product", None)
_mw_offers_fn = getattr(mw_engine, "build_mw_lender_offers_for_eligibility", None)

log = logging.getLogger("loaniq")

APP_DIR = Path(__file__).resolve().parent
_ENV_DIR = os.environ.get("LOANIQ_PROJECT_DIR", "").strip()
PROJECT_DIR = Path(_ENV_DIR) if _ENV_DIR else APP_DIR

LEADS_XLSX_NAME = "loaniq_leads_database.xlsx"
BENCHMARK_PDF_CANDIDATES = [
    "loaniq_quarterly_bank_nbfc_benchmarks.pdf",
    "market_watch_benchmarks.pdf",
]

# Single active logo file (`logouploaded` only — all legacy logo files removed)
LOGO_FILE_NAME = "logouploaded"
# New cropped logo first (assets/loaniq-logo.png), then the legacy `logouploaded` names so nothing already deployed breaks.
LOGO_CANDIDATES = [
    "loaniq-logo.png",
    "loaniq-logo-4k-square-master_new.png",
    LOGO_FILE_NAME,
    "logouploaded.png",
    "logouploaded.jpg",
    "logouploaded.jpeg",
    "logouploaded.webp",
]
FAVICON_CANDIDATES = ["favicon.png"]


def _get_secret(key: str, default: str = "") -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    try:
        if hasattr(st, "secrets") and key in st.secrets:
            s_val = st.secrets[key]
            if isinstance(s_val, (dict, list)):
                return json.dumps(dict(s_val))
            return str(s_val).strip()
    except Exception:
        pass
    return default


OWNER_PIN = _get_secret("LOANIQ_OWNER_PIN", "")

INDIAN_STATES = [
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh",
    "Goa", "Gujarat", "Haryana", "Himachal Pradesh", "Jharkhand", "Karnataka",
    "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya", "Mizoram",
    "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu",
    "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal",
    "Andaman & Nicobar Islands", "Chandigarh", "Dadra & Nagar Haveli and Daman & Diu",
    "Delhi", "Jammu & Kashmir", "Ladakh", "Lakshadweep", "Puducherry",
]

SERVICEABLE_STATES = set(INDIAN_STATES)

LOAN_PURPOSES = [
    "Home Purchase",
    "Home Renovation",
    "Land Purchase",
    "Home Construction",
    "Personal Expense",
    "Business Expense",
    "Working Capital",
    "Purchase of Machinery",
    "Vehicle Purchase",
    "EMI Consolidation",
    "Repayment of Old Debt",
    "Medical Postponement",
    "Marriage Expense",
    "Education Expense",
    "Agriculture Expense",
    "Others",
]

AGE_DROPDOWN_OPTIONS: list[int | str] = [""] + list(range(18, 76))
WORK_EXP_OPTIONS = [""] + [f"{y} Year{'s' if y > 1 else ''}" for y in range(1, 51)]
TENURE_OPTIONS = [f"{y} Year{'s' if y > 1 else ''}" for y in range(1, 31)]
DESIRED_TENURE_CHOICES = [""] + TENURE_OPTIONS
REMAINING_EMI_TENOR_OPTIONS = ["", "1 Year +", "< 1 Year"]
MAX_EMI_ROWS = 10
# Soft-underwriting policy knobs (anti-inflation). Change here, nowhere else.
GST_MARGIN_CAP_PCT = 20          # net margin counted on GST turnover; a typed 60% is capped, not believed
CASH_BIZ_MONTHLY_CAP = 100000    # cash-business income counted before documents (salaried cash is already capped at 30,000)

LEAD_COLUMNS = [
    "Timestamp", "Stage", "Name", "Mobile", "Age", "State", "Pincode",
    "Location", "NRI", "Employment_Type", "Product", "Purpose",
    "Eligible_Loan_INR", "Tenure_Years", "Indicative_EMI_INR", "Status",
    "DPDP_Consent", "UTM_Source", "UTM_Medium", "UTM_Campaign",
]


def _find_file(candidates: list[str]) -> Path | None:
    search_dirs = [
        APP_DIR,
        APP_DIR / "assets",
        APP_DIR / "static",
        PROJECT_DIR,
        PROJECT_DIR / "assets",
        PROJECT_DIR / "static",
        Path.cwd(),
        Path.cwd() / "assets",
        Path.cwd() / "static",
    ]
    seen: set[Path] = set()
    for folder in search_dirs:
        try:
            resolved = folder.resolve()
        except Exception:
            resolved = folder
        if resolved in seen or not resolved.exists():
            continue
        seen.add(resolved)
        for name in candidates:
            p = resolved / name
            if p.exists() and p.is_file():
                return p
    return None


def _resolve_page_icon():
    """Browser-tab icon: the "q" of the logo on its own (assets/favicon.png). If that file is missing it is cut from the locked
    logo master on the fly, so the tab never shows the whole wordmark squeezed into 16 pixels."""
    icon_path = _find_file(FAVICON_CANDIDATES)
    try:
        from PIL import Image
        if icon_path is not None:
            with Image.open(icon_path) as im:
                return im.convert("RGBA")
        master = APP_DIR / "assets" / brand.LOGO_MASTER_NAME
        if master.exists():
            return brand.favicon_from_master(master, 128)
    except Exception:
        log.warning("favicon could not be prepared", exc_info=True)
    return "\U0001F3E6"


if "--test" not in sys.argv:
    st.set_page_config(
        page_title="loaniq | Instant Loan Eligibility & Banking Intelligence",
        page_icon=_resolve_page_icon(),
        layout="wide",
        initial_sidebar_state="collapsed",
    )


def _esc(val) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def _pdf_safe_text(val) -> str:
    s = str(val if val is not None else "")
    s = re.sub(r"[\r\n\t]+", " ", s)
    return s.encode("latin-1", errors="replace").decode("latin-1")


def _safe_decimal(val, default: str = "0") -> Decimal:
    if val is None or val == "":
        return Decimal(default)
    try:
        d = Decimal(str(val).strip())
        if not d.is_finite():
            return Decimal(default)
        return d
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def _safe_int(val, default: int = 0, min_v: int | None = None, max_v: int | None = None) -> int:
    try:
        out = int(_safe_decimal(val, str(default)).to_integral_value(rounding=ROUND_HALF_UP))
    except Exception:
        out = default
    if min_v is not None and out < min_v:
        out = min_v
    if max_v is not None and out > max_v:
        out = max_v
    return out


def _extract_leading_int(val, default: int = 0, min_v: int | None = None, max_v: int | None = None) -> int:
    if val is None or val == "":
        return default
    m = re.search(r"\d+", str(val))
    if not m:
        return default
    return _safe_int(m.group(0), default, min_v, max_v)


# ---------------------------------------------------------
# CLOUD-PERSISTENT LEAD STORAGE (GOOGLE SHEETS / SUPABASE / LOCAL FALLBACK)
# ---------------------------------------------------------

def _get_leads_path() -> Path:
    base_dir = APP_DIR if os.access(APP_DIR, os.W_OK) else Path("/tmp")
    try:
        base_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        base_dir = Path("/tmp")
    return base_dir / LEADS_XLSX_NAME


@st.cache_resource(ttl=600, show_spinner=False)
def _get_gsheet_worksheet():
    """Connects to Google Sheets if GOOGLE_SERVICE_ACCOUNT_JSON and LOANIQ_GSHEET_ID are configured.
    Cached for 10 minutes: it used to log in, open the sheet and read row 1 for EVERY lead (3 API calls each)."""
    if not HAS_GSPREAD:
        return None
    sa_raw = _get_secret("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    sheet_id = _get_secret("LOANIQ_GSHEET_ID", "")
    if not sa_raw or not sheet_id:
        return None
    try:
        creds_dict = json.loads(sa_raw)
        scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ]
        creds = GoogleCredentials.from_service_account_info(creds_dict, scopes=scopes)
        gc = gspread.authorize(creds)
        sh = gc.open_by_key(sheet_id)
        try:
            ws = sh.worksheet("Leads")
        except Exception:
            ws = sh.sheet1
        first_row = ws.row_values(1)
        if not first_row:
            ws.append_row(LEAD_COLUMNS, value_input_option="RAW")
        _STORE_HEALTH.pop("gsheet_connect", None)
        return ws
    except Exception as exc:
        _STORE_HEALTH["gsheet_connect"] = f"{type(exc).__name__}"   # FIX: a wrong Sheet ID / unshared Sheet used to fail silently
        return None


def _push_lead_to_supabase(row: dict) -> bool:
    """Optional REST insert into Supabase table `loaniq_leads` if SUPABASE_URL & SUPABASE_KEY exist."""
    sb_url = _get_secret("SUPABASE_URL", "").rstrip("/")
    sb_key = _get_secret("SUPABASE_KEY", "")
    if not sb_url or not sb_key or not HAS_URLLIB:
        return False
    try:
        endpoint = f"{sb_url}/rest/v1/loaniq_leads"
        payload = json.dumps(row).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "apikey": sb_key,
                "Authorization": f"Bearer {sb_key}",
                "Prefer": "return=minimal",
            },
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _cloud_storage_status() -> str:
    if _get_secret("GOOGLE_SERVICE_ACCOUNT_JSON") and _get_secret("LOANIQ_GSHEET_ID"):
        if _get_gsheet_worksheet() is not None:
            return "Google Sheets Cloud Sync Active"
        return ("Google Sheets is configured but NOT connected: check the Sheet ID, the JSON key, and that the Sheet is shared "
                "with the service-account email as Editor. Leads are only in the local database until this is fixed.")
    if _get_secret("SUPABASE_URL") and _get_secret("SUPABASE_KEY"):
        return "Supabase Cloud Sync Active"
    return "Local Workbook Fallback (Configure Google Sheets Secrets for Cloud Persistence)"


@st.cache_data(show_spinner=False)
def get_logo_base64() -> tuple[str | None, str]:
    """Loads `logouploaded`, auto-trims outer margin, and composites cleanly onto pure white (#FFFFFF)."""
    logo_path = _find_file(LOGO_CANDIDATES)
    if logo_path is None:
        return None, "image/png"
    try:
        from PIL import Image, ImageChops

        with Image.open(logo_path) as raw_img:
            if raw_img.mode in ("RGBA", "LA") or (raw_img.mode == "P" and "transparency" in raw_img.info):
                rgba = raw_img.convert("RGBA")
                white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                img = Image.alpha_composite(white_bg, rgba).convert("RGB")
            else:
                img = raw_img.convert("RGB")

            # Auto-crop uniform outer border and place cleanly onto pure #FFFFFF
            corner_px = img.getpixel((0, 0))
            bg = Image.new("RGB", img.size, corner_px)
            diff = ImageChops.difference(img, bg)
            diff = ImageChops.add(diff, diff, 2.0, -24)
            bbox = diff.getbbox()
            if bbox:
                pad = max(6, int(min(img.width, img.height) * 0.015))
                x0 = max(0, bbox[0] - pad)
                y0 = max(0, bbox[1] - pad)
                x1 = min(img.width, bbox[2] + pad)
                y1 = min(img.height, bbox[3] + pad)
                cropped = img.crop((x0, y0, x1, y1))
                clean_canvas = Image.new("RGB", cropped.size, (255, 255, 255))
                clean_canvas.paste(cropped, (0, 0))
                img = clean_canvas

            buf = BytesIO()
            img.save(buf, format="PNG", optimize=True)
            return base64.b64encode(buf.getvalue()).decode("utf-8"), "image/png"
    except Exception:
        ext = logo_path.suffix.lower()
        mime = (
            "image/jpeg"
            if ext in (".jpg", ".jpeg")
            else ("image/webp" if ext == ".webp" else "image/png")
        )
        return base64.b64encode(logo_path.read_bytes()).decode("utf-8"), mime


def _default_mw_bundle(pdf_str: str | None) -> dict:
    return {
        "benchmark_label": "Quarterly Benchmark",
        "repo_rate_pct": 6.00,          # RBI repo rate after the 4 Dec 2026 MPC; shown only when no benchmark file is loaded
        "resolved_pdf_path": pdf_str,
        "benchmarks": {
            "Home Loan": {
                "roi_min_benchmark_pct": 8.35,
                "roi_max_benchmark_pct": 9.60,
                "foir_benchmark_pct": 65,
                "ltv_benchmark_pct": 80,
                "max_tenure_benchmark_yrs": 30,
            },
            "LAP": {
                "roi_min_benchmark_pct": 10.15,
                "roi_max_benchmark_pct": 11.75,
                "foir_benchmark_pct": 60,
                "ltv_benchmark_pct": 65,
                "max_tenure_benchmark_yrs": 20,
            },
            "Personal Loan": {
                "roi_min_benchmark_pct": 11.50,
                "roi_max_benchmark_pct": 16.50,
                "foir_benchmark_pct": 55,
                "ltv_benchmark_pct": 0,
                "max_tenure_benchmark_yrs": 5,
            },
            "Business Loan": {
                "roi_min_benchmark_pct": 14.50,
                "roi_max_benchmark_pct": 18.50,
                "foir_benchmark_pct": 55,
                "ltv_benchmark_pct": 0,
                "max_tenure_benchmark_yrs": 5,
            },
        },
    }


@st.cache_data(show_spinner=False, ttl=3600)
def load_market_watch_cached() -> dict:
    pdf_file = _find_file(BENCHMARK_PDF_CANDIDATES)
    pdf_str = str(pdf_file) if pdf_file else None
    fallback = _default_mw_bundle(pdf_str)
    fallback["benchmarks_verified"] = False
    fallback["benchmark_label"] = "Indicative defaults (benchmark PDF not loaded)"
    if callable(_mw_load_fn):
        try:
            mw = _mw_load_fn(pdf_str)
            if isinstance(mw, dict):
                merged = {**fallback, **mw}
                got_bench = isinstance(mw.get("benchmarks"), dict) and bool(mw.get("benchmarks"))
                if not got_bench:
                    merged["benchmarks"] = fallback["benchmarks"]
                merged["resolved_pdf_path"] = pdf_str or mw.get("resolved_pdf_path") or mw.get("pdf_path")
                # verified = the editable benchmark workbook (or, for older setups, the quarterly PDF) was really loaded
                merged["benchmarks_verified"] = bool(got_bench and (mw.get("workbook_path") or pdf_str))
                if not merged["benchmarks_verified"]:
                    merged["benchmark_label"] = fallback["benchmark_label"]
                return merged
        except Exception:
            pass
    return fallback


def _q0(val: Decimal) -> Decimal:
    return _safe_decimal(val).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _q2(val: Decimal) -> Decimal:
    return _safe_decimal(val).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def format_inr_int(amount) -> str:
    if amount is None:
        return "Data is not available"
    dec = _q0(_safe_decimal(amount))
    sign = "-" if dec < 0 else ""
    s = str(abs(int(dec)))
    if len(s) <= 3:
        formatted = s
    else:
        last3 = s[-3:]
        rest = s[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        formatted = ",".join(reversed(groups)) + "," + last3
    return f"{sign}₹{formatted}"


def compute_ple(rate_pa: Decimal, tenure_years: int) -> Decimal:
    months = max(1, _safe_int(tenure_years, 1, 1, 50) * 12)
    r = _safe_decimal(rate_pa)
    if r <= Decimal("0"):
        return _q2(Decimal("100000") / Decimal(months))
    monthly_rate = r / Decimal("1200")
    factor = (Decimal("1") + monthly_rate) ** months
    denom = factor - Decimal("1")
    if denom <= Decimal("0"):
        return _q2(Decimal("100000") / Decimal(months))
    ple = Decimal("100000") * (monthly_rate * factor) / denom
    return _q2(ple)


def _normalize_product_key(prod: str) -> str:
    p = (prod or "").strip().lower()
    if p in ("lap", "loan against property"):
        return "LAP"
    if p in ("bl", "business loan", "unsecured business loan", "ubl"):
        return "Business Loan"
    if p in ("pl", "personal loan"):
        return "Personal Loan"
    return "Home Loan"


def _get_benchmark_row(mw_bundle: dict | None, prod_key: str, cohort: str = "Top 20 (10 Banks + 10 NBFCs)") -> dict | None:
    if callable(_mw_bench_fn) and isinstance(mw_bundle, dict):
        try:
            res = _mw_bench_fn(mw_bundle, prod_key, cohort)
            if isinstance(res, dict):
                return res
        except TypeError:
            try:
                res = _mw_bench_fn(mw_bundle, prod_key)
                if isinstance(res, dict):
                    return res
            except Exception:
                pass
        except Exception:
            pass
    bmap = (mw_bundle or {}).get("benchmarks", {})
    if isinstance(bmap, dict) and prod_key in bmap:
        return bmap[prod_key]
    return None


def _product_max_tenure(prod_key: str, emp_type: str, mw_bundle: dict | None = None) -> int:
    bm = _get_benchmark_row(mw_bundle, prod_key, "Top 20 (10 Banks + 10 NBFCs)")
    if bm and bm.get("max_tenure_benchmark_yrs"):
        mw_ten = _safe_int(bm["max_tenure_benchmark_yrs"], 20, 1, 35)
        if prod_key == "Home Loan" and emp_type != "Salaried":
            return min(mw_ten, 25)
        return mw_ten
    if prod_key == "Home Loan":
        return 25 if emp_type != "Salaried" else 30
    if prod_key == "LAP":
        return 20
    return 5


def _maturity_age_cap(prod_key: str, emp_type: str) -> int:
    if emp_type == "Salaried":
        return 62 if prod_key == "LAP" else 60
    return 70


def _market_benchmark_rate(prod_key: str, emp_type: str, mw_bundle: dict | None = None) -> Decimal:
    bm = _get_benchmark_row(mw_bundle, prod_key, "Top 20 (10 Banks + 10 NBFCs)")
    if bm and bm.get("roi_min_benchmark_pct") is not None:
        return _q2(_safe_decimal(bm["roi_min_benchmark_pct"], "8.35"))
    if prod_key == "Home Loan":
        return Decimal("8.35")
    if prod_key == "LAP":
        return Decimal("10.15")
    if prod_key == "Personal Loan":
        return Decimal("11.50")
    return Decimal("15.00") if emp_type != "Salaried" else Decimal("14.25")


def _soft_foir_benchmark(
    emp_type: str,
    monthly_income: Decimal,
    is_cash_mode: bool,
    cash_verified: bool,
) -> tuple[Decimal, str]:
    if emp_type == "Salaried":
        if is_cash_mode:
            foir = Decimal("0.50") if cash_verified else Decimal("0.45")
            return foir, "Cash Salaried risk-adjusted ceiling (-10% haircut)"
        if monthly_income <= Decimal("20000"):
            return Decimal("0.50"), "Affordable / entry salaried tier (≤ ₹20,000/mo)"
        if monthly_income <= Decimal("50000"):
            return Decimal("0.55"), "Standard middle-income salaried tier (₹20,001–₹50,000/mo)"
        return Decimal("0.65"), "Prime salaried soft benchmark (> ₹50,000/mo)"

    if is_cash_mode:
        foir = Decimal("0.50") if cash_verified else Decimal("0.45")
        return foir, "Cash / unverified business conservative FOIR"
    return Decimal("0.55"), "Standard business soft benchmark (ITR / GST / Bank)"


def _rbi_housing_cap(collateral_value: Decimal) -> Decimal | None:
    """Largest home loan RBI's size bands allow on this property value (90% to Rs 30 lakh, 80% to Rs 75 lakh, 75% above)."""
    try:
        v = Decimal(lt.housing_max_loan(collateral_value)["max_loan"])
    except Exception:
        return None
    return v if v > 0 else None


def _collateral_cap_amount(prod_key: str, collateral_value: Decimal, ltv_pct) -> Decimal | None:
    """Loan ceiling set by the property: the LTV share of its value and, for a home loan, RBI's size bands as well.
    None means this product / input has no property ceiling."""
    if prod_key not in ("Home Loan", "LAP") or collateral_value <= 0 or not ltv_pct or ltv_pct <= 0:
        return None
    cap = _q0(collateral_value * Decimal(str(ltv_pct)) / Decimal("100"))
    if prod_key == "Home Loan":
        rbi = _rbi_housing_cap(collateral_value)
        if rbi is not None and rbi < cap:
            cap = rbi
    return cap


def _policy_cap_amount(prod_key: str, monthly_income, loan: Decimal) -> Decimal:
    """The same per-product policy cap and Rs 10,000 round-down the headline amount gets. Unknown income = round only."""
    if loan <= 0:
        return Decimal("0")
    if monthly_income and Decimal(str(monthly_income)) > 0:
        return Decimal(cap_loan(prod_key, int(monthly_income), int(loan))[0])
    return Decimal((int(loan) // 10_000) * 10_000)


def _fallback_offers_df(
    prod_key: str,
    emp_type: str,
    eligible_emi: Decimal,
    eff_tenure_yrs: int,
    mw_bundle: dict,
    collateral_value: Decimal,
    monthly_income: Decimal = Decimal("0"),
) -> tuple[list[dict], list[dict], pd.DataFrame, dict | None]:
    bm_row = _get_benchmark_row(mw_bundle, prod_key)
    base_roi = _market_benchmark_rate(prod_key, emp_type, mw_bundle)
    max_ten = _product_max_tenure(prod_key, emp_type, mw_bundle)
    ten_use = max(1, min(_safe_int(eff_tenure_yrs, 1, 1, 35), max_ten))
    ltv_pct = _safe_int(bm_row["ltv_benchmark_pct"], 0) if (bm_row and bm_row.get("ltv_benchmark_pct") is not None) else (
        80 if prod_key == "Home Loan" else (65 if prod_key == "LAP" else 0)
    )

    # HONESTY FIX: this fallback only runs when the Market Watch engine cannot give lender-level data. It used to print 20
    # real bank / NBFC names with ROI = benchmark + (rank % 5) x 0.15, i.e. numbers nobody had published. It now returns ONE
    # honestly named row per group (the benchmark itself) and the dashboard says lender-level data is not loaded.
    roi_hi = _q2(_safe_decimal(bm_row.get("roi_max_benchmark_pct"), str(base_roi))) if bm_row else base_roi
    foir_txt = f"{_safe_int(bm_row['foir_benchmark_pct'], 60)}%" if bm_row and bm_row.get("foir_benchmark_pct") is not None else "Data is not available"
    ple_i = compute_ple(base_roi, ten_use)
    loan_i = _q0((eligible_emi / ple_i) * Decimal("100000")) if (eligible_emi > 0 and ple_i > 0) else Decimal("0")
    _ccap = _collateral_cap_amount(prod_key, collateral_value, ltv_pct)
    if _ccap is not None:
        loan_i = min(loan_i, _ccap)
    loan_i = _policy_cap_amount(prod_key, monthly_income, loan_i)
    emi_i = _q0(emi_from_principal(loan_i, base_roi, ten_use * 12)) if loan_i > 0 else Decimal("0")

    rows: list[dict] = []
    for i, (name, cat) in enumerate([("Banks - market benchmark", "Bank"), ("NBFCs / HFCs - market benchmark", "NBFC")]):
        rows.append({
            "Rank": i + 1,
            "Lender": name,
            "Category": cat,
            "ROI Range": f"{base_roi:.2f}% - {roi_hi:.2f}% p.a." if roi_hi != base_roi else f"{base_roi:.2f}% p.a.",
            "FOIR (%)": foir_txt,
            "LTV (%)": f"{ltv_pct}%" if ltv_pct > 0 else "Data is not available",
            "Tenure": f"{ten_use} yrs",
            "Max Eligible Loan": format_inr_int(loan_i) if loan_i > 0 else "Data is not available",
            "Est. Starting EMI": format_inr_int(emi_i) if emi_i > 0 else "Data is not available",
            "Foreclosure": "Data is not available",
            "Part-Payment": "Data is not available",
            "_loan_num": int(loan_i),
            "_roi_num": float(base_roi),
        })

    df_all = pd.DataFrame(rows)
    top3_b = df_all[df_all["Category"] == "Bank"].to_dict("records")
    top3_n = df_all[df_all["Category"] == "NBFC"].to_dict("records")
    return top3_b, top3_n, df_all, bm_row


def _lender_level_offers(
    prod_key: str,
    emp_type: str,
    eligible_emi: Decimal,
    eff_tenure_yrs: int,
    mw_bundle: dict,
    collateral_value: Decimal,
    monthly_income: Decimal = Decimal("0"),
):
    """Real lender-by-lender offers from the benchmark workbook: each lender's own starting ROI, tenure, LTV and loan limits where
    published, under the same property ceiling (RBI bands for a home loan) and product cap as the headline amount.
    Verified / likely, current rows rank first; unverified or stale rows are listed after them and say so.
    Returns None when no workbook rows exist for the product (the caller then uses the honest benchmark-only fallback)."""
    store = (mw_bundle or {}).get("benchmark_store")
    key = {"Home Loan": "HL_PURCHASE", "LAP": "LAP", "Personal Loan": "PL", "Business Loan": "UBL"}.get(prod_key)
    if store is None or key is None:
        return None
    sub = store.lenders[(store.lenders["product"] == key) & store.lenders["roi_min_pct"].notna()]
    if sub.empty:
        return None
    bm_row = _get_benchmark_row(mw_bundle, prod_key)
    ten_cap = max(1, min(_safe_int(eff_tenure_yrs, 1, 1, 35), _product_max_tenure(prod_key, emp_type, mw_bundle)))
    bench_ltv = _safe_int(bm_row.get("ltv_benchmark_pct"), 0) if bm_row else 0
    foir_txt = f"{_safe_int(bm_row['foir_benchmark_pct'], 60)}%" if bm_row and bm_row.get("foir_benchmark_pct") is not None else "Data is not available"
    rows: list[dict] = []
    for _, r in sub.iterrows():
        roi_lo = _q2(_safe_decimal(r["roi_min_pct"]))
        roi_hi = _q2(_safe_decimal(r["roi_max_pct"])) if pd.notna(r["roi_max_pct"]) else None
        ten = ten_cap if pd.isna(r["max_tenure_yrs"]) else max(1, min(ten_cap, int(r["max_tenure_yrs"])))
        ltv_pct = int(r["ltv_max_pct"]) if pd.notna(r["ltv_max_pct"]) else bench_ltv
        ple_l = compute_ple(roi_lo, ten)
        loan_l = _q0((eligible_emi / ple_l) * Decimal("100000")) if (eligible_emi > 0 and ple_l > 0) else Decimal("0")
        _ccap = _collateral_cap_amount(prod_key, collateral_value, ltv_pct)
        if _ccap is not None:
            loan_l = min(loan_l, _ccap)
        _mx = r["max_loan_inr"]
        if pd.notna(_mx) and float(_mx) > 0:
            loan_l = min(loan_l, _q0(Decimal(str(float(_mx)))))
        loan_l = _policy_cap_amount(prod_key, monthly_income, loan_l)
        _mn = r["min_loan_inr"]
        below_min = bool(pd.notna(_mn) and float(_mn) > 0 and 0 < loan_l < Decimal(str(float(_mn))))
        if below_min:
            loan_l = Decimal("0")
        emi_l = _q0(emi_from_principal(loan_l, roi_lo, ten * 12)) if loan_l > 0 else Decimal("0")
        trusted = str(r["confidence"]) in ("verified", "likely") and not bool(r.get("stale", False))
        rows.append({
            "Lender": str(r["lender"]),
            "Category": str(r["lender_type"]),
            "ROI Range": f"{roi_lo:.2f}% - {roi_hi:.2f}% p.a." if roi_hi is not None and roi_hi != roi_lo else f"{roi_lo:.2f}% p.a.",
            "FOIR (%)": foir_txt,
            "LTV (%)": f"{ltv_pct}%" if ltv_pct > 0 else "Data is not available",
            "Tenure": f"{ten} yrs",
            "Max Eligible Loan": (format_inr_int(loan_l) if loan_l > 0 else ("Below this lender's minimum loan" if below_min else "Data is not available")),
            "Est. Starting EMI": format_inr_int(emi_l) if emi_l > 0 else "Data is not available",
            "Foreclosure": bs_store.short(r["foreclosure_floating_individual"], 60) or "Data is not available",
            "Part-Payment": bs_store.compact_rule(r["part_payment_rule"], 60) or "Data is not available",
            "Source quality": str(r["confidence"]) + (" (older data)" if bool(r.get("stale", False)) else ""),
            "_loan_num": int(loan_l),
            "_roi_num": float(roi_lo),
            "_trusted": trusted,
        })
    rows.sort(key=lambda x: (0 if x["_trusted"] else 1, -x["_loan_num"], x["_roi_num"]))
    for i, row in enumerate(rows, start=1):
        row["Rank"] = i
    df_all = pd.DataFrame(rows)
    return (df_all[df_all["Category"] == "Bank"].head(3).to_dict("records"),
            df_all[df_all["Category"] == "NBFC"].head(3).to_dict("records"), df_all, bm_row)


def _build_lender_offer_tiers(
    prod_key: str,
    emp_type: str,
    monthly_income: Decimal,
    existing_emi: Decimal,
    eligible_emi: Decimal,
    eff_tenure_yrs: int,
    mw_bundle: dict,
    collateral_value: Decimal = Decimal("0"),
) -> tuple[list[dict], list[dict], dict, pd.DataFrame]:
    top3_banks, top3_nbfcs, all20_df, bm_row = [], [], pd.DataFrame(), None
    engine_ok = False
    if callable(_mw_offers_fn):
        try:
            top3_banks, top3_nbfcs, all20_df, bm_row = _mw_offers_fn(
                mw_bundle=mw_bundle,
                app_product=prod_key,
                emp_type=emp_type,
                monthly_income=monthly_income,
                existing_emi=existing_emi,
                eligible_emi_benchmark=eligible_emi,
                eff_tenure_yrs=eff_tenure_yrs,
                collateral_value=collateral_value,
            )
            engine_ok = isinstance(all20_df, pd.DataFrame) and not all20_df.empty
        except Exception:
            top3_banks, top3_nbfcs, all20_df, bm_row = _fallback_offers_df(
                prod_key, emp_type, eligible_emi, eff_tenure_yrs, mw_bundle, collateral_value, monthly_income
            )
    else:
        _ll = _lender_level_offers(prod_key, emp_type, eligible_emi, eff_tenure_yrs, mw_bundle, collateral_value, monthly_income=monthly_income)
        if _ll is not None:
            top3_banks, top3_nbfcs, all20_df, bm_row = _ll
            engine_ok = True
        else:
            top3_banks, top3_nbfcs, all20_df, bm_row = _fallback_offers_df(
                prod_key, emp_type, eligible_emi, eff_tenure_yrs, mw_bundle, collateral_value, monthly_income
            )

    bench_roi = (
        _q2(_safe_decimal(bm_row["roi_min_benchmark_pct"]))
        if bm_row and bm_row.get("roi_min_benchmark_pct") is not None
        else _market_benchmark_rate(prod_key, emp_type, mw_bundle)
    )
    bench_ten = (
        min(max(1, eff_tenure_yrs), _safe_int(bm_row["max_tenure_benchmark_yrs"], max(1, eff_tenure_yrs), 1, 35))
        if bm_row and bm_row.get("max_tenure_benchmark_yrs")
        else max(1, eff_tenure_yrs)
    )
    ple_b = compute_ple(bench_roi, bench_ten)
    bench_loan = (
        _q0((eligible_emi / ple_b) * Decimal("100000"))
        if (eligible_emi > Decimal("0") and ple_b > Decimal("0"))
        else Decimal("0")
    )
    benchmark = {
        "label": f"Market Watch Benchmark ({mw_bundle.get('benchmark_label', 'Quarterly')})",
        "roi": bench_roi,
        "roi_max": (
            _q2(_safe_decimal(bm_row["roi_max_benchmark_pct"]))
            if bm_row and bm_row.get("roi_max_benchmark_pct") is not None
            else bench_roi
        ),
        "foir_norm": _safe_int(bm_row["foir_benchmark_pct"], 65) if bm_row and bm_row.get("foir_benchmark_pct") is not None else 65,
        "ltv_norm": _safe_int(bm_row["ltv_benchmark_pct"], 0) if bm_row and bm_row.get("ltv_benchmark_pct") is not None else 0,
        "tenure_years": bench_ten,
        "loan_amount": bench_loan,
        "lender_level": bool(engine_ok and mw_bundle.get("benchmarks_verified", False)),
    }
    return top3_banks, top3_nbfcs, benchmark, all20_df


# ---------------------------------------------------------
# FOOLPROOF INPUT & FALSE-DATA VALIDATION HELPERS
# ---------------------------------------------------------

DUMMY_NAME_TOKENS = {
    "test", "testing", "abc", "abcd", "xyz", "asdf", "qwerty",
    "na", "n/a", "none", "null", "nil", "demo", "dummy", "fake",
    "user", "applicant", "customer", "sample", "temp", "unknown",
    "name", "hello", "hi", "hey", "first", "last", "mr", "mrs", "ms", "person", "someone", "anonymous", "nobody",
}
_KEYBOARD_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm", "1234567890")


def _looks_like_keyboard_mash(word: str) -> bool:
    """'asdfgh', 'qwertyuiop', 'zxcv', 'bcdfg' (no vowel), 'zzzz' (one letter repeated): typed to get past the box, not a name."""
    w = word.lower()
    if len(w) >= 4 and any(w in row or w[::-1] in row for row in _KEYBOARD_ROWS):
        return True
    if len(w) >= 3 and len(set(w)) == 1:
        return True
    return len(w) >= 4 and not any(c in "aeiouy" for c in w)


def _clamp_text(val: str, max_len: int) -> str:
    return (val or "").strip()[:max_len]


def _letters_only_text(val: str, max_len: int) -> str:
    """Strictly allows English letters (A-Z, a-z) and single spaces; blocks digits and symbols."""
    cleaned = re.sub(r"[^A-Za-z ]+", "", val or "")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).lstrip()
    return cleaned[:max_len]


def _is_valid_applicant_name(val: str) -> bool:
    """FIX: it used to clean the text first and then judge the clean copy, so 'Rahul123' counted as valid ('Rahul')."""
    clean = _letters_only_text(val, 25).strip()
    if re.sub(r"\s+", " ", str(val or "").strip()) != clean:
        return False
    if len(clean) < 2:
        return False
    lower = clean.lower()
    if lower in DUMMY_NAME_TOKENS:
        return False
    compact = lower.replace(" ", "")
    if len(set(compact)) <= 1:
        return False
    words = lower.split()
    if all(w in DUMMY_NAME_TOKENS or (len(w) == 1 and len(words) == 1) for w in words):
        return False
    if any(_looks_like_keyboard_mash(w) for w in words):
        return False
    if len(words) > 1 and len(set(words)) == 1:      # "Name Name", "Ravi Ravi"
        return False
    if any(w in DUMMY_NAME_TOKENS for w in words) and len(words) <= 2:   # "Fake Name", "Test User", "hello hi"
        return False
    return True


def _is_valid_free_text(val: str) -> bool:
    letters = re.sub(r"[^A-Za-z]", "", str(val or ""))
    if len(letters) < 2:
        return False
    low = str(val).strip().lower()
    return low not in DUMMY_NAME_TOKENS and len(set(letters.lower())) > 1


def _digits_only(val: str, max_digits: int) -> str:
    return "".join(ch for ch in (val or "") if ch.isdigit())[:max_digits]


def _digits_to_int(val: str, max_digits: int) -> int:
    d = _digits_only(val, max_digits)
    return int(d) if d else 0


def _mc(n: int) -> int:
    """Widget max_chars with room for the commas, spaces and rupee sign people type ('1,80,000', 'Rs. 45,000/-').
    The OLD max_chars=7 counted those characters, so '1,80,000' was cut to '1,80,00' and saved as 18,000.
    _digits_only() still enforces the real digit limit."""
    return int(n) + 8


def _mobile_digits(val) -> str:
    """'+91 98471 23456', '098471 23456', '9847123456' -> '9847123456'. A number that is NOT 10 digits afterwards is kept as typed
    (up to 13 digits) so validation fails visibly instead of silently saving a truncated, wrong number."""
    return clean_mobile(str(val or ""))[:13]


def _ss_set(key: str, val) -> None:
    """Write a widget key only when it changed, and never crash if the widget was already drawn in this run
    (Streamlit raises StreamlitAPIException for that; the value is already held in the applicant dict anyway)."""
    try:
        if st.session_state.get(key) != val:
            st.session_state[key] = val
    except Exception:
        pass


def _is_unnatural_mobile(digits: str) -> bool:
    if len(digits) != 10 or not digits.isdigit():
        return True
    if digits[0] not in ("6", "7", "8", "9"):
        return True
    if len(set(digits)) <= 2:
        return True
    blocked_exact = {
        "9000000000", "8000000000", "7000000000", "6000000000",
        "1234567890", "0123456789", "9876543210", "0987654321",
        "9999666688", "1234512345", "1122334455", "9988776655",
        "9123456789", "9876501234", "9012345678",
    }
    if digits in blocked_exact:
        return True
    if any(digits.count(d) >= 6 for d in set(digits)):
        return True
    if digits[:2] * 5 == digits:
        return True
    for seq in ("0123456789", "9876543210"):
        for i in range(len(seq) - 4):
            if seq[i:i + 5] in digits:
                return True
    return False


def _is_valid_indian_pin(pin_digits: str) -> bool:
    if len(pin_digits) != 6 or not pin_digits.isdigit():
        return False
    if pin_digits[0] not in ("1", "2", "3", "4", "5", "6", "7", "8"):
        return False
    if len(set(pin_digits)) == 1:
        return False
    return True


def _progress_color_hex(pct: int) -> str:
    t = max(0.0, min(1.0, _safe_int(pct, 0, 0, 100) / 100.0))
    if t < 0.5:
        u = t / 0.5
        r = int(round(252 + (251 - 252) * u))
        g = int(round(165 + (191 - 165) * u))
        b = int(round(165 + (36 - 165) * u))
    else:
        u = (t - 0.5) / 0.5
        r = int(round(251 + (16 - 251) * u))
        g = int(round(191 + (185 - 191) * u))
        b = int(round(36 + (129 - 36) * u))
    return f"#{r:02X}{g:02X}{b:02X}"


def _get_total_emi_amount(s: dict) -> int:
    if s.get("s_has_emi") != "Yes":
        return 0
    rows = s.get("s_emi_items") or []
    return sum(_digits_to_int(item.get("amount", ""), 7) for item in rows)


def _clear_emi_widget_keys():
    for k_del in list(st.session_state.keys()):
        if k_del.startswith(("in_emi_amt_", "in_emi_tenor_", "in_emi_lender_")):
            st.session_state.pop(k_del, None)


def _sync_widget_state_to_session(s: dict):
    """Synchronizes active widget values so progress, validation, and reset reflect live state."""
    if "in_s_name" in st.session_state:
        cleaned = _letters_only_text(st.session_state["in_s_name"], 25)
        _ss_set("in_s_name", cleaned)
        s["s_name"] = cleaned
    if "in_s_mobile" in st.session_state:
        cleaned = _mobile_digits(st.session_state["in_s_mobile"])
        _ss_set("in_s_mobile", cleaned)
        s["s_mobile"] = cleaned
    if "in_s_age" in st.session_state:
        picked = st.session_state["in_s_age"]
        s["s_age"] = int(picked) if picked not in ("", None) else None
    if "in_s_state" in st.session_state:
        s["s_state"] = st.session_state["in_s_state"]
    if "in_s_pin" in st.session_state:
        cleaned = _digits_only(st.session_state["in_s_pin"], 6)
        _ss_set("in_s_pin", cleaned)
        s["s_pin"] = cleaned
    if "in_s_location" in st.session_state:
        cleaned = _letters_only_text(st.session_state["in_s_location"], 20)
        _ss_set("in_s_location", cleaned)
        s["s_location"] = cleaned
    if "in_s_nri" in st.session_state:
        s["s_nri"] = bool(st.session_state["in_s_nri"])
    if "in_s_emp_type" in st.session_state:
        s["s_emp_type"] = st.session_state["in_s_emp_type"]
    if "in_s_product" in st.session_state:
        s["s_product"] = st.session_state["in_s_product"]
    if "in_s_purpose" in st.session_state:
        s["s_purpose"] = st.session_state["in_s_purpose"]
    if "in_s_other_purpose" in st.session_state:
        cleaned = _clamp_text(st.session_state["in_s_other_purpose"], 80)
        _ss_set("in_s_other_purpose", cleaned)
        s["s_other_purpose"] = cleaned
    if "in_lp_collateral_val" in st.session_state:
        cleaned = _digits_only(st.session_state["in_lp_collateral_val"], 9)
        _ss_set("in_lp_collateral_val", cleaned)
        s["lp_collateral_val"] = cleaned

    if "in_s_sal_net" in st.session_state:
        cleaned = _digits_only(st.session_state["in_s_sal_net"], 7)
        _ss_set("in_s_sal_net", cleaned)
        s["s_sal_net"] = cleaned
    if "in_s_sal_mode" in st.session_state:
        s["s_sal_mode"] = st.session_state["in_s_sal_mode"]
    if "in_s_employer_category" in st.session_state:
        s["s_employer_category"] = st.session_state["in_s_employer_category"]
    if "in_s_work_exp_yrs" in st.session_state:
        s["s_work_exp_yrs"] = st.session_state["in_s_work_exp_yrs"]
    if s.get("s_emp_type") == "Salaried" and "in_s_emi_desired_tenure_sal" in st.session_state:
        s["s_emi_desired_tenure"] = st.session_state["in_s_emi_desired_tenure_sal"]

    if "in_s_biz_vintage" in st.session_state:
        cleaned = _digits_only(st.session_state["in_s_biz_vintage"], 3)
        if cleaned and int(cleaned) > 100:
            cleaned = "100"
        _ss_set("in_s_biz_vintage", cleaned)
        s["s_biz_vintage"] = cleaned
    if "in_s_biz_inc_mode" in st.session_state:
        s["s_biz_inc_mode"] = st.session_state["in_s_biz_inc_mode"]
    if s.get("s_emp_type") == "Business" and "in_s_emi_desired_tenure_biz" in st.session_state:
        s["s_emi_desired_tenure"] = st.session_state["in_s_emi_desired_tenure_biz"]

    for w_key, s_key, max_d in [
        ("in_y1", "s_itr_y1_pat", 8),
        ("in_y2", "s_itr_y2_pat", 8),
        ("in_q1", "s_gst_q1", 8),
        ("in_q2", "s_gst_q2", 8),
        ("in_gm", "s_gst_margin_pct", 2),
        ("in_bc", "s_bank_credits_annual", 9),
        ("in_mi", "s_cash_monthly_inc", 7),
        ("in_me", "s_cash_monthly_exp", 7),
        ("in_dp", "s_cash_daily_profit", 7),
        ("in_dd", "s_cash_days_per_month", 2),
    ]:
        if w_key in st.session_state:
            cleaned = _digits_only(st.session_state[w_key], max_d)
            _ss_set(w_key, cleaned)
            s[s_key] = cleaned

    if "in_cv" in st.session_state:
        s["s_cash_verified"] = st.session_state["in_cv"]
    if "in_s_has_emi" in st.session_state and st.session_state["in_s_has_emi"] in ("No", "Yes"):
        s["s_has_emi"] = st.session_state["in_s_has_emi"]

    emi_rows = list(s.get("s_emi_items") or [])
    for idx_e, item_e in enumerate(emi_rows):
        amt_k = f"in_emi_amt_{idx_e}"
        ten_k = f"in_emi_tenor_{idx_e}"
        lnd_k = f"in_emi_lender_{idx_e}"
        if amt_k in st.session_state:
            c_amt = _digits_only(st.session_state[amt_k], 7)
            _ss_set(amt_k, c_amt)
            item_e["amount"] = c_amt
        if ten_k in st.session_state:
            item_e["tenor"] = st.session_state[ten_k]
        if lnd_k in st.session_state:
            c_lnd = _letters_only_text(st.session_state[lnd_k], 25)
            _ss_set(lnd_k, c_lnd)
            item_e["lender"] = c_lnd
    if emi_rows:
        s["s_emi_items"] = emi_rows

    if "in_dpdp_consent" in st.session_state:
        s["dpdp_consent"] = bool(st.session_state["in_dpdp_consent"])


# ---------------------------------------------------------
# STYLING & PROPORTIONALLY CENTERED WHITE TOP LOGO BAR
# ---------------------------------------------------------

if "--test" not in sys.argv:
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap');

        html, body, [class*="css"], .stApp {
            font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, sans-serif !important;
            color: #FFFFFF !important;
        }

        .stApp {
            background:
                radial-gradient(circle at 85% 15%, rgba(0, 178, 142, 0.24) 0%, rgba(0, 178, 142, 0) 42%),
                radial-gradient(circle at 15% 85%, rgba(56, 189, 248, 0.14) 0%, rgba(56, 189, 248, 0) 45%),
                linear-gradient(165deg, #021222 0%, #03274A 55%, #042E57 100%) !important;
        }

        .block-container {
            padding-top: 0.6rem !important;
            padding-bottom: 2.5rem !important;
            max-width: 1180px;
        }

        /* Pure white top bar with logo proportionally centered to the bar height & width */
        .lq-topbar-card {
            position: relative;
            overflow: hidden;
            width: 100%;
            max-width: 1180px;
            height: 116px;
            min-height: 116px;
            margin: 0 auto 0.75rem auto;
            padding: 10px 1.25rem;
            background: #FFFFFF !important;
            background-color: #FFFFFF !important;
            border-radius: 14px;
            box-shadow: 0 8px 22px rgba(0, 0, 0, 0.34);
            border: 1px solid #E2E8F0;
            border-bottom: 3.5px solid #00B28E;
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            box-sizing: border-box;
        }

        .lq-topbar-card::after {
            content: "";
            position: absolute;
            left: 0;
            bottom: 0;
            width: 100%;
            height: 3.5px;
            background: linear-gradient(90deg, #03274A 0%, #00B28E 50%, #00E5B8 100%);
            background-size: 200% 100%;
            animation: lqBarPulse 4s ease-in-out infinite;
        }

        @keyframes lqBarPulse {
            0% { background-position: 0% 50%; }
            50% { background-position: 100% 50%; }
            100% { background-position: 0% 50%; }
        }

        .lq-logo-center {
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            width: 100% !important;
            height: 100% !important;
            margin: 0 auto !important;
            padding: 0 !important;
            background: #FFFFFF !important;
        }

        .lq-identity-lock {
            display: inline-flex !important;
            align-items: center !important;
            justify-content: center !important;
            width: auto;
            max-width: 100%;
            height: 82%;
            max-height: 88px;
            gap: 10px;
            line-height: 1;
            margin: auto !important;
            padding: 0 !important;
            background: #FFFFFF !important;
        }

        .lq-logo-img {
            height: 100% !important;
            max-height: 88px !important;
            width: auto !important;
            max-width: min(460px, 84vw) !important;
            object-fit: contain !important;
            object-position: center center !important;
            display: block !important;
            margin: auto !important;
            background: #FFFFFF !important;
        }

        .lq-svg-mark {
            width: 40px;
            height: 40px;
            flex: none;
        }

        .lq-wordmark-box {
            font-size: clamp(1.85rem, 3.2vw, 2.45rem);
            font-weight: 800;
            letter-spacing: -0.04em;
            line-height: 1;
            text-align: center;
        }

        .lq-wordmark-box .w1 { color: #03274A !important; }
        .lq-wordmark-box .w2 { color: #009E7E !important; }

        /* Round icon buttons on Welcome & Strip */
        [class*="st-key-welcome_icon_"] button,
        [class*="st-key-strip_btn_"] button {
            width: 64px !important;
            height: 64px !important;
            min-width: 64px !important;
            max-width: 64px !important;
            min-height: 64px !important;
            max-height: 64px !important;
            border-radius: 50% !important;
            padding: 0 !important;
            margin: 0 auto !important;
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            background: linear-gradient(145deg, #FFFFFF 0%, #E6FFFA 100%) !important;
            border: 2px solid #00E5B8 !important;
            box-shadow: 0 8px 18px rgba(0, 0, 0, 0.32) !important;
        }

        [class*="st-key-welcome_icon_"] button p,
        [class*="st-key-strip_btn_"] button p {
            font-size: 1.5rem !important;
            line-height: 1 !important;
            margin: 0 !important;
            color: #03274A !important;
        }

        /* Clickable text label under each Welcome icon redirecting to that module */
        [class*="st-key-welcome_lbl_"] button {
            background: transparent !important;
            border: none !important;
            box-shadow: none !important;
            min-height: 30px !important;
            height: auto !important;
            padding: 2px 6px !important;
            margin: 4px auto 10px auto !important;
            width: auto !important;
        }

        [class*="st-key-welcome_lbl_"] button p {
            font-size: 0.84rem !important;
            font-weight: 700 !important;
            color: #FFFFFF !important;
            margin: 0 !important;
            line-height: 1.25 !important;
        }

        [class*="st-key-welcome_lbl_"] button:hover p {
            color: #00E5B8 !important;
            text-decoration: underline;
        }

        .lq-icon-cap {
            text-align: center;
            font-size: 0.78rem;
            font-weight: 700;
            margin-top: 6px;
            margin-bottom: 10px;
            color: #FFFFFF !important;
        }

        /* Module bar matching Home button bar design */
        .lq-module-title-bar {
            background: linear-gradient(145deg, #043663 0%, #021C36 100%);
            border: 1.5px solid rgba(255, 255, 255, 0.22);
            border-radius: 12px;
            padding: 0 14px;
            height: 44px;
            min-height: 44px;
            display: flex;
            align-items: center;
            color: #FFFFFF !important;
            font-weight: 700;
            font-size: 0.96rem;
            box-shadow: 0 6px 16px rgba(0, 0, 0, 0.28);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }

        .lq-inapp-banner {
            background: #FEF3C7;
            border: 1.5px solid #F59E0B;
            color: #78350F !important;
            border-radius: 12px;
            padding: 0.65rem 0.9rem;
            font-size: 0.84rem;
            font-weight: 600;
            margin-bottom: 0.75rem;
        }
        .lq-inapp-banner strong { color: #78350F !important; }

        /* Progress bar + % box + Refresh box all sharing identical height, border & dark card styling */
        .soft-sticky-bar {
            background: linear-gradient(145deg, #043663 0%, #021C36 100%);
            border: 1.5px solid rgba(255, 255, 255, 0.24);
            border-radius: 12px;
            padding: 0 14px;
            box-shadow: 0 8px 20px rgba(0, 0, 0, 0.35);
            min-height: 48px;
            height: 48px;
            width: 100%;
            box-sizing: border-box;
            display: flex;
            flex-direction: column;
            justify-content: center;
        }
        .soft-prog-track {
            width: 100%;
            height: 11px;
            background: rgba(255, 255, 255, 0.16);
            border-radius: 999px;
            overflow: hidden;
        }
        .soft-prog-fill {
            height: 100%;
            border-radius: 999px;
            transition: width 0.28s ease, background-color 0.28s ease;
        }

        .soft-mistakes-panel {
            background: rgba(248, 113, 113, 0.2);
            border: 1.5px solid rgba(252, 165, 165, 0.85);
            border-radius: 12px;
            padding: 0.6rem 0.9rem;
            color: #FECACA !important;
            font-size: 0.84rem;
            margin: 0.45rem 0 0.85rem 0;
            box-shadow: 0 8px 20px rgba(0, 0, 0, 0.35);
        }
        .soft-mistakes-panel ul {
            margin: 0.25rem 0 0 1rem;
            padding: 0;
        }
        .soft-mistakes-panel li {
            color: #FECACA !important;
            margin-bottom: 0.15rem;
        }

        .st-key-progress_pct_btn button,
        .st-key-progress_refresh_btn button {
            height: 48px !important;
            min-height: 48px !important;
            max-height: 48px !important;
            border-radius: 12px !important;
            padding: 0 8px !important;
            display: flex !important;
            align-items: center !important;
            justify-content: center !important;
            background: linear-gradient(145deg, #043663 0%, #021C36 100%) !important;
            border: 1.5px solid rgba(255, 255, 255, 0.24) !important;
            box-shadow: 0 8px 20px rgba(0, 0, 0, 0.35) !important;
        }

        .st-key-progress_pct_btn button p {
            color: #FFFFFF !important;
            font-size: 0.95rem !important;
            font-weight: 800 !important;
            line-height: 1 !important;
            margin: 0 !important;
        }

        .st-key-progress_refresh_btn button:hover {
            border-color: #00E5B8 !important;
        }

        .st-key-progress_refresh_btn button p {
            color: #00E5B8 !important;
            font-size: 1.3rem !important;
            font-weight: 800 !important;
            line-height: 1 !important;
            margin: 0 !important;
        }

        .req-star {
            color: #FCA5A5 !important;
            font-size: 1.38rem !important;
            font-weight: 800 !important;
            line-height: 1;
            vertical-align: middle;
            display: inline-block;
            margin-left: 2px;
        }

        .stApp label, .stApp label p,
        div[data-testid="stWidgetLabel"] p, div[data-testid="stWidgetLabel"] label,
        div[data-testid="stRadio"] label p, div[data-testid="stRadio"] div[role="radiogroup"] label,
        div[data-testid="stCheckbox"] label p, div[data-testid="stCaptionContainer"] p,
        .stMarkdown p, .stMarkdown h1, .stMarkdown h2, .stMarkdown h3, .stMarkdown h4, .stMarkdown li, .stMarkdown span {
            color: #FFFFFF !important;
        }

        .white-card, .white-card p, .white-card h2, .white-card h3, .white-card h4, .white-card li, .white-card span {
            color: #03274A !important;
        }
        .white-card {
            background: #FFFFFF !important;
            border-radius: 16px;
            padding: 1.15rem 1.3rem;
            border: 1px solid #E2E8F0;
            box-shadow: 0 12px 28px rgba(0, 0, 0, 0.24);
            margin-bottom: 1rem;
        }

        div[data-baseweb="select"] > div,
        div[data-baseweb="input"] > div,
        input[type="number"], input[type="text"], input[type="password"] {
            background-color: #FFFFFF !important;
            color: #03274A !important;
            border: 1.5px solid #CBD5E1 !important;
            border-radius: 11px !important;
            font-weight: 600 !important;
        }
        div[data-baseweb="select"] span, div[data-baseweb="select"] div, div[data-baseweb="input"] input {
            color: #03274A !important;
        }
        button[data-testid="stNumberInputStepDown"], button[data-testid="stNumberInputStepUp"] {
            background-color: #F1F5F9 !important;
            color: #03274A !important;
        }

        .stButton > button[kind="primary"],
        .stDownloadButton > button {
            background: linear-gradient(135deg, #00B28E 0%, #009476 100%) !important;
            color: #FFFFFF !important;
            border: none !important;
            border-radius: 12px !important;
            font-weight: 700 !important;
            min-height: 46px !important;
        }
        .stButton > button[kind="primary"] p,
        .stDownloadButton > button p { color: #FFFFFF !important; }
        .stButton > button[kind="secondary"] {
            background: #FFFFFF !important;
            color: #03274A !important;
            border: 1.5px solid #CBD5E1 !important;
            border-radius: 12px !important;
            font-weight: 700 !important;
            min-height: 44px !important;
        }
        .stButton > button[kind="secondary"] p { color: #03274A !important; }

        .soft-hero-banner {
            background: linear-gradient(135deg, #03274A 0%, #063C6F 100%);
            border: 2px solid #00E5B8;
            border-radius: 20px;
            padding: 1.3rem 1.4rem;
            margin-bottom: 1rem;
        }
        .soft-hero-amt {
            font-size: 2.15rem;
            font-weight: 800;
            color: #00E5B8 !important;
            margin: 0.2rem 0 0.4rem 0;
        }

        .offer-box {
            background: #FFFFFF;
            border: 1.5px solid #CBD5E1;
            border-left: 5px solid #00B28E;
            border-radius: 14px;
            padding: 0.85rem 1rem;
            margin-bottom: 0.65rem;
            color: #03274A !important;
        }
        .offer-box strong { color: #03274A !important; }

        div[data-testid="stMetric"] {
            background-color: #FFFFFF !important;
            border: 1px solid #CBD5E1 !important;
            border-top: 4px solid #00B28E !important;
            padding: 0.75rem 0.9rem;
            border-radius: 14px;
        }
        div[data-testid="stMetric"] label, div[data-testid="stMetric"] label p {
            color: #475569 !important;
            font-weight: 700 !important;
        }
        div[data-testid="stMetric"] div[data-testid="stMetricValue"] {
            color: #03274A !important;
            font-weight: 800 !important;
        }

        @media (max-width: 768px) {
            .lq-topbar-card {
                padding: 8px 0.75rem;
                min-height: 80px;
                height: 80px;
                margin-bottom: 0.55rem;
            }
            .lq-identity-lock {
                height: 78%;
                max-height: 58px;
            }
            .lq-logo-img {
                height: 100% !important;
                max-height: 58px !important;
                max-width: 84vw !important;
            }
            .lq-svg-mark { width: 34px; height: 34px; }
            .lq-wordmark-box { font-size: 1.65rem; }
            .lq-module-title-bar { font-size: 0.85rem; padding: 0 10px; }
            .soft-hero-amt { font-size: 1.65rem; }
            [class*="st-key-welcome_icon_"] button,
            [class*="st-key-strip_btn_"] button {
                width: 54px !important;
                height: 54px !important;
                min-width: 54px !important;
                max-width: 54px !important;
                min-height: 54px !important;
                max-height: 54px !important;
            }
        }

        /* Accessibility: keep the pulsing top bar still for people who ask for reduced motion */
        @media (prefers-reduced-motion: reduce) {
            *, *::before, *::after {
                animation-duration: 0.001ms !important;
                animation-iteration-count: 1 !important;
                transition-duration: 0.001ms !important;
                scroll-behavior: auto !important;
            }
        }

        /* Accessibility: a clearly visible ring for keyboard users on every control (WCAG 2.4.7). Mouse clicks do not show it. */
        .stApp button:focus-visible,
        .stApp a:focus-visible,
        .stApp [role="button"]:focus-visible,
        .stApp [role="tab"]:focus-visible,
        .stApp summary:focus-visible,
        .stApp input:focus-visible,
        .stApp textarea:focus-visible,
        .stApp [data-baseweb="select"] input:focus-visible,
        .stApp [data-baseweb="select"] > div:focus-within {
            outline: 3px solid #5EEAD4 !important;
            outline-offset: 2px !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    # loaniq signature look (tokens, background, calmer layout). Loaded AFTER the older rules so it wins.
    st.markdown(brand.full_css(), unsafe_allow_html=True)


def _read_utm_from_query() -> dict[str, str]:
    try:
        qp = st.query_params
    except Exception:
        return {}
    keys = ["utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term", "fbclid", "igshid"]
    out = {}
    for k in keys:
        val = qp.get(k, "")
        if isinstance(val, list):
            val = val[0] if val else ""
        out[k] = _clamp_text(str(val), 80)
    if not out.get("utm_source"):
        if out.get("igshid"):
            out["utm_source"] = "instagram"
        elif out.get("fbclid"):
            out["utm_source"] = "meta_ads"
    return out


utm_init = _read_utm_from_query()

DEFAULT_STATE = {
    "active_tab": "welcome",
    "show_module_strip": False,
    "soft_completed": False,
    "hard_completed": False,
    "alert_msg": "",
    "soft_click_errors": [],
    "soft_submitted_once": False,
    "owner_authenticated": False,
    "dpdp_consent": False,
    "utm_source": utm_init.get("utm_source", ""),
    "utm_medium": utm_init.get("utm_medium", ""),
    "utm_campaign": utm_init.get("utm_campaign", ""),
    "utm_content": utm_init.get("utm_content", ""),
    "utm_term": utm_init.get("utm_term", ""),
    "s_name": "",
    "s_mobile": "",
    "s_state": "",
    "s_pin": "",
    "s_location": "",
    "s_nri": False,
    "s_age": None,
    "s_emp_type": "",
    "s_employer_category": "",
    "s_work_exp_yrs": "",
    "s_product": "",
    "s_purpose": "",
    "s_other_purpose": "",
    "s_sal_net": "",
    "s_sal_mode": "",
    "s_biz_vintage": "",
    "s_biz_inc_mode": "",
    "s_itr_y1_pat": "",
    "s_itr_y2_pat": "",
    "s_gst_q1": "",
    "s_gst_q2": "",
    "s_gst_margin_pct": "",
    "s_bank_credits_annual": "",
    "s_cash_monthly_inc": "",
    "s_cash_monthly_exp": "",
    "s_cash_daily_profit": "",
    "s_cash_days_per_month": "",
    "s_cash_verified": "",
    "s_has_emi": "",
    "s_emi_items": [{"amount": "", "tenor": "", "lender": ""}],
    "s_emi_desired_tenure": "",
    "lp_collateral_val": "",
    "lp_monthly_savings": "",
    "lp_credit_band": "750+ (Prime)",
    "hide_offer_details": False,
}

for k, v in DEFAULT_STATE.items():
    if k not in st.session_state:
        st.session_state[k] = [dict(x) for x in v] if isinstance(v, list) else v

if "soft_result" not in st.session_state:
    st.session_state["soft_result"] = None
if "hard_result" not in st.session_state:
    st.session_state["hard_result"] = None
if "bq_bundle" not in st.session_state:
    st.session_state["bq_bundle"] = None


def _reset_applicant_session():
    preserve_keys = {"leads_df", "owner_authenticated", "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term"}
    for k, v in DEFAULT_STATE.items():
        if k not in preserve_keys:
            st.session_state[k] = [dict(x) for x in v] if isinstance(v, list) else v
    for w_key in [
        "in_s_name", "in_s_mobile", "in_s_age", "in_s_state", "in_s_pin",
        "in_s_location", "in_s_nri", "in_s_emp_type", "in_s_product",
        "in_s_purpose", "in_s_other_purpose", "in_lp_collateral_val",
        "in_s_sal_net", "in_s_sal_mode", "in_s_employer_category",
        "in_s_work_exp_yrs", "in_s_emi_desired_tenure_sal",
        "in_s_biz_vintage", "in_s_biz_inc_mode", "in_s_emi_desired_tenure_biz",
        "in_y1", "in_y2", "in_q1", "in_q2", "in_gm", "in_bc",
        "in_mi", "in_me", "in_dp", "in_dd", "in_cv", "in_s_has_emi",
        "in_dpdp_consent",
    ]:
        st.session_state.pop(w_key, None)
    _clear_emi_widget_keys()
    for k_extra in [k for k in list(st.session_state.keys()) if str(k).startswith(("ci_", "doc_"))]:
        st.session_state.pop(k_extra, None)
    st.session_state["soft_result"] = None
    st.session_state["soft_result_data"] = None
    st.session_state["hard_result"] = None
    st.session_state["hard_result_data"] = None
    st.session_state["hard_checklist_state"] = {}
    st.session_state["bq_bundle"] = None


_LEAD_DB_NAME = "loaniq_leads.db"
_STORE_HEALTH: dict[str, str] = {}


@st.cache_resource(show_spinner=False)
def _lead_store() -> SqliteLeadStore:
    """Local, concurrency-safe lead table (SQLite, WAL). Always written, even when Google Sheets / Supabase are on, so a cloud
    outage never loses a lead. The old read-whole-xlsx / overwrite-whole-xlsx fallback lost leads when two visitors submitted
    at the same moment; an existing workbook is imported ONCE so earlier leads are kept."""
    store = SqliteLeadStore(_get_leads_path().parent / _LEAD_DB_NAME, LEAD_COLUMNS)
    try:
        old = _get_leads_path()
        if old.exists():
            old_df = pd.read_excel(old, sheet_name="Leads")
            rows = [{k: ("" if pd.isna(v) else v) for k, v in r.items()} for r in old_df.to_dict("records")]
            store.import_once("legacy_xlsx", rows)
    except Exception:
        pass
    return store


def _load_leads_df() -> pd.DataFrame:
    """Owner view. Google Sheets is the master when configured; otherwise the local SQLite table."""
    ws = _get_gsheet_worksheet()
    if ws is not None:
        try:
            records = ws.get_all_records()
            if records:
                return pd.DataFrame(records)
        except Exception as exc:
            _STORE_HEALTH["gsheet_read"] = f"{type(exc).__name__}"
    try:
        return pd.DataFrame(_lead_store().rows(), columns=LEAD_COLUMNS)
    except Exception:
        return pd.DataFrame(columns=LEAD_COLUMNS)


def _cell(v):
    return xl_safe(v) if isinstance(v, str) else v


LEAD_BREAKDOWNS = (("Stage", "Stage"), ("Product", "Product"), ("Employment_Type", "Employment type"),
                   ("UTM_Source", "Source"), ("Status", "Status"))
_SHEET_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,80}$")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,120}$")


def _leads_summary(df, today=None) -> dict:
    """Owner dashboard numbers. Pure and forgiving: a missing column, blank cell or text number never raises."""
    out = {"total": 0, "unique_mobiles": 0, "today": 0, "last7": 0, "last30": 0,
           "consent_pct": 0.0, "avg_eligible": 0, "breakdowns": {}}
    if not isinstance(df, pd.DataFrame) or df.empty:
        return out
    today = today or datetime.now().date()
    out["total"] = int(len(df))
    if "Mobile" in df.columns:
        mob = df["Mobile"].astype(str).str.replace(r"\D", "", regex=True)
        out["unique_mobiles"] = int(mob[mob.str.len() == 10].nunique())
    if "Timestamp" in df.columns:
        when = pd.to_datetime(df["Timestamp"].astype(str).str[:10], errors="coerce")
        days = (pd.Timestamp(today) - when).dt.days
        out["today"] = int((days == 0).sum())
        out["last7"] = int(((days >= 0) & (days < 7)).sum())
        out["last30"] = int(((days >= 0) & (days < 30)).sum())
    if "DPDP_Consent" in df.columns:
        out["consent_pct"] = float((df["DPDP_Consent"].astype(str).str.strip().str.lower() == "yes").mean() * 100.0)
    if "Eligible_Loan_INR" in df.columns:
        amt = pd.to_numeric(df["Eligible_Loan_INR"], errors="coerce")
        amt = amt[amt > 0]
        out["avg_eligible"] = int(amt.mean()) if len(amt) else 0
    for col, label in LEAD_BREAKDOWNS:
        if col in df.columns:
            vals = df[col].fillna("").astype(str).str.strip()
            counts = vals[vals != ""].value_counts().head(10)
            out["breakdowns"][label] = {str(k): int(v) for k, v in counts.items()}
    return out


def _gsheet_setup_check() -> dict:
    """What the owner needs to see to finish the Google Sheet link. Never returns the private key."""
    sid = str(_get_secret("LOANIQ_GSHEET_ID", "") or "").strip()
    raw = _get_secret("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    email, json_ok = "", False
    if raw:
        try:
            data = json.loads(raw)
            json_ok = isinstance(data, dict) and bool(data.get("private_key")) and bool(data.get("client_email"))
            mail = str(data.get("client_email", "")) if isinstance(data, dict) else ""
            email = mail if _EMAIL_RE.match(mail) else ""
        except Exception:
            json_ok = False
    return {
        "gspread": bool(HAS_GSPREAD),
        "id_set": bool(sid), "id_valid": bool(_SHEET_ID_RE.match(sid)),
        "json_set": bool(raw), "json_valid": json_ok, "client_email": email,
        "sheet_url": f"https://docs.google.com/spreadsheets/d/{sid}" if _SHEET_ID_RE.match(sid) else "",
        "connected": _get_gsheet_worksheet() is not None if (sid and raw) else False,
    }


def _owner_link_present() -> bool:
    """The vault is drawn only when the address ends with ?owner=... (or the owner is already signed in)."""
    try:
        return "owner" in st.query_params
    except Exception:
        return False


def _record_lead(
    stage_label: str,
    s: dict,
    eligible_amt: int = 0,
    tenure_yrs: int = 0,
    emi_est: int = 0,
    status: str = "",
) -> pd.DataFrame:
    purpose_disp = (
        f"Others ({_clamp_text(s.get('s_other_purpose', ''), 80)})"
        if s.get("s_purpose") == "Others"
        else str(s.get("s_purpose", ""))
    )
    row = {
        "Timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "Stage": _clamp_text(stage_label, 40),
        "Name": _letters_only_text(str(s.get("s_name", "")), 25).strip(),
        "Mobile": clean_mobile(str(s.get("s_mobile", "")))[:10],
        "Age": _safe_int(s.get("s_age"), 0, 0, 75),
        "State": _clamp_text(str(s.get("s_state", "")), 50),
        "Pincode": _digits_only(str(s.get("s_pin", "")), 6),
        "Location": _letters_only_text(str(s.get("s_location", "")), 20).strip(),
        "NRI": "Yes" if s.get("s_nri") else "No",
        "Employment_Type": str(s.get("s_emp_type", "")),
        "Product": str(s.get("s_product", "")),
        "Purpose": _clamp_text(purpose_disp, 120),
        "Eligible_Loan_INR": _safe_int(eligible_amt, 0, 0, 10**12),
        "Tenure_Years": _safe_int(tenure_yrs, 0, 0, 40),
        "Indicative_EMI_INR": _safe_int(emi_est, 0, 0, 10**10),
        "Status": _clamp_text(status, 80),
        "DPDP_Consent": "Yes" if s.get("dpdp_consent") else "No",
        "UTM_Source": sanitize_tag(s.get("utm_source", "")) or "direct",
        "UTM_Medium": sanitize_tag(s.get("utm_medium", "")) or "none",
        "UTM_Campaign": sanitize_tag(s.get("utm_campaign", "")) or "none",
    }

    # Double-click / rerun guard: the same stage with the same numbers inside 2 minutes is one lead, not two.
    sig = (row["Stage"], row["Mobile"], row["Eligible_Loan_INR"], row["Status"])
    last = st.session_state.get("_last_lead_sig")
    now_ts = datetime.now().timestamp()
    if last and last[0] == sig and now_ts - last[1] < 120:
        return pd.DataFrame([row])
    st.session_state["_last_lead_sig"] = (sig, now_ts)

    try:
        _lead_store().add(row)
    except Exception as exc:
        _STORE_HEALTH["local"] = f"{type(exc).__name__}"

    ws = _get_gsheet_worksheet()
    if ws is not None:
        try:
            ws.append_row([_cell(row.get(col, "")) for col in LEAD_COLUMNS], value_input_option="RAW")
            _STORE_HEALTH.pop("gsheet_write", None)
        except Exception as exc:
            _STORE_HEALTH["gsheet_write"] = f"{type(exc).__name__}"

    if not _push_lead_to_supabase({k: _cell(v) for k, v in row.items()}):
        if _get_secret("SUPABASE_URL", "") and _get_secret("SUPABASE_KEY", ""):
            _STORE_HEALTH["supabase_write"] = "failed"
    st.session_state.pop("leads_df", None)   # owner view is re-read on demand
    return pd.DataFrame([row])


# ---------------------------------------------------------
# MANDATORY CHECKS INCLUDING DPDP ACT CONSENT
# ---------------------------------------------------------

def _mandatory_field_checks(s: dict) -> list[tuple[str, bool, str]]:
    """Returns list of (field_key, is_valid, error_message) for mandatory fields only."""
    checks: list[tuple[str, bool, str]] = []

    raw_name_in = str(s.get("s_name", ""))
    name_clean = _letters_only_text(raw_name_in, 25).strip()
    checks.append((
        "name",
        raw_name_in.strip() == name_clean and _is_valid_applicant_name(name_clean),
        "Name: use English letters and spaces only (no numbers or symbols; at least 2 letters).",
    ))

    mob_digits = _mobile_digits(s.get("s_mobile", ""))
    checks.append((
        "mobile",
        len(mob_digits) == 10 and not _is_unnatural_mobile(mob_digits) and is_valid_mobile(mob_digits),
        "Mobile No.: enter a valid 10-digit Indian mobile starting with 6–9 (no repeated/sequence numbers).",
    ))

    age_raw = s.get("s_age")
    age_val = _safe_int(age_raw, 0) if age_raw not in (None, "") else 0
    checks.append((
        "age",
        age_raw not in (None, "") and 18 <= age_val <= 75,
        "Age: select an age between 18 and 75 years.",
    ))

    checks.append((
        "state",
        bool(str(s.get("s_state", "")).strip()),
        "State: select your state or union territory.",
    ))

    pin_digits = _digits_only(str(s.get("s_pin", "")), 6)
    checks.append((
        "pin",
        _is_valid_indian_pin(pin_digits),
        "Pincode: enter a valid 6-digit Indian pincode (digits only, starting with 1–8).",
    ))
    state_sel = str(s.get("s_state", "")).strip()
    if _is_valid_indian_pin(pin_digits) and state_sel and not bool(s.get("s_nri")):
        checks.append((
            "pin_state",
            pin_matches_state(pin_digits, state_sel),
            f"Pincode {pin_digits} does not belong to {state_sel}. Please check the state or the pincode (NRI applicants are exempt).",
        ))

    emp_type = str(s.get("s_emp_type", "")).strip()
    checks.append((
        "emp_type",
        emp_type in ("Salaried", "Business"),
        "Employment Type: select Salaried or Business.",
    ))

    checks.append((
        "product",
        bool(str(s.get("s_product", "")).strip()),
        "Product: select a loan product.",
    ))

    purpose_val = str(s.get("s_purpose", "")).strip()
    other_purp = _clamp_text(str(s.get("s_other_purpose", "")), 80)
    checks.append((
        "purpose",
        bool(purpose_val) and (purpose_val != "Others" or _is_valid_free_text(other_purp)),
        "Purpose of Loan: select a purpose (or enter at least 2 letters if 'Others' is chosen).",
    ))

    # ANTI-CHEAT: a Home Loan / LAP with no property value has no LTV ceiling, so any income story gave an unlimited amount.
    if str(s.get("s_product", "")).strip() in ("Home Loan", "LAP"):
        col_digits = _digits_only(str(s.get("lp_collateral_val", "")), 9)
        col_val = int(col_digits) if col_digits else 0
        checks.append((
            "collateral",
            100000 <= col_val <= 999999999,
            "Property / Collateral Value: enter the estimated market value (₹1,00,000 to ₹99,99,99,999). It is needed to cap a Home Loan / LAP.",
        ))

    if emp_type == "Salaried":
        sal_digits = _digits_only(str(s.get("s_sal_net", "")), 7)
        sal_val = int(sal_digits) if sal_digits else 0
        checks.append((
            "salary",
            len(sal_digits) >= 1 and 1000 <= sal_val <= 1500000,
            "Avg Net Monthly Salary: enter between ₹1,000 and ₹15,00,000. For a higher salary please speak to our advisor.",
        ))

        checks.append((
            "sal_mode",
            str(s.get("s_sal_mode", "")).strip() in ("Bank", "Cash"),
            "Salary Mode: select Bank or Cash.",
        ))

        checks.append((
            "emp_cat",
            str(s.get("s_employer_category", "")).strip() in ("MNC / Govt", "Pvt / Others"),
            "Employer Category: select MNC / Govt or Pvt / Others.",
        ))

        exp_yrs = _extract_leading_int(s.get("s_work_exp_yrs", ""), 0, 0, 50)
        checks.append((
            "exp",
            1 <= exp_yrs <= 50,
            "Work Experience: select years of experience.",
        ))

        checks.append((
            "desired_tenure",
            bool(str(s.get("s_emi_desired_tenure", "")).strip()),
            "Desired Tenure: select your desired loan tenure.",
        ))
    elif emp_type == "Business":
        bv_digits = _digits_only(str(s.get("s_biz_vintage", "")), 3)
        bv_val = int(bv_digits) if bv_digits else 0
        checks.append((
            "vintage",
            len(bv_digits) >= 1 and 1 <= bv_val <= 100,
            "Business Vintage: enter digits only between 1 and 100 years.",
        ))

        inc_mode = str(s.get("s_biz_inc_mode", "")).strip()
        checks.append((
            "biz_inc_mode",
            inc_mode in ("ITR", "GST", "Bank income", "Cash"),
            "Income Basis: select ITR, GST, Bank income, or Cash.",
        ))

        checks.append((
            "desired_tenure",
            bool(str(s.get("s_emi_desired_tenure", "")).strip()),
            "Desired Tenure: select your desired loan tenure.",
        ))

        if inc_mode == "ITR":
            y1_d = _digits_only(str(s.get("s_itr_y1_pat", "")), 8)
            y2_d = _digits_only(str(s.get("s_itr_y2_pat", "")), 8)
            inc_ok = (len(y1_d) >= 1 and int(y1_d) >= 1000) and (len(y2_d) >= 1 and int(y2_d) >= 1000)
            checks.append((
                "biz_income",
                inc_ok,
                "Year 1 PAT & Year 2 PAT: enter valid numeric amounts (digits only, ≥ ₹1,000 each).",
            ))
        elif inc_mode == "GST":
            q1_d = _digits_only(str(s.get("s_gst_q1", "")), 8)
            q2_d = _digits_only(str(s.get("s_gst_q2", "")), 8)
            gm_d = _digits_only(str(s.get("s_gst_margin_pct", "")), 2)
            gm_val = int(gm_d) if gm_d else 0
            inc_ok = (len(q1_d) >= 1 and int(q1_d) >= 1000) and (len(q2_d) >= 1 and int(q2_d) >= 1000) and (5 <= gm_val <= 95)
            checks.append((
                "biz_income",
                inc_ok,
                "Q1 Turnover (≥ ₹1,000), Q2 Turnover (≥ ₹1,000), and Margin (5–95%): enter valid numbers.",
            ))
        elif inc_mode == "Bank income":
            bc_d = _digits_only(str(s.get("s_bank_credits_annual", "")), 9)
            inc_ok = len(bc_d) >= 1 and int(bc_d) >= 10000
            checks.append((
                "biz_income",
                inc_ok,
                "Annual Bank Credits: enter valid numeric amount (digits only, ≥ ₹10,000).",
            ))
        elif inc_mode == "Cash":
            mi_d = _digits_only(str(s.get("s_cash_monthly_inc", "")), 7)
            dp_d = _digits_only(str(s.get("s_cash_daily_profit", "")), 7)
            dd_d = _digits_only(str(s.get("s_cash_days_per_month", "")), 2)
            mi_val = int(mi_d) if mi_d else 0
            dp_val = int(dp_d) if dp_d else 0
            dd_val = int(dd_d) if dd_d else 0
            cv_ok = str(s.get("s_cash_verified", "")).strip() in ("Yes", "No")
            math_sane = (dp_val * dd_val) <= (mi_val * 2 if mi_val > 0 else dp_val * dd_val)
            inc_ok = (
                (len(mi_d) >= 1 and mi_val >= 1000)
                and (len(dp_d) >= 1 and dp_val >= 50)
                and (1 <= dd_val <= 31)
                and cv_ok
                and math_sane
            )
            checks.append((
                "biz_income",
                inc_ok,
                "Cash Business Income: enter valid Monthly Income (≥ ₹1,000), Daily Profit (≥ ₹50), Days/Month (1–31), and Verification.",
            ))

    has_emi = str(s.get("s_has_emi", "")).strip()
    checks.append((
        "has_emi",
        has_emi in ("No", "Yes"),
        "Existing EMI Obligation: select No or Yes.",
    ))

    if has_emi == "Yes":
        emi_rows = s.get("s_emi_items") or []
        emi_ok = len(emi_rows) >= 1
        for item in emi_rows:
            amt_d = _digits_only(str(item.get("amount", "")), 7)
            tenor_v = str(item.get("tenor", "")).strip()
            if not (len(amt_d) >= 1 and int(amt_d) >= 100 and tenor_v in ("1 Year +", "< 1 Year")):
                emi_ok = False
                break
        checks.append((
            "emi_details",
            emi_ok,
            "EMI Amount & Remaining Tenure: enter numeric EMI (digits only, ≥ ₹100) and select Remaining Tenure on every row.",
        ))

    if has_emi == "Yes":
        checks.append((
            "emi_rows_cap",
            len(s.get("s_emi_items") or []) <= MAX_EMI_ROWS,
            f"Existing EMIs: at most {MAX_EMI_ROWS} rows are allowed. Combine small loans or remove rows.",
        ))

    # Cross-field "does the story make sense" checks (age vs experience / vintage, salary vs experience, EMI vs income)
    cross = {
        "age": age_val if age_raw not in (None, "") else None,
        "emp_type": emp_type,
        "work_exp_years": _extract_leading_int(s.get("s_work_exp_yrs", ""), 0, 0, 50) if emp_type == "Salaried" else None,
        "biz_vintage_years": _digits_to_int(str(s.get("s_biz_vintage", "")), 3) if emp_type == "Business" else None,
        "salary": _digits_to_int(str(s.get("s_sal_net", "")), 7) if emp_type == "Salaried" else None,
        "emp_cat": str(s.get("s_employer_category", "")).strip(),
        "existing_emi_total": _get_total_emi_amount(s),
        "income_hint": _digits_to_int(str(s.get("s_sal_net", "")), 7) if emp_type == "Salaried" else None,
    }
    for idx_c, msg_c in enumerate(cross_field_errors(cross)):
        if "advisor" in msg_c:      # salary ceiling is already reported by the salary check above
            continue
        checks.append((f"consistency_{idx_c}", False, msg_c))

    checks.append((
        "dpdp_consent",
        bool(s.get("dpdp_consent")),
        "Consent: tick the DPDP Act privacy & indicative eligibility consent box before submitting.",
    ))

    return checks


def collect_soft_mistakes(s: dict) -> list[str]:
    return [msg for _, ok, msg in _mandatory_field_checks(s) if not ok]


def calculate_soft_form_completion(s: dict) -> int:
    checks = _mandatory_field_checks(s)
    if not checks:
        return 0
    passed = sum(1 for _, ok, _ in checks if ok)
    return int(round((passed / len(checks)) * 100))


def _render_sticky_progress_and_mistakes(s: dict):
    pct = calculate_soft_form_completion(s)
    color_hex = _progress_color_hex(pct)

    if s.get("soft_submitted_once"):
        s["soft_click_errors"] = collect_soft_mistakes(s)

    active_mistakes = s.get("soft_click_errors") or []
    mistakes_html = ""
    if active_mistakes:
        lis = "".join(f"<li>{_esc(m)}</li>" for m in active_mistakes)
        mistakes_html = (
            f'<div class="soft-mistakes-panel">'
            f'<strong>Filling Error Notification — Fix to proceed ({len(active_mistakes)}):</strong>'
            f'<ul>{lis}</ul>'
            f'</div>'
        )

    with st.container(key="progrow"):
        bar_col, pct_col, ref_col = st.columns([6.4, 1.45, 1.25], vertical_alignment="center")
        with bar_col:
            st.markdown(
                f"""
                <div class="soft-sticky-bar">
                    <div class="soft-prog-track">
                        <div class="soft-prog-fill" style="width:{pct}%; background-color:{color_hex};"></div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with pct_col:
            st.button(
                f"{pct}%",
                key="progress_pct_btn",
                disabled=True,
                help="Live mandatory form completion percentage",
                **stretch(),
            )
        with ref_col:
            if st.button(
                "↻",
                key="progress_refresh_btn",
                help="Reset all form inputs and progress",
                **stretch(),
            ):
                _reset_applicant_session()
                st.rerun()

    if mistakes_html:
        st.markdown(mistakes_html, unsafe_allow_html=True)


def _render_top3_market_offers(top3_banks: list[dict], top3_nbfcs: list[dict]):
    c_bank, c_nbfc = st.columns(2)
    with c_bank:
        st.markdown("#### Top 3 Public / Private Banks")
        if top3_banks:
            for idx, r in enumerate(top3_banks[:3], start=1):
                lender_name = _esc(r.get("Lender", r.get("Bank / NBFC", f"Bank Offer #{idx}")))
                roi_val = _esc(r.get("ROI Range", r.get("ROI (%)", r.get("Min ROI (%)", "Data is not available"))))
                ten_val = _esc(r.get("Tenure", "Data is not available"))
                max_amt = _esc(r.get("Max Eligible Loan", r.get("Eligible Loan", "Data is not available")))
                foir_ltv = r.get("FOIR / LTV", "")
                extra_line = f" &nbsp;|&nbsp; FOIR/LTV: <strong>{_esc(foir_ltv)}</strong>" if foir_ltv else ""
                st.markdown(
                    f'<div class="offer-box"><strong>#{idx} {lender_name}</strong><br/>ROI: <strong>{roi_val}</strong> &nbsp;|&nbsp; Tenure: <strong>{ten_val}</strong>{extra_line}<br/>Eligible Loan: <strong>{max_amt}</strong></div>',
                    unsafe_allow_html=True,
                )
        else:
            st.info("Top-3 Bank benchmark slabs applied.")
    with c_nbfc:
        st.markdown("#### Top 3 NBFCs / HFCs")
        if top3_nbfcs:
            for idx, r in enumerate(top3_nbfcs[:3], start=1):
                lender_name = _esc(r.get("Lender", r.get("Bank / NBFC", f"NBFC Offer #{idx}")))
                roi_val = _esc(r.get("ROI Range", r.get("ROI (%)", r.get("Min ROI (%)", "Data is not available"))))
                ten_val = _esc(r.get("Tenure", "Data is not available"))
                max_amt = _esc(r.get("Max Eligible Loan", r.get("Eligible Loan", "Data is not available")))
                foir_ltv = r.get("FOIR / LTV", "")
                extra_line = f" &nbsp;|&nbsp; FOIR/LTV: <strong>{_esc(foir_ltv)}</strong>" if foir_ltv else ""
                st.markdown(
                    f'<div class="offer-box"><strong>#{idx} {lender_name}</strong><br/>ROI: <strong>{roi_val}</strong> &nbsp;|&nbsp; Tenure: <strong>{ten_val}</strong>{extra_line}<br/>Eligible Loan: <strong>{max_amt}</strong></div>',
                    unsafe_allow_html=True,
                )
        else:
            st.info("Top-3 NBFC benchmark slabs applied.")

def _md_plain(text, limit: int = 700) -> str:
    """Make workbook text safe for Streamlit markdown: no accidental ~strike~, $math$, *bold* or links."""
    t = re.sub(r"\s+", " ", bs_store._text_or_empty(text)).strip()[:limit]
    return re.sub(r"([\\`*_~$\[\]<>#|])", r"\\\1", t)


def _md_link(url: str) -> str:
    return str(url).replace("(", "%28").replace(")", "%29") if url else ""


def _mw_cell(v, fmt: str = "{:.2f}") -> str:
    if v is None or (isinstance(v, float) and v != v) or str(v).strip() in ("", "nan"):
        return "n/a"
    try:
        return fmt.format(float(v)) if fmt else str(v)
    except (TypeError, ValueError):
        return str(v)


def _render_market_watch_tab(mw_ctx: dict, s: dict) -> None:
    """Market Watch from the editable benchmark workbook: every parameter per lender, with date, source and confidence."""
    store = mw_ctx["benchmark_store"]
    st.markdown("### Market Watch: bank and NBFC benchmark")
    d = store.as_of
    days_old = (datetime.now().date() - d).days if d else None
    m1, m2, m3 = st.columns(3)
    m1.metric("Benchmark date", f"{d.day} {d:%b %Y}" if d else "not set")
    m2.metric("RBI repo rate", f"{store.repo_rate_pct:.2f}%")
    m3.metric("Lender rows", int(len(store.lenders)))
    if days_old is not None and days_old > 90:
        st.warning(f"This benchmark is {days_old} days old. Rates may have moved; treat every figure as out of date until it is refreshed.")
    st.info(store.meta.get("disclaimer") or "Indicative figures for comparison only. Confirm with the lender before relying on any figure.")
    if store.meta.get("rate_timing_note"):
        st.caption(_md_plain(store.meta["rate_timing_note"], 500))

    inv_default = {"Home Loan": "HL_PURCHASE", "LAP": "LAP", "Personal Loan": "PL", "Business Loan": "UBL"}
    present = [k for k in bs_store.PRODUCTS if (store.lenders["product"] == k).any()]
    want = inv_default.get(_normalize_product_key(s.get("s_product") or "Home Loan"), "HL_PURCHASE")
    pick = st.selectbox("Loan type", present, index=present.index(want) if want in present else 0,
                        format_func=lambda k: bs_store.PRODUCT_LABEL.get(k, k), key="mw_product_pick")
    who = st.radio("Lender type", ["All", "Banks", "NBFC / HFC"], horizontal=True, key="mw_lender_type")
    only_good = st.checkbox("Show only verified and likely rows", value=False, key="mw_only_trusted")

    sub = store.lenders[store.lenders["product"] == pick]
    if who == "Banks":
        sub = sub[sub["lender_type"] == "Bank"]
    elif who == "NBFC / HFC":
        sub = sub[sub["lender_type"] == "NBFC"]
    if only_good:
        sub = sub[sub["confidence"].isin(["verified", "likely"])]
    if sub.empty:
        st.info("No rows match these filters.")
    else:
        starts = sub["roi_min_pct"].dropna()
        k1, k2, k3 = st.columns(3)
        k1.metric("Lowest starting ROI", f"{starts.min():.2f}%" if len(starts) else "n/a")
        k2.metric("Median starting ROI", f"{starts.median():.2f}%" if len(starts) else "n/a")
        k3.metric("Highest ROI shown", f"{sub['roi_max_pct'].max():.2f}%" if sub["roi_max_pct"].notna().any() else "n/a")
        table = pd.DataFrame({
            "Lender": sub["lender"], "Type": sub["lender_type"],
            "ROI min %": sub["roi_min_pct"].map(_mw_cell), "ROI max %": sub["roi_max_pct"].map(_mw_cell),
            "LTV %": sub["ltv_max_pct"].map(lambda v: _mw_cell(v, "{:g}")),
            "Processing fee": [bs_store.short(n, 90) or bs_store.fmt_range(a, b) for n, a, b in zip(sub["pf_note"], sub["pf_min"], sub["pf_max"])],
            "Foreclosure (floating, individual)": [bs_store.compact_rule(x, 90) or "n/a" for x in sub["foreclosure_floating_individual"]],
            "Part-payment": [bs_store.compact_rule(x, 90) or "n/a" for x in sub["part_payment_rule"]],
            "Max tenure (yrs)": sub["max_tenure_yrs"].map(lambda v: _mw_cell(v, "{:g}")),
            "As of": [(bs_store._text_or_empty(a) or "n/a") + (" *" if st_ else "") for a, st_ in zip(sub["as_of_date"], sub["stale"])],
            "Source quality": sub["confidence"],
        }).reset_index(drop=True)
        try:
            st.dataframe(table, hide_index=True, **stretch(st.dataframe))
        except Exception:
            st.dataframe(table.astype(str), hide_index=True)
        st.caption("* older than 90 days at the benchmark date. n/a = not published or sources conflict (nothing is estimated). "
                   "verified = lender's own page; likely = comparison site or older page; unverified = conflicting or missing.")
        with st.expander("Notes and sources for each lender", expanded=False):
            for _, r in sub.iterrows():
                link = f" | [source]({_md_link(r['source_url'])})" if bs_store._text_or_empty(r["source_url"]) else ""
                st.markdown(f"**{_md_plain(r['lender'], 80)}** ({_md_plain(r['confidence'], 20)}, as of {_md_plain(r['as_of_date'], 20)}){link}")
                if bs_store._text_or_empty(r["notes"]):
                    st.caption(_md_plain(r["notes"], 900))

    with st.expander("RBI rules and rate environment", expanded=False):
        for title, grp in bs_store.rules_grouped(store):
            st.markdown(f"**{_md_plain(title, 60)}**")
            view = pd.DataFrame({"Item": grp["key"].astype(str).str.replace("_", " "), "Value": grp["value"].astype(str).replace("", "n/a"),
                                 "As of": grp["as_of_date"], "Source quality": grp["confidence"]}).reset_index(drop=True)
            try:
                st.dataframe(view, hide_index=True, **stretch(st.dataframe))
            except Exception:
                st.dataframe(view.astype(str), hide_index=True)
    with st.expander("FOIR norms used by the calculators, and what lenders publish", expanded=False):
        norms = store.foir_norms.rename(columns={"borrower_category": "Borrower", "slab": "Slab / method", "product": "Product",
                                                 "bank_foir_pct": "Banks %", "nbfc_foir_pct": "NBFC / HFC %"})[["Borrower", "Slab / method", "Product", "Banks %", "NBFC / HFC %"]]
        st.dataframe(norms, hide_index=True)
        st.caption("Published evidence (mostly 40-60% of income; no lender found publishes FOIR by income slab):")
        ev = store.foir_evidence[["category", "segment", "product", "lender_type", "foir_min_pct", "foir_max_pct", "income_recognised_pct", "basis", "confidence"]]
        st.dataframe(ev.astype(str).replace({"nan": ""}), hide_index=True)

    dl1, dl2 = st.columns(2)
    try:
        dl1.download_button("Download benchmark workbook (.xlsx)", data=Path(store.path).read_bytes(), file_name=bs_store.WORKBOOK_NAME,
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="mw_dl_xlsx")
    except Exception:
        pass
    pdf_file = _find_file(BENCHMARK_PDF_CANDIDATES)
    if pdf_file:
        try:
            dl2.download_button("Download benchmark report (PDF)", data=Path(pdf_file).read_bytes(), file_name=bs_store.PDF_NAME,
                                mime="application/pdf", key="mw_dl_pdf")
        except Exception:
            pass
    if s.get("owner_authenticated"):
        st.markdown("**Owner:** edit `loaniq_benchmarks.xlsx`, run `python build_benchmark.py check`, then `python build_benchmark.py pdf`, "
                    "and upload both files to GitHub. The app reloads within an hour, or press Reload above.")
        if store.warnings:
            st.warning(f"{len(store.warnings)} cell(s) in the workbook are ignored:\n\n" + "\n".join(f"- {_md_plain(w, 200)}" for w in store.warnings[:15]))


def calculate_soft_eligibility(s: dict, mw_bundle: dict) -> dict:
    age = _safe_int(s.get("s_age"), 25, 18, 75)
    state = str(s.get("s_state", "")).strip()
    pin = _digits_only(str(s.get("s_pin", "")), 6)
    is_nri = bool(s.get("s_nri", False))
    emp_type = "Business" if s.get("s_emp_type") == "Business" else "Salaried"
    prod_key = _normalize_product_key(s.get("s_product") or "Home Loan")

    blockers: list[str] = []
    red_alerts: list[str] = []
    flags: list[str] = []

    if state not in SERVICEABLE_STATES:
        blockers.append(f"State '{state or 'Unknown'}' is outside serviceable coverage.")
    if is_nri:
        flags.append(f"NRI applicant flagged ({pin or 'PIN pending'}) — NRI lending norms and POA/income verification apply.")

    mat_age_cap = _maturity_age_cap(prod_key, emp_type)
    age_runway_yrs = max(0, mat_age_cap - age)

    if emp_type == "Salaried":
        min_age = 25 if prod_key == "LAP" else 21
        if age < min_age or age > mat_age_cap:
            blockers.append(f"Salaried age {age} is outside {min_age}–{mat_age_cap} yrs window for {prod_key}.")
        stability_yrs = _extract_leading_int(s.get("s_work_exp_yrs", ""), 0, 0, 50)
        emp_cat = s.get("s_employer_category") or "MNC / Govt"
        req_stab = 1 if emp_cat == "MNC / Govt" else 2
        if stability_yrs < req_stab:
            flags.append(f"Work experience ({stability_yrs} yr) is below {req_stab}-yr benchmark for {emp_cat}.")
    else:
        min_age = 25 if prod_key == "LAP" else 23
        if age < min_age or age > mat_age_cap:
            blockers.append(f"Self-employed age {age} is outside {min_age}–{mat_age_cap} yrs window for {prod_key}.")
        stability_yrs = _digits_to_int(str(s.get("s_biz_vintage", "")), 3)
        req_stab = 3 if prod_key == "LAP" else 2
        if stability_yrs < req_stab:
            flags.append(f"Business vintage ({stability_yrs} yr) is below {req_stab}-yr benchmark for {prod_key}.")

    is_cash_mode = False
    cash_verified = str(s.get("s_cash_verified", "Yes")) == "Yes"
    income_quality_label = "Strong"
    income_quality_pts = 25

    if emp_type == "Salaried":
        raw_sal = Decimal(str(_digits_to_int(str(s.get("s_sal_net", "")), 7)))
        sal_mode = s.get("s_sal_mode") or "Bank"
        if sal_mode == "Cash":
            is_cash_mode = True
            monthly_income = min(raw_sal, Decimal("30000"))
            income_quality_pts = 10
            income_quality_label = "Thin-File (Cash Salary)"
            if raw_sal > Decimal("30000"):
                flags.append("Cash salary capped at ₹30,000/month for soft underwriting; FOIR tightened by 10%.")
            else:
                flags.append("Cash salary mode: FOIR tightened by 10% vs. bank-credited salary.")
        else:
            monthly_income = raw_sal
            income_quality_pts = 25
            income_quality_label = "Strong (Bank Salaried)"
    else:
        inc_mode = s.get("s_biz_inc_mode") or "ITR"
        if inc_mode == "ITR":
            y1 = Decimal(str(_digits_to_int(str(s.get("s_itr_y1_pat", "")), 8)))
            y2_raw = Decimal(str(_digits_to_int(str(s.get("s_itr_y2_pat", "")), 8)))
            y2_cap_limit = y1 * Decimal("2.5")
            if y1 > Decimal("0") and y2_raw > y2_cap_limit:
                y2_eff = y1 * Decimal("1.5")
                flags.append("Year 2 PAT exceeded Year 1 PAT by >150%; capped at 1.5x Year 1 PAT.")
            else:
                y2_eff = y2_raw
            monthly_income = _q2(((y1 + y2_eff) / Decimal("2")) / Decimal("12"))
            income_quality_pts = 25
            income_quality_label = "Strong (2-Yr ITR)"
        elif inc_mode == "GST":
            q1 = Decimal(str(_digits_to_int(str(s.get("s_gst_q1", "")), 8)))
            q2 = Decimal(str(_digits_to_int(str(s.get("s_gst_q2", "")), 8)))
            gm_int = _digits_to_int(str(s.get("s_gst_margin_pct", "")), 2)
            gm_used = min(gm_int if gm_int > 0 else GST_MARGIN_CAP_PCT, GST_MARGIN_CAP_PCT)
            if gm_int > GST_MARGIN_CAP_PCT:
                flags.append(f"Margin of {gm_int}% on GST turnover counted at {GST_MARGIN_CAP_PCT}% until ITR / bank proof is verified.")
            margin_rate = Decimal(str(gm_used)) / Decimal("100")
            monthly_income = _q2(((q1 + q2) / Decimal("6")) * margin_rate)
            income_quality_pts = 20
            income_quality_label = "Moderate (6M GST)"
        elif inc_mode == "Bank income":
            ann_credits = Decimal(str(_digits_to_int(str(s.get("s_bank_credits_annual", "")), 9)))
            monthly_income = _q2((ann_credits / Decimal("12")) * Decimal("0.20"))
            income_quality_pts = 20
            income_quality_label = "Moderate (Bank Surrogate)"
        else:
            is_cash_mode = True
            d_prof = Decimal(str(_digits_to_int(str(s.get("s_cash_daily_profit", "")), 7)))
            days_n = max(1, _digits_to_int(str(s.get("s_cash_days_per_month", "25")), 2))
            m_inc = Decimal(str(_digits_to_int(str(s.get("s_cash_monthly_inc", "")), 7)))
            m_exp = Decimal(str(_digits_to_int(str(s.get("s_cash_monthly_exp", "")), 7)))
            if m_exp > m_inc and m_inc > Decimal("0"):
                flags.append("Monthly business expense exceeds declared monthly cash income.")
            days_n = min(days_n, 31)
            if cash_verified and d_prof > Decimal("0"):
                monthly_income = _q2(d_prof * Decimal(days_n))
                income_quality_pts = 10
                income_quality_label = "Thin-File (Verified Cash)"
            else:
                monthly_income = _q2(max(Decimal("0"), m_inc - m_exp))
                income_quality_pts = 10
                income_quality_label = "Thin-File (Unverified Cash)"
                red_alerts.append("Unverified cash business income: Dashboard Red Alert triggered.")

    if is_cash_mode and emp_type == "Business" and monthly_income > Decimal(CASH_BIZ_MONTHLY_CAP):
        monthly_income = Decimal(CASH_BIZ_MONTHLY_CAP)
        flags.append(f"Cash business income counted at ₹{CASH_BIZ_MONTHLY_CAP:,}/month until bank / ITR proof is verified.")

    if monthly_income < Decimal("20000"):
        flags.append("Normalized monthly income is below ₹20,000/month reference.")

    foir_rate, foir_note = _soft_foir_benchmark(emp_type, monthly_income, is_cash_mode, cash_verified)

    mw_bm = _get_benchmark_row(mw_bundle, prod_key)
    if mw_bm and mw_bm.get("foir_benchmark_pct") is not None:
        mw_foir_cap = _safe_decimal(mw_bm["foir_benchmark_pct"], "65") / Decimal("100")
        if foir_rate > mw_foir_cap:
            foir_rate = mw_foir_cap
        foir_note = f"{foir_note} | Benchmark Norm: {_safe_int(mw_bm['foir_benchmark_pct'], 65)}%"

    emi_gross = _q2(monthly_income * foir_rate)
    existing_emi = Decimal(str(_get_total_emi_amount(s)))
    emi_items = s.get("s_emi_items") or []
    rem_tenor = "< 1 Year" if any(x.get("tenor") == "< 1 Year" for x in emi_items) else "1 Year +"
    lenders_joined = ", ".join(
        _letters_only_text(str(x.get("lender", "")), 25).strip()
        for x in emi_items
        if _letters_only_text(str(x.get("lender", "")), 25).strip()
    )
    emi_eligible = _q2(max(Decimal("0"), emi_gross - existing_emi))

    if existing_emi > emi_gross and emi_gross > Decimal("0"):
        flags.append("Existing EMIs exceed gross affordable EMI headroom.")

    desired_yrs = _extract_leading_int(s.get("s_emi_desired_tenure", ""), 20, 1, 35)
    prod_max_yrs = _product_max_tenure(prod_key, emp_type, mw_bundle=mw_bundle)
    eff_tenure_yrs = max(0, min(desired_yrs, prod_max_yrs, age_runway_yrs))

    if age_runway_yrs <= 0 and not any("outside" in b for b in blockers):
        blockers.append(f"Applicant age ({age} yrs) is at or beyond maturity cap ({mat_age_cap} yrs), leaving 0 tenure runway.")
    elif 0 < eff_tenure_yrs < desired_yrs:
        flags.append(
            f"Desired tenure ({desired_yrs} yrs) capped at {eff_tenure_yrs} yrs "
            f"(Product max: {prod_max_yrs} yrs | Age runway to {mat_age_cap}: {age_runway_yrs} yrs)."
        )

    bench_roi = _market_benchmark_rate(prod_key, emp_type, mw_bundle=mw_bundle)
    ple = compute_ple(bench_roi, max(1, eff_tenure_yrs))
    collateral_val = Decimal(str(_digits_to_int(str(s.get("lp_collateral_val", "")), 9)))
    ltv_norm_pct = (
        _safe_int(mw_bm["ltv_benchmark_pct"], 0)
        if (mw_bm and mw_bm.get("ltv_benchmark_pct") is not None)
        else (80 if prod_key == "Home Loan" else (65 if prod_key == "LAP" else 0))
    )

    if prod_key in ("Home Loan", "LAP") and collateral_val <= Decimal("0"):
        blockers.append("Property / collateral value is required for a Home Loan or LAP (it sets the maximum loan).")

    def _apply_ltv_and_caps(income_loan: Decimal, note: bool = True) -> Decimal:
        """LTV ceiling, then the per-product policy cap, then round DOWN to a clean ₹10,000 (no false precision)."""
        out = income_loan
        ltv_cap_loan = _collateral_cap_amount(prod_key, collateral_val, ltv_norm_pct)
        if ltv_cap_loan is not None and ltv_cap_loan < out:
            out = ltv_cap_loan
            if note:
                _band = _rbi_housing_cap(collateral_val) if prod_key == "Home Loan" else None
                if _band is not None and ltv_cap_loan == _band and _band < _q0(collateral_val * Decimal(ltv_norm_pct) / Decimal("100")):
                    flags.append(f"Eligible loan capped by RBI's home-loan LTV band on ₹ {int(collateral_val):,} property.")
                else:
                    flags.append(f"Eligible loan capped by {ltv_norm_pct}% LTV norm on ₹ {int(collateral_val):,} collateral.")
        capped, cap_note = cap_loan(prod_key, int(monthly_income), int(out))
        if cap_note and note:
            flags.append(cap_note)
        return Decimal(capped)

    if blockers or eff_tenure_yrs <= 0 or emi_eligible <= Decimal("0") or ple <= Decimal("0"):
        eligible_loan = Decimal("0")
    else:
        eligible_loan = _apply_ltv_and_caps(_q0((emi_eligible / ple) * Decimal("100000")))

    # UPLIFT FIX: only EMIs that end within a year free up room. The old code treated ONE "< 1 Year" row as if ALL EMIs closed.
    closing_emi = Decimal(str(closing_emi_total(emi_items)))
    potential_uplift_loan = Decimal("0")
    if closing_emi > Decimal("0") and not blockers and eff_tenure_yrs > 0 and ple > Decimal("0"):
        emi_after_closure = _q2(max(Decimal("0"), emi_gross - max(Decimal("0"), existing_emi - closing_emi)))
        loan_after_closure = _apply_ltv_and_caps(_q0((emi_after_closure / ple) * Decimal("100000")), note=False)
        potential_uplift_loan = max(Decimal("0"), loan_after_closure - eligible_loan)

    indicative_emi = (
        _q0(emi_from_principal(eligible_loan, bench_roi, max(1, eff_tenure_yrs) * 12))
        if eligible_loan > 0
        else Decimal("0")
    )

    if monthly_income > Decimal("0"):
        dti_ratio = (existing_emi / monthly_income) * Decimal("100")
    else:
        dti_ratio = Decimal("100") if existing_emi > Decimal("0") else Decimal("0")

    if dti_ratio <= Decimal("15"):
        dti_pts, dti_badge = 35, "Low"
    elif dti_ratio <= Decimal("30"):
        dti_pts, dti_badge = 25, "Moderate"
    elif dti_ratio <= Decimal("45"):
        dti_pts, dti_badge = 15, "Stretched"
    else:
        dti_pts, dti_badge = 5, "Stretched"

    if stability_yrs >= 3:
        stab_pts, stab_badge = 20, "Established"
    elif stability_yrs == 2:
        stab_pts, stab_badge = 15, "Growing"
    elif stability_yrs == 1:
        stab_pts, stab_badge = 10, "Early"
    else:
        stab_pts, stab_badge = 0, "Early"

    if age_runway_yrs >= 20:
        age_pts, age_badge = 20, "Optimal"
    elif age_runway_yrs >= 12:
        age_pts, age_badge = 15, "Optimal"
    elif age_runway_yrs >= 5:
        age_pts, age_badge = 8, "Capped"
    else:
        age_pts, age_badge = 0, "Capped"

    health_score = int(dti_pts + income_quality_pts + stab_pts + age_pts)
    if health_score >= 80:
        health_tier, health_color = "Prime Ready", "Green"
    elif health_score >= 55:
        health_tier, health_color = "Strong / Conditional", "Amber"
    else:
        health_tier, health_color = "Needs Optimization", "Red"

    total_rf = len(blockers) + len(red_alerts) + len(flags)
    if blockers or eligible_loan <= Decimal("0"):
        soft_chance_pct = 20
    else:
        raw_chance = round(health_score * 0.65) - (total_rf * 3)
        soft_chance_pct = int(max(25, min(60, raw_chance)))

    # HONESTY FIX: no more "eligible x 1.3125". An uplift number is shown only when it comes from real closing EMIs.
    uplift_target_loan = eligible_loan + potential_uplift_loan if potential_uplift_loan > Decimal("0") else Decimal("0")

    top3_banks, top3_nbfcs, benchmark, mw_all20_df = _build_lender_offer_tiers(
        prod_key=prod_key,
        emp_type=emp_type,
        monthly_income=monthly_income,
        existing_emi=existing_emi,
        # a blocked applicant (or one with no tenure / no EMI headroom) is shown no lender amounts at all
        eligible_emi=(Decimal("0") if (blockers or eff_tenure_yrs <= 0 or emi_eligible <= Decimal("0")) else emi_eligible),
        eff_tenure_yrs=max(1, eff_tenure_yrs),
        mw_bundle=mw_bundle,
        collateral_value=collateral_val,
    )

    if blockers:
        policy_status, approval_chance = "Policy Gate Flag", "Low / Policy Check Required"
    elif red_alerts:
        policy_status, approval_chance = "Red Alert — Verification Needed", "Conditional / NBFC Route"
    elif flags:
        policy_status, approval_chance = "Conditional Soft Fit", "Moderate (Subject to Verification)"
    else:
        policy_status, approval_chance = "Soft Eligibility Pass", "High Indicative Fit"

    purpose_disp = (
        f"Others ({_clamp_text(str(s.get('s_other_purpose', '')), 80)})"
        if s.get("s_purpose") == "Others"
        else str(s.get("s_purpose", ""))
    )

    return {
        "applicant_name": _letters_only_text(str(s.get("s_name", "")), 25).strip(),
        "mobile": _mobile_digits(s.get("s_mobile", ""))[:10],
        "state": state,
        "pin": pin,
        "location": _letters_only_text(str(s.get("s_location", "")), 20).strip(),
        "age": age,
        "employment_type": emp_type,
        "product_key": prod_key,
        "purpose": purpose_disp,
        "benchmark_label": mw_bundle.get("benchmark_label", "Quarterly PDF"),
        "benchmarks_verified": bool(mw_bundle.get("benchmarks_verified", False)),
        "lender_level_data": bool(benchmark.get("lender_level", False)),
        "closing_emi_total": int(closing_emi),
        "repo_rate_pct": mw_bundle.get("repo_rate_pct", 5.25),
        "monthly_income": _q0(monthly_income),
        "foir_pct": _q2(foir_rate * Decimal("100")),
        "foir_note": foir_note,
        "ltv_norm_pct": ltv_norm_pct,
        "emi_gross": _q0(emi_gross),
        "existing_emi": _q0(existing_emi),
        "rem_tenor": rem_tenor,
        "lender_ref": _clamp_text(lenders_joined, 60),
        "eligible_emi": _q0(emi_eligible),
        "potential_uplift_loan": potential_uplift_loan,
        "uplift_target_loan": uplift_target_loan,
        "soft_chance_pct": soft_chance_pct,
        "effective_tenure_years": eff_tenure_yrs,
        "tenure_months": eff_tenure_yrs * 12,
        "rate_pa": _q2(bench_roi),
        "ple": ple,
        "eligible_loan": eligible_loan,
        "indicative_emi": indicative_emi,
        "health_score": health_score,
        "health_tier": health_tier,
        "health_color": health_color,
        "pillars": [
            {
                "name": "Debt-to-Income (FOIR) Burden",
                "pts": dti_pts,
                "max": 35,
                "badge": dti_badge,
                "detail": f"Existing EMI/Income: {float(_q2(dti_ratio))}%",
            },
            {
                "name": "Income & Mode Quality",
                "pts": income_quality_pts,
                "max": 25,
                "badge": income_quality_label,
                "detail": income_quality_label,
            },
            {
                "name": "Work / Business Stability",
                "pts": stab_pts,
                "max": 20,
                "badge": stab_badge,
                "detail": f"{stability_yrs} yr(s) recorded",
            },
            {
                "name": "Age & Tenure Runway",
                "pts": age_pts,
                "max": 20,
                "badge": age_badge,
                "detail": f"{age_runway_yrs} yrs to maturity cap ({mat_age_cap})",
            },
        ],
        "approval_chance": approval_chance,
        "policy_status": policy_status,
        "blockers": blockers,
        "red_alerts": red_alerts,
        "flags": flags,
        "top3_banks": top3_banks,
        "top3_nbfcs": top3_nbfcs,
        "benchmark": benchmark,
        "mw_all20_df": mw_all20_df,
    }


def _rs(val) -> str:
    """Rupee text that the built-in PDF font can print (Rs 12,34,567)."""
    return _pdf_safe_text(format_inr_int(val)).replace("₹", "Rs ")


def _build_soft_report_bytes(res: dict) -> tuple[bytes, str, str]:
    all_flags = (
        [f"[Policy Gate] {x}" for x in res.get("blockers", [])]
        + [f"[Red Alert] {x}" for x in res.get("red_alerts", [])]
        + [f"[Diagnostic Flag] {x}" for x in res.get("flags", [])]
    )
    up_amt = _safe_int(res.get("uplift_target_loan", 0))
    summary_lines = [
        f"Generated: {datetime.now().strftime('%d %b %Y, %I:%M %p')} | Applicant: {_pdf_safe_text(res.get('applicant_name') or 'Applicant')}",
        f"Product: {_pdf_safe_text(res['product_key'])} ({_pdf_safe_text(res['employment_type'])}) | Status: {_pdf_safe_text(res['policy_status'])}",
        f"Indicative eligible loan: {_rs(res['eligible_loan'])} | ROI: {res['rate_pa']}% p.a. | Tenure: {res['effective_tenure_years']} yrs | EMI: {_rs(res['indicative_emi'])}/mo",
        f"Eligibility chance (max 60%): {res['soft_chance_pct']}% | Credit health score: {res['health_score']}/100 ({_pdf_safe_text(res['health_tier'])})",
        f"Monthly income: {_rs(res['monthly_income'])} | Existing EMIs: {_rs(res['existing_emi'])} | FOIR: {res['foir_pct']}% | EMI room: {_rs(res['eligible_emi'])} | LTV: {res['ltv_norm_pct']}%",
    ]
    if up_amt > 0:
        summary_lines.append(f"Loan you could reach when your EMIs ending within a year are closed: {_rs(up_amt)}")
    if not res.get("benchmarks_verified"):
        summary_lines.append("NOTE: benchmarks not verified - rates, FOIR and LTV are indicative defaults (benchmark file not loaded).")
    disclaimer = "Disclaimer: Partial soft eligibility; needs final lender approval. Rates, FOIR, LTV and charges are indicative benchmarks."

    if HAS_REPORTLAB:
        from reportlab.lib.utils import simpleSplit
        buf = BytesIO()
        c = pdf_canvas.Canvas(buf, pagesize=A4)
        pw, ph = A4
        margin = 40
        state = {"y": ph - 48, "page": 1}

        def _footer():
            c.setFont("Helvetica-Oblique", 8)
            c.drawString(margin, 26, _pdf_safe_text(disclaimer)[:118])
            c.drawRightString(pw - margin, 14, f"loaniq - page {state['page']}")

        def _put(text, font="Helvetica", size=9.5, indent=0, lead=13.0):
            c.setFont(font, size)
            for ln in simpleSplit(_pdf_safe_text(text), font, size, pw - 2 * margin - indent):
                if state["y"] < 56:
                    _footer()
                    c.showPage()
                    state["page"] += 1
                    state["y"] = ph - 48
                    c.setFont(font, size)
                c.drawString(margin + indent, state["y"], ln)
                state["y"] -= lead

        _put("loaniq - Soft Eligibility & Credit Health Report", "Helvetica-Bold", 15, lead=22)
        for ln in summary_lines:
            _put(ln)
        state["y"] -= 6
        _put(f"Red flag analysis ({len(all_flags)} flags / cautions):", "Helvetica-Bold", 10.5)
        if not all_flags:
            _put("- None", indent=12)
        for rf in all_flags:
            _put(f"- {rf}", indent=12)
        state["y"] -= 8
        _put("Market Watch - benchmark / matched lenders:", "Helvetica-Bold", 10.5)
        mw_df = res.get("mw_all20_df")
        if isinstance(mw_df, pd.DataFrame) and not mw_df.empty:
            for _, row in mw_df.head(20).iterrows():
                amt_txt = _pdf_safe_text(row.get("Max Eligible Loan", "Data is not available")).replace("₹", "Rs ")
                emi_txt = _pdf_safe_text(row.get("Est. Starting EMI", "Data is not available")).replace("₹", "Rs ")
                _put(f"{row.get('Rank', '')}. {row.get('Lender', '')} | {amt_txt} | {row.get('ROI Range', '')} | {row.get('Tenure', '')} | EMI: {emi_txt}",
                     size=8.8, lead=12, indent=6)
        else:
            _put("Data is not available", size=8.8)
        _footer()
        c.save()
        return buf.getvalue(), "loaniq_soft_eligibility_report.pdf", "application/pdf"

    txt_lines = ["loaniq - Soft Eligibility & Credit Health Report", *summary_lines,
                 f"Red flags ({len(all_flags)}): " + ("; ".join(all_flags) if all_flags else "None"), disclaimer]
    return "\n".join(txt_lines).encode("utf-8"), "loaniq_soft_eligibility_report.txt", "text/plain"


# ---------------------------------------------------------
# RESPONSIVE IFRAME DASHBOARD WITH SMOOTH TOUCH SCROLLING
# ---------------------------------------------------------

def _render_loaniq_html_dashboard(res: dict, hide_offers: bool):
    m_inc = _safe_int(res.get("monthly_income", 0))
    ex_emi = _safe_int(res.get("existing_emi", 0))
    new_emi = _safe_int(res.get("indicative_emi", 0))
    left_inc = max(0, m_inc - ex_emi - new_emi)

    if m_inc > 0:
        b1_pct = round(min(100.0, (ex_emi / m_inc) * 100.0), 1)
        b2_pct = round(min(max(0.0, 100.0 - b1_pct), (new_emi / m_inc) * 100.0), 1)
    else:
        b1_pct, b2_pct = 0.0, 0.0

    foir_mark = min(95.0, max(5.0, float(_safe_decimal(res.get("foir_pct", 55)))))
    elig_lakh = round(float(_safe_decimal(res.get("eligible_loan", 0))) / 100000.0, 2)
    elig_lakh_str = f"{elig_lakh:g}"

    all_red_flags = (
        [("Policy Gate", x) for x in res.get("blockers", [])]
        + [("Red Alert", x) for x in res.get("red_alerts", [])]
        + [("Caution", x) for x in res.get("flags", [])]
    )
    rf_count = len(all_red_flags)
    if rf_count == 0:
        # Clean result: calm green card, nothing to expand (a red alarm box saying "0 flags" scared people who passed).
        flag_card_html = ('<section class="card s3 flag clear"><div class="sum"><span class="n">0</span><span><h3>No red flags</h3>'
                          '<p>No policy red flags or cautions found in this soft check.</p></span></div></section>')
    else:
        rf_items = "".join(
            f'<p class="more"><b>{_esc(kind)}:</b> {_esc(msg)}</p>' for kind, msg in all_red_flags
        )
        rf_more_html = rf_items + '<p class="more">Your full report explains each flag in detail.</p>'
        flag_card_html = (f'<details class="card s3 flag"><summary><span class="n">{rf_count}</span><span><h3>Red flag analysis</h3>'
                          f'<p>{rf_count} flag{"s" if rf_count != 1 else ""} / cautions. Tap to expand.</p></span></summary>\n{rf_more_html}</details>')

    def _offer_li_html(items: list[dict], fallback_note: str) -> str:
        if not items:
            return f'<li><span class="rk">-</span><div class="who"><b>Data is not available</b><small>{_esc(fallback_note)}</small></div><div class="o"><b class="na">Data is not available</b></div></li>'
        out = []
        for idx, r in enumerate(items[:3], start=1):
            name = _esc(r.get("Lender", r.get("Bank / NBFC", "Data is not available")))
            amt_raw = r.get("Max Eligible Loan", r.get("Eligible Loan", "Data is not available"))
            amt = _esc(amt_raw)
            roi = _esc(r.get("ROI Range", r.get("ROI (%)", "Data is not available")))
            ten = _esc(r.get("Tenure", "Data is not available"))
            emi = _esc(r.get("Est. Starting EMI", "Data is not available"))
            chg = _esc(r.get("Foreclosure", "Data is not available"))
            is_na = (amt_raw == "Data is not available")
            na_cls = ' class="na"' if is_na else ""
            sub_txt = f"{ten} · EMI {emi}" if not is_na else f"{ten} · {chg}"
            _sq = r.get("Source quality")
            if _sq:                                 # say how trustworthy this lender's row is (verified / likely / unverified / older data)
                sub_txt += f" · {_esc(_sq)}"
            out.append(
                f'<li><span class="rk">{idx}</span>'
                f'<div class="who"><b>{name}</b><small>{sub_txt}</small></div>'
                f'<div class="o"><b{na_cls}>{amt}</b><small>{roi}</small></div></li>'
            )
        return "".join(out)

    banks_li = _offer_li_html(res.get("top3_banks", []), "No bank benchmark matched")
    nbfcs_li = _offer_li_html(res.get("top3_nbfcs", []), "No NBFC benchmark matched")

    mw_df = res.get("mw_all20_df")
    mw_rows_html = ""
    if isinstance(mw_df, pd.DataFrame) and not mw_df.empty:
        for _, r in mw_df.head(20).iterrows():
            l_name = _esc(r.get("Lender", "Data is not available"))
            l_amt = _esc(r.get("Max Eligible Loan", "Data is not available"))
            l_roi = _esc(r.get("ROI Range", "Data is not available"))
            l_ten = _esc(r.get("Tenure", "Data is not available"))
            l_emi = _esc(r.get("Est. Starting EMI", "Data is not available"))
            l_chg = _esc(r.get("Foreclosure", "Data is not available"))
            l_src = _esc(r.get("Source quality", "") or "-")
            mw_rows_html += (
                f'<tr>'
                f'<td data-l="Lender">{l_name}</td>'
                f'<td data-l="Eligible amount">{l_amt}</td>'
                f'<td data-l="ROI">{l_roi}</td>'
                f'<td data-l="Tenure">{l_ten}</td>'
                f'<td data-l="EMI">{l_emi}</td>'
                f'<td data-l="Charges">{l_chg}</td>'
                f'<td data-l="Source">{l_src}</td>'
                f'</tr>'
            )
    else:
        mw_rows_html = '<tr><td colspan="7">Data is not available</td></tr>'

    ltv_val = _safe_int(res.get("ltv_norm_pct", 0))
    ltv_disp = f"{ltv_val}%" if ltv_val > 0 else "Data is not available"
    h_score = _safe_int(res.get("health_score", 0), 0, 0, 100)
    s_chance = _safe_int(res.get("soft_chance_pct", 20), 20, 0, 100)
    eff_yrs = _safe_int(res.get("effective_tenure_years", 1), 1, 0, 35)
    health_tier_short = "Healthy" if h_score >= 75 else ("Moderate" if h_score >= 55 else "Needs Work")
    hide_body_cls = "hide" if hide_offers else ""
    name_greeting = f", {_esc(res['applicant_name'])}" if res.get("applicant_name") else ""

    # HONESTY: "Congratulations" only when there is an amount; no "highest / lowest / longest in market" claims; no invented uplift.
    elig_ok = _safe_int(res.get("eligible_loan", 0)) > 0
    headline = f"Congratulations{name_greeting}!" if elig_ok else f"Thank you{name_greeting}. Let us improve this together"
    lead_line = (
        f"You have indicative soft eligibility for ({_esc(res['product_key'])} · {_esc(res['employment_type'])}):"
        if elig_ok else
        f"We could not find an eligible amount yet for ({_esc(res['product_key'])} · {_esc(res['employment_type'])}). The flags below show what to change:"
    )
    if elig_ok:
        sum_line = (f"You could borrow up to ₹{_esc(elig_lakh_str)} lakh. That’s about "
                    f"<b>{_esc(format_inr_int(res['indicative_emi']))} a month</b> for {eff_yrs} years.")
    else:
        sum_line = "Based on what you entered, no loan amount fits today. Tap the red flag box to see why."
    bench_banner = ""
    if not res.get("benchmarks_verified"):
        bench_banner = ('<div class="top-dis" style="background:rgba(254,226,226,.96);border-color:#f4c3bf;color:#7f1d1d">'
                        '<b>Benchmarks not verified:</b> the quarterly benchmark file was not loaded, so rates, FOIR and LTV are indicative defaults.</div>')
    up_amt = _safe_int(res.get("uplift_target_loan", 0))
    if up_amt > 0:
        up_html = (f'<section class="card s3 up"><h3>When your short EMIs end</h3><p>Loan you could reach</p>'
                   f'<strong>{_esc(format_inr_int(up_amt))}</strong><small>Based on EMIs ending within a year. Hard eligibility refines it.</small></section>')
    else:
        up_html = ('<section class="card s3 up"><h3>Next step: hard eligibility</h3><p>Answer a short checklist to refine this estimate.</p>'
                   '<strong>Refine your amount</strong><small>Use “Check hard eligibility” below</small></section>')
    lender_note_b = "Lender-level benchmarks for your profile." if res.get("lender_level_data") else "Lender-level data is not loaded; the market benchmark is shown."

    html_code = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Outfit:wght@400;500;600;700;800&display=swap">
<style>
:root{{--navy:#012d5d;--teal:#01baa6;--bg:#f2f7fa;--card:#fff;--ink:#0b2545;--mut:#4e6279;--line:#dde7ef;--tint:#e3f7f4;--fl:#fff1f0;--fll:#f4c3bf;--flt:#b42318;--am:#fff4d6;--aml:#f1cf7e;--amt:#7a4b00;--ok:#08796c;box-sizing:border-box;color-scheme:light}}
*{{box-sizing:border-box}}
html,body{{margin:0;padding:0;background:transparent;color:var(--ink);font:400 16px/1.45 Outfit,system-ui,-apple-system,"Segoe UI",sans-serif;-webkit-overflow-scrolling:touch}}
.wrap{{max-width:1180px;margin:0 auto;padding:4px 2px 14px}}
h1{{font-size:clamp(26px,5vw,40px);line-height:1.1;margin:6px 0 4px;letter-spacing:-.02em;font-weight:800;color:#ffffff}}
.lead{{margin:0 0 12px;color:#c4d5e8;font-size:15.5px}}
.top-dis{{background:rgba(255,244,214,.95);border:1px solid #f1cf7e;color:#7a4b00;border-radius:14px;padding:10px 14px;font-size:13px;margin-bottom:14px}}
h2{{font-size:18px;margin:0 0 12px;font-weight:700;display:flex;align-items:center;gap:8px;color:var(--ink)}}
h2::before{{content:"";width:9px;height:9px;border-radius:50%;background:var(--teal)}}
.grid{{display:grid;gap:16px;grid-template-columns:repeat(12,1fr)}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:18px}}
.hero{{grid-column:span 8;border:0;border-radius:28px;padding:24px;color:#fff;background:radial-gradient(circle at 100% 0,rgba(1,186,166,.5),transparent 55%),linear-gradient(135deg,#012d5d,#03447f)}}
.calc{{grid-column:span 4}}
.s3{{grid-column:span 3}}
.hl{{font-size:14px;color:#c4d5e8;margin:0}}
.amt{{font-size:clamp(36px,7vw,62px);font-weight:800;letter-spacing:-.03em;line-height:1.05;margin:2px 0 6px;color:#fff}}
.tag{{display:inline-block;font-size:12px;font-weight:600;padding:3px 10px;border-radius:99px;background:rgba(1,186,166,.25);color:#86f3e4;vertical-align:middle}}
.sum{{margin:8px 0 18px;font-size:17px;color:#e5eefa;max-width:46ch}}
.chips{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}}.chip{{min-width:0;overflow-wrap:anywhere}}
.chip{{background:rgba(255,255,255,.09);border:1px solid rgba(255,255,255,.16);border-radius:16px;padding:12px}}
.chip span{{display:block;font-size:13px;color:#c4d5e8}}.chip b{{display:block;font-size:clamp(17px,3.2vw,23px);font-weight:700;margin:2px 0;color:#fff}}.chip i{{font-style:normal;font-size:12px;color:#86f3e4}}
.split{{margin-top:22px}}.split p{{margin:0 0 8px;font-size:14px;color:#c4d5e8}}
.bar{{position:relative;display:flex;height:16px;border-radius:99px;overflow:hidden;background:rgba(255,255,255,.14)}}
.bar i{{display:block;height:100%}}.b1{{background:#8fb0d4}}.b2{{background:var(--teal)}}
.mk{{position:relative;height:22px}}.mk u{{position:absolute;left:{foir_mark}%;top:-18px;width:2px;height:18px;background:#fff;text-decoration:none}}.mk span{{position:absolute;left:{foir_mark}%;top:2px;transform:translateX(-50%);font-size:12px;color:#fff;white-space:nowrap}}
.lg{{display:flex;flex-wrap:wrap;gap:6px 16px;margin-top:6px;font-size:13px;color:#e5eefa}}.lg b{{font-weight:600;color:#fff}}.lg s{{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;text-decoration:none}}
dl{{margin:0}}.row{{display:flex;justify-content:space-between;align-items:baseline;gap:12px;padding:10px 0;border-bottom:1px solid var(--line)}}.row:last-child{{border:0}}
dt{{font-weight:500;color:var(--ink)}}dt small{{display:block;color:var(--mut);font-size:13px;font-weight:400}}dd{{margin:0;font-weight:700;white-space:nowrap;color:var(--ink)}}
.c{{text-align:center;display:flex;flex-direction:column;align-items:center;gap:4px}}
.c h3{{margin:0;font-size:15px;font-weight:600;color:var(--ink)}}.c p{{margin:0;color:var(--mut);font-size:13px}}
.ring{{position:relative;width:112px;height:112px;margin:6px 0}}.ring svg{{transform:rotate(-90deg);width:100%;height:100%}}
.ring circle{{fill:none;stroke-width:10;stroke-linecap:round}}.trk{{stroke:var(--line)}}.val{{stroke:var(--teal);animation:d 1.1s ease-out}}
.ring b{{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;line-height:1.05;font-size:26px;font-weight:800;color:var(--ink)}}.ring b small{{display:block;margin-top:2px;font-size:12px;font-weight:500;color:var(--mut)}}
@keyframes d{{from{{stroke-dasharray:0 100}}}}
.ok{{color:var(--ok);font-weight:700}}
.flag{{background:var(--fl);border-color:var(--fll)}}.flag summary{{list-style:none;cursor:pointer;display:flex;align-items:center;gap:12px;min-height:44px}}.flag summary::-webkit-details-marker{{display:none}}
.flag .n{{width:48px;height:48px;border-radius:14px;background:var(--flt);color:var(--fl);display:grid;place-items:center;font-size:24px;font-weight:800;flex:none}}
.flag h3{{margin:0;color:var(--flt);font-size:16px}}.flag p{{margin:0;font-size:13px;color:var(--flt)}}
.flag summary::after{{content:"+";margin-left:auto;font-size:24px;color:var(--flt)}}.flag[open] summary::after{{content:"–"}}
.flag .more{{margin:10px 0 0;font-size:13.5px;color:var(--ink)}}
.flag .sum{{display:flex;align-items:center;gap:12px;min-height:44px}}.flag.clear{{background:var(--tint);border-color:#9ad9cf}}.flag.clear .n{{background:var(--ok);color:#fff}}.flag.clear h3,.flag.clear p{{color:var(--ok)}}
.up{{background:linear-gradient(135deg,#01baa6,#17b0a6);color:#012d5d;border:0}}.up h3{{margin:0 0 2px;font-size:16px;color:#012d5d}}.up p{{margin:0;font-size:14px;color:#012d5d}}.up strong{{display:block;font-size:24px;font-weight:800;margin:4px 0 6px;color:#012d5d}}
.up small{{font-size:12px;font-weight:600;color:#012d5d}}
.zone{{grid-column:1/-1}}
.seg{{display:none;background:var(--line);border-radius:14px;padding:4px;margin-bottom:12px}}.seg button{{flex:1;font:600 14px Outfit,sans-serif;border:0;border-radius:11px;padding:10px;background:transparent;color:var(--mut);min-height:44px;cursor:pointer}}.seg button[aria-pressed="true"]{{background:var(--card);color:var(--ink)}}
.two{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}
ol{{list-style:none;margin:0;padding:0}}
li{{display:flex;align-items:center;gap:12px;padding:12px 0;border-bottom:1px solid var(--line)}}li:last-child{{border:0}}
.rk{{flex:none;width:34px;height:34px;border-radius:50%;background:var(--tint);color:var(--ok);display:grid;place-items:center;font-weight:700}}
li .who{{flex:1;min-width:0}}li .who b{{display:block;color:var(--ink)}}li small{{color:var(--mut);font-size:13px}}
li .o{{text-align:right}}li .o b{{display:block;font-size:17px;color:var(--ink)}}
.na{{color:var(--mut)!important;font-weight:500!important;font-size:14px!important}}
.note{{margin:10px 0 0;font-size:13px;color:var(--ok)}}
.tw{{overflow-x:auto;max-height:420px;overflow-y:auto}}table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}}
th{{position:sticky;top:0;background:var(--card);text-align:left;font-size:13px;color:var(--mut);font-weight:600;padding:8px 10px;border-bottom:1px solid var(--line)}}td{{padding:12px 10px;border-bottom:1px solid var(--line);color:var(--ink)}}tr:last-child td{{border:0}}
.dis{{background:var(--am);border:1px solid var(--aml);color:var(--amt);border-radius:18px;padding:14px 18px;font-size:14px}}.dis b{{display:block;margin-bottom:2px}}
.hide .zone.off{{display:none}}
@media(max-width:1000px){{.hero,.calc{{grid-column:1/-1}}.s3{{grid-column:span 6}}}}
@media(max-width:760px){{
.grid{{gap:12px}}.hero{{padding:20px;border-radius:24px}}
.s3{{grid-column:1/-1}}.s3.h{{grid-column:span 6}}.ring{{width:92px;height:92px}}.ring b{{font-size:22px}}
.seg{{display:flex}}.two{{grid-template-columns:1fr}}#offers[data-tab="banks"] .nb,#offers[data-tab="nbfc"] .bk{{display:none}}
thead{{display:none}}tr{{display:grid;grid-template-columns:1fr 1fr;gap:6px 12px;padding:12px 0;border-bottom:1px solid var(--line)}}tr:last-child{{border:0}}td{{display:flex;flex-direction:column;padding:0;border:0}}td::before{{content:attr(data-l);font-size:12px;color:var(--mut)}}td:first-child{{grid-column:1/-1;font-weight:700;font-size:17px}}td:first-child::before{{display:none}}
}}
@media(max-width:420px){{.chips{{grid-template-columns:1fr}}}}
@media(prefers-reduced-motion:reduce){{.val{{animation:none}}}}
:focus-visible{{outline:2px solid #012d5d;outline-offset:2px;box-shadow:0 0 0 5px #fff}}
</style></head>
<body class="{hide_body_cls}">
<div class="wrap" id="lqRoot">
<h1 id="top">{headline}</h1>
<p class="lead">{lead_line}</p>
<div class="top-dis"><b>Indicative Soft Eligibility — Not a Loan Sanction:</b> Subject to KYC, bureau check, bank statement verification, and final lender underwriting.</div>
{bench_banner}

<div class="grid">
<section class="card hero" aria-label="Your eligible loan">
<p class="hl">Loan amount <span class="tag">Indicative maximum</span></p>
<div class="amt">{_esc(format_inr_int(res['eligible_loan']))}</div>
<p class="sum">{sum_line}</p>
<div class="chips">
<div class="chip"><span>Interest rate</span><b>{_esc(res['rate_pa'])}% p.a.</b><i>Benchmark rate</i></div>
<div class="chip"><span>Tenure</span><b>{eff_yrs} yrs</b><i>Most your age and product allow</i></div>
<div class="chip"><span>EMI</span><b>{_esc(format_inr_int(res['indicative_emi']))}</b><i>paid monthly</i></div>
</div>
<div class="split">
<p>Where your {_esc(format_inr_int(res['monthly_income']))} monthly income goes (estimate)</p>
<div class="bar" role="img" aria-label="Existing EMIs {b1_pct}%, new EMI {b2_pct}%"><i class="b1" style="width:{b1_pct}%"></i><i class="b2" style="width:{b2_pct}%"></i></div>
<div class="mk"><u></u><span>Lender limit {_esc(res['foir_pct'])}%</span></div>
<div class="lg"><span><s style="background:#8fb0d4"></s>Existing EMIs <b>{_esc(format_inr_int(res['existing_emi']))}</b></span><span><s style="background:var(--teal)"></s>New EMI <b>{_esc(format_inr_int(res['indicative_emi']))}</b></span><span><s style="background:rgba(255,255,255,.3)"></s>Left for you <b>{_esc(format_inr_int(left_inc))}</b></span></div>
</div>
</section>

<section class="card calc" aria-label="Calculation sheet">
<h2>How we worked this out</h2>
<dl>
<div class="row"><dt>Monthly income</dt><dd>{_esc(format_inr_int(res['monthly_income']))}</dd></div>
<div class="row"><dt>Existing EMIs<small>All loans you already pay</small></dt><dd>{_esc(format_inr_int(res['existing_emi']))}</dd></div>
<div class="row"><dt>EMI limit (FOIR)<small>Share of income lenders allow for EMIs</small></dt><dd>{_esc(res['foir_pct'])}%</dd></div>
<div class="row"><dt>EMI room left<small>Extra EMI you can afford</small></dt><dd>{_esc(format_inr_int(res['eligible_emi']))}</dd></div>
<div class="row"><dt>Loan vs property value (LTV)<small>Most a lender will fund</small></dt><dd>{_esc(ltv_disp)}</dd></div>
</dl>
</section>

<section class="card s3 h c"><h3>Loan eligibility chance</h3>
<div class="ring" role="img" aria-label="{s_chance} percent"><svg viewBox="0 0 100 100" aria-hidden="true" focusable="false"><circle class="trk" cx="50" cy="50" r="42" pathLength="100"/><circle class="val" cx="50" cy="50" r="42" pathLength="100" stroke-dasharray="{s_chance} 100"/></svg><b>{s_chance}%</b></div>
<p>Capped at 60% max</p></section>

<section class="card s3 h c"><h3>Credit health score</h3>
<div class="ring" role="img" aria-label="{h_score} out of 100"><svg viewBox="0 0 100 100" aria-hidden="true" focusable="false"><circle class="trk" cx="50" cy="50" r="42" pathLength="100"/><circle class="val" cx="50" cy="50" r="42" pathLength="100" stroke-dasharray="{h_score} 100"/></svg><b>{h_score}<small>/100</small></b></div>
<p><span class="ok">{_esc(health_tier_short)}</span> · out of 100</p></section>

{flag_card_html}

{up_html}

<div class="zone off" id="offers" data-tab="banks">
<h2 style="color:#fff">Top offers for you</h2>
<div class="seg" role="group" aria-label="Lender type"><button type="button" data-t="banks" aria-pressed="true">Top 3 banks</button><button type="button" data-t="nbfc" aria-pressed="false">Top 3 NBFCs</button></div>
<div class="two">
<section class="card bk"><h2>Top 3 banks</h2><ol>{banks_li}</ol><p class="note">{_esc(lender_note_b)}</p></section>
<section class="card nb"><h2>Top 3 NBFCs</h2><ol>{nbfcs_li}</ol><p class="note">Missing details show “Data is not available”.</p></section>
</div></div>

<section class="card zone off"><h2>Market watch: all 20 banks and NBFCs</h2>
<div class="tw"><table><thead><tr><th>Lender</th><th>Eligible amount</th><th>ROI</th><th>Tenure</th><th>EMI</th><th>Charges</th><th>Source</th></tr></thead><tbody>{mw_rows_html}</tbody></table></div>
<p class="note">All 20 banks and NBFCs listed. Missing details show “Data is not available”.</p></section>

<div class="zone dis"><b>Disclaimer</b>This is a partial soft eligibility and needs final approval before you can avail the loan. ROI, FOIR, LTV and charges are indicative benchmarks based on market data.</div>
</div>
</div>
<script>
function notifyHeight(){{
  const root=document.getElementById('lqRoot');
  if(!root) return;
  const h=Math.ceil(root.getBoundingClientRect().height)+28;
  try{{ const fe=window.frameElement; if(fe && Math.abs(fe.getBoundingClientRect().height-h)>2){{ fe.style.height=h+'px'; fe.setAttribute('height',h); }} }}catch(e){{}}
  window.parent.postMessage({{type:'streamlit:setFrameHeight',height:h}},'*');
}}
document.querySelectorAll('.seg button').forEach(b=>{{
  b.onclick=()=>{{
    document.querySelectorAll('.seg button').forEach(x=>x.setAttribute('aria-pressed',x===b));
    const el=document.getElementById('offers');
    if(el) el.dataset.tab=b.dataset.t;
    setTimeout(notifyHeight,60);
  }};
}});
document.querySelectorAll('details').forEach(d=>d.addEventListener('toggle',()=>setTimeout(notifyHeight,60)));
window.addEventListener('load',notifyHeight);
window.addEventListener('resize',notifyHeight);
setTimeout(notifyHeight,180);
</script>
</body></html>"""

    st.components.v1.html(html_code, height=1360 if hide_offers else 1840, scrolling=True)


def _extract_ordered_daily_closings(
    metrics: dict,
    opening_balance: Decimal,
    ordered_txns: list[dict],
    period_start: str,
    period_end: str,
) -> list[tuple[str, Decimal]]:
    raw_daily = metrics.get("daily_closings")
    pairs: list[tuple[str, Decimal]] = []
    if isinstance(raw_daily, dict) and raw_daily:
        for k, v in raw_daily.items():
            pairs.append((str(k), _safe_decimal(v)))
    if pairs:
        return sorted(pairs, key=lambda x: x[0])

    tx_by_date: dict[str, Decimal] = {str(tx["date"]): _safe_decimal(tx["balance"]) for tx in ordered_txns}
    cur = date.fromisoformat(period_start)
    end_dt = date.fromisoformat(period_end)
    running_bal = _safe_decimal(opening_balance)
    while cur <= end_dt:
        iso = cur.isoformat()
        if iso in tx_by_date:
            running_bal = tx_by_date[iso]
        pairs.append((iso, running_bal))
        cur += timedelta(days=1)
    return pairs


def compute_abb_extras(
    metrics: dict,
    opening_balance: Decimal,
    ordered_txns: list[dict],
    period_start: str,
    period_end: str,
) -> dict:
    ordered_days = _extract_ordered_daily_closings(metrics, opening_balance, ordered_txns, period_start, period_end)
    total_abb = _safe_decimal(metrics.get("abb", 0))
    first_7 = ordered_days[:7]
    first_7_abb = (
        ((sum((bal for _, bal in first_7), Decimal("0.00"))) / Decimal(len(first_7))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if first_7
        else Decimal("0.00")
    )
    return {
        "first_7_days_count": len(first_7),
        "first_7_days_abb": first_7_abb,
        "days_below_abb": sum(1 for _, bal in ordered_days if bal < total_abb),
        "days_above_abb": sum(1 for _, bal in ordered_days if bal > total_abb),
    }


def derive_opening_and_period(accepted_rows: list[dict]) -> tuple[Decimal, str, str]:
    ordered = sorted(accepted_rows, key=lambda row: row["date"])
    first, last = ordered[0], ordered[-1]
    implied_opening = _safe_decimal(first["balance"]) - _safe_decimal(first["credit"]) + _safe_decimal(first["debit"])
    return implied_opening, str(first["date"]), str(last["date"])


def run_unified_pipeline(full_text: str) -> dict:
    parsed = parse_indian_bank_text(full_text)
    normalized = normalize_statement(parsed.get("transactions", []))
    accepted = normalized.get("accepted", [])
    if not accepted:
        return {"error": "No valid bank transactions found in extracted text."}
    ordered_txns = sorted(accepted, key=lambda row: row["date"])
    opening_balance, period_start, period_end = derive_opening_and_period(ordered_txns)
    validation_result = validate_statement(opening_balance=opening_balance, transactions=ordered_txns)
    balance_result = calculate_balance_metrics(
        opening_balance=opening_balance,
        transactions=ordered_txns,
        period_start=period_start,
        period_end=period_end,
    )
    abb_extras = compute_abb_extras(balance_result, opening_balance, ordered_txns, period_start, period_end)
    tx_result = analyze_statement(ordered_txns)
    report_text = build_report(ordered_txns, tx_result, balance_result)
    period_days = (date.fromisoformat(period_end) - date.fromisoformat(period_start)).days + 1
    return {
        "validation": validation_result,
        "balance_metrics": balance_result,
        "abb_extras": abb_extras,
        "tx_intelligence": tx_result,
        "text_report": report_text,
        "period_start": period_start,
        "period_end": period_end,
        "period_days": max(1, period_days),
        "txn_count": len(ordered_txns),
        "error": None,
    }


def _validation_passed(v) -> bool | None:
    """True / False when the statement validator says so; None when its result format is not recognised.
    (statement_validator.py was never shared, so the common key names are checked. Print one real result and add your key here if needed.)"""
    if isinstance(v, bool):
        return v
    if isinstance(v, dict):
        for k in ("is_valid", "valid", "passed", "ok", "success", "balances_match", "is_consistent", "is_consistent_statement"):
            if k in v:
                return bool(v[k])
        for k in ("errors", "mismatches", "issues", "failed_rows", "invalid_rows"):
            if k in v:
                return not v[k]
    return None


def _annualised_credits(total_credit, period_days: int) -> tuple[int, bool]:
    """Statement credits over its period -> a 12-month figure. The old sync used the raw total, so a 1-month statement
    under-stated annual income 12x. Second value True = period shorter than 5 months (rough estimate)."""
    months = Decimal(max(int(period_days), 1)) / Decimal("30.44")
    return int(_q0(_safe_decimal(total_credit) / months * Decimal("12"))), months < Decimal("5")


# ---------------------------------------------------------
# AUTOMATED SELF-TEST SUITE (RUN WITH: python app.py --test)
# ---------------------------------------------------------

def run_self_tests() -> tuple[bool, list[str]]:
    logs: list[str] = []
    all_ok = True

    def _check(cond: bool, msg: str):
        nonlocal all_ok
        if cond:
            logs.append(f"PASS: {msg}")
        else:
            all_ok = False
            logs.append(f"FAIL: {msg}")

    b64_logo, mime_logo = get_logo_base64()
    _check(
        b64_logo is not None and mime_logo in ("image/jpeg", "image/png", "image/webp"),
        f"Logo loaded & rendered on white ({mime_logo})",
    )
    _check(DEFAULT_STATE["active_tab"] == "welcome", "App defaults to Welcome icon page first")

    _check(_letters_only_text("Rahul+123*# Nair!", 25) == "Rahul Nair", "Name sanitizer strips all numbers and symbols")
    _check(_digits_only("dfdf&3", 6) == "3", "Pincode sanitizer extracts digits only")
    _check(_digits_only("c3&", 3) == "3", "Business vintage sanitizer extracts digits only")
    _check(_digits_only("vsd6&", 8) == "6", "PAT sanitizer extracts digits only")
    _check(not _is_valid_applicant_name("Rahul123") and not _is_valid_applicant_name("Rahul+Nair"), "Name validator rejects numbers & symbols")
    _check(18 in AGE_DROPDOWN_OPTIONS and 75 in AGE_DROPDOWN_OPTIONS and 76 not in AGE_DROPDOWN_OPTIONS, "Age dropdown covers 18 to 75 years")

    bad_state = dict(DEFAULT_STATE)
    bad_state.update({
        "s_name": "test+12",
        "s_mobile": "9999999999",
        "s_age": 78,
        "s_state": "Kerala",
        "s_pin": "dfdf&3",
        "s_emp_type": "Business",
        "s_biz_vintage": "c3&",
        "s_biz_inc_mode": "ITR",
        "s_itr_y1_pat": "vsd6&",
        "s_itr_y2_pat": "vsd&33",
        "s_product": "Business Loan",
        "s_purpose": "Business Expense",
        "s_emi_desired_tenure": "5 Years",
        "s_has_emi": "Yes",
        "s_emi_items": [{"amount": "abc&", "tenor": "1 Year +", "lender": "HDFC123"}],
        "dpdp_consent": False,
    })
    bad_errs = collect_soft_mistakes(bad_state)
    _check(len(bad_errs) >= 6, f"Validation caught {len(bad_errs)} invalid inputs across name, pincode, vintage, PAT, and EMI")

    good_state = dict(DEFAULT_STATE)
    good_state.update({
        "s_name": "Rahul Nair",
        "s_mobile": "+91 98471 50386",
        "s_age": 32,
        "s_state": "Kerala",
        "s_pin": "683578",
        "lp_collateral_val": "8,500,000",
        "s_emp_type": "Salaried",
        "s_product": "Home Loan",
        "s_purpose": "Home Purchase",
        "s_sal_net": "85000",
        "s_sal_mode": "Bank",
        "s_employer_category": "MNC / Govt",
        "s_work_exp_yrs": "6 Years",
        "s_emi_desired_tenure": "20 Years",
        "s_has_emi": "Yes",
        "s_emi_items": [{"amount": "12000", "tenor": "1 Year +", "lender": "HDFC Bank"}],
        "dpdp_consent": True,
    })
    good_errs = collect_soft_mistakes(good_state)
    _check(len(good_errs) == 0, "Valid salaried applicant passes all validation rules")

    mw = load_market_watch_cached()
    res = calculate_soft_eligibility(good_state, mw)
    _check(res["eligible_loan"] > Decimal("4000000"), f"Eligible loan computed accurately: {format_inr_int(res['eligible_loan'])}")
    _check(len(res["top3_banks"]) >= 1 and len(res["top3_nbfcs"]) >= 1, "Bank and NBFC rows generated")

    rep_bytes, rep_name, _ = _build_soft_report_bytes(res)
    _check(len(rep_bytes) > 200, f"Report generated ({rep_name}, {len(rep_bytes)} bytes)")

    # --- regression checks for the fixes in this version -------------------------------------------------------------------
    _check(_mobile_digits("+91 98471 50386") == "9847150386" and _mobile_digits("098471 50386") == "9847150386", "Mobile accepts +91 and leading 0")
    _check(len(_mobile_digits("98471503867")) == 11, "An 11-digit mobile is NOT silently truncated into a different number")
    _check(_digits_only("Rs. 1,80,000/-", 7) == "180000", "Amounts typed with commas / Rs keep every digit")
    _check(_mc(7) >= 12, "Digit boxes leave room for commas")
    cheat = dict(good_state)
    cheat.update({"s_emp_type": "Business", "s_biz_inc_mode": "GST", "s_gst_q1": "9000000", "s_gst_q2": "9000000", "s_gst_margin_pct": "90",
                  "s_product": "Business Loan", "s_sal_net": "", "s_work_exp_yrs": "", "s_biz_vintage": "6", "s_has_emi": "No", "s_emi_items": []})
    cheat_res = calculate_soft_eligibility(cheat, mw)
    _check(cheat_res["eligible_loan"] <= 5000000 and cheat_res["monthly_income"] <= Decimal("600000"),
           f"90% GST margin is capped; Business Loan stays within policy cap ({format_inr_int(cheat_res['eligible_loan'])})")
    _check(int(cheat_res["eligible_loan"]) % 10000 == 0, "Loan amount is rounded down to a clean 10,000")
    up_state = dict(good_state)
    up_state["s_emi_items"] = [{"amount": "12000", "tenor": "1 Year +", "lender": "HDFC"}, {"amount": "3000", "tenor": "< 1 Year", "lender": "SBI"}]
    up_res = calculate_soft_eligibility(up_state, mw)
    _check(up_res["closing_emi_total"] == 3000 and up_res["potential_uplift_loan"] > 0, "Uplift counts only the EMIs that end within a year")
    no_up = calculate_soft_eligibility(good_state, mw)
    _check(no_up["uplift_target_loan"] == 0, "No uplift number is invented when no EMI is closing")
    nocol = dict(good_state)
    nocol["lp_collateral_val"] = ""
    _check(calculate_soft_eligibility(nocol, mw)["eligible_loan"] == 0 and any(k == "collateral" and not ok for k, ok, _ in _mandatory_field_checks(nocol)),
           "Home Loan without a property value gets no amount and fails validation")
    wrong_pin = dict(good_state)
    wrong_pin["s_pin"] = "110001"
    _check(any(k == "pin_state" and not ok for k, ok, _ in _mandatory_field_checks(wrong_pin)), "A Delhi PIN with state Kerala is rejected")
    big_sal = dict(good_state)
    big_sal["s_sal_net"] = "9999999"
    _check(any(k == "salary" and not ok for k, ok, _ in _mandatory_field_checks(big_sal)), "A ₹99 lakh monthly salary is rejected")
    liar = dict(good_state)
    liar.update({"s_age": 22, "s_work_exp_yrs": "15 Years"})
    _check(any(k.startswith("consistency") for k, ok, _ in _mandatory_field_checks(liar) if not ok), "22 years old with 15 years of work is rejected")
    _check(xl_safe("=HYPERLINK(1)").startswith("'") and sanitize_tag("a;=b c") == "abc", "Spreadsheet formulas in UTM / text are neutralised")
    _check(lt.inr(1234567) == "₹12,34,567", "Indian number grouping")
    fb = _fallback_offers_df("Home Loan", "Salaried", Decimal("40000"), 20, mw, Decimal("8000000"))
    _check(len(fb[2]) == 2 and all("benchmark" in str(x).lower() for x in fb[2]["Lender"]), "Fallback shows benchmark rows only, no invented lenders")

    return all_ok, logs


if "--test" in sys.argv:
    ok, results = run_self_tests()
    for line in results:
        print(line)
    sys.exit(0 if ok else 1)


# ---------------------------------------------------------
# MAIN STREAMLIT UI RENDER
# ---------------------------------------------------------

mw_ctx = load_market_watch_cached()
pdf_path_str = mw_ctx.get("resolved_pdf_path")
logo_b64, logo_mime = get_logo_base64()
s = st.session_state

if logo_b64:
    logo_html = (
        f'<div class="lq-identity-lock" style="background:#FFFFFF !important;">'
        f'<img src="data:{logo_mime};base64,{logo_b64}" class="lq-logo-img" alt="loaniq" />'
        f'</div>'
    )
else:
    logo_html = (
        '<div class="lq-identity-lock" style="background:#FFFFFF !important;">'
        '<svg class="lq-svg-mark" viewBox="0 0 36 36" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">'
        '<rect x="2" y="2" width="32" height="32" rx="9" fill="#03274A"/>'
        '<path d="M10 23L16 17L20 21L27 13" stroke="#00E5B8" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>'
        '<circle cx="27" cy="13" r="2.6" fill="#009E7E"/>'
        '</svg>'
        '<div class="lq-wordmark-box"><span class="w1">loan</span><span class="w2">iq</span></div>'
        '</div>'
    )

# Single-line pure-white top bar with logo proportionally centered to top bar height & width
_logo_ok, _logo_msg = brand.verify_logo(APP_DIR / "assets")
if not _logo_ok:
    log.warning("brand lock: %s", _logo_msg)
_slim_bar = s.get("active_tab", "welcome") not in ("welcome", None, "")
top_bar_html = (
    f'<div class="lq-topbar-card{" lq-slim" if _slim_bar else ""}" style="background:#FFFFFF !important;background-color:#FFFFFF !important;">'
    f'<div class="lq-logo-center" style="background:#FFFFFF !important;">{logo_html}</div>'
    '</div>'
)
st.markdown(top_bar_html, unsafe_allow_html=True)

# ---------------------------------------------------------
# 3-STAGE NAVIGATION: WELCOME ICON GRID -> AUTO-HIDING STRIP -> FOCUSED MODULE
# ---------------------------------------------------------

MODULE_OPTIONS = [
    ("finance_iq", "⚡ Finance IQ — Loan Eligibility Check"),
    ("banking_iq", "🏦 Banking IQ — Bank Statement Analyzer"),
    ("credit_iq", "📊 Credit IQ — CIBIL Check & Readiness"),
    ("doc_iq", "📋 Doc IQ — Document Checklist"),
    ("loan_profiler", "🧭 Loan Profiler — Collateral & Savings"),
    ("market_watch", "📈 Market Watch — Top 20 Banks & NBFCs"),
    ("loan_calculators", "🧮 Calculators — EMI · LTV · Amortisation"),
    ("help_support", "💬 Help & Support"),
]
MODULE_KEYS = [m[0] for m in MODULE_OPTIONS]
MODULE_LABELS = {m[0]: m[1] for m in MODULE_OPTIONS}

WELCOME_ICONS = [
    ("finance_iq", "⚡", "Finance IQ"),
    ("banking_iq", "🏦", "Banking IQ"),
    ("credit_iq", "📊", "Credit IQ"),
    ("doc_iq", "📋", "Doc IQ"),
    ("loan_profiler", "🧭", "Loan Profiler"),
    ("market_watch", "📈", "Market Watch"),
    ("loan_calculators", "🧮", "Calculators"),
    ("help_support", "💬", "Help & Support"),
    ("finance_iq_hl", "🏠", "Home Loan"),
    ("finance_iq_bl", "💼", "Business Loan"),
]


TOOL_CARDS = [
    ("credit_iq", "📊", "Credit IQ", "CIBIL band check and loan readiness"),
    ("loan_calculators", "🧮", "Calculators", "EMI · LTV · Amortisation schedule"),
    ("banking_iq", "🏦", "Banking IQ", "Understand your bank statement"),
    ("doc_iq", "📋", "Doc IQ", "Your document checklist"),
    ("loan_profiler", "🧭", "Loan Profiler", "Collateral and savings fit"),
    ("market_watch", "📈", "Market Watch", "Bank and NBFC rate benchmarks"),
    ("help_support", "💬", "Help & Support", "FAQs and how to reach us"),
]


def _sec(n, title: str, sub: str = "", first: bool = False) -> None:
    """Numbered section header inside long forms (keeps a 20-field form readable)."""
    st.markdown(brand.section_header(n, title, sub, first), unsafe_allow_html=True)


def _activate_welcome_module(icon_key: str):
    st.session_state["alert_msg"] = ""
    st.session_state["show_module_strip"] = False
    if icon_key == "finance_iq_hl":
        st.session_state["s_product"] = "Home Loan"
        st.session_state["in_s_product"] = "Home Loan"
        st.session_state["active_tab"] = "finance_iq"
    elif icon_key == "finance_iq_bl":
        st.session_state["s_product"] = "Business Loan"
        st.session_state["in_s_product"] = "Business Loan"
        st.session_state["active_tab"] = "finance_iq"
    else:
        st.session_state["active_tab"] = icon_key


def _amt_input(label: str, default, key: str, max_digits: int = 9, container=None) -> int:
    """Rupee amount box that accepts '25,00,000', 'Rs. 25000/-' etc. and echoes the Indian-format value underneath."""
    box = container if container is not None else st
    raw = box.text_input(label, value=("" if default in (None, "", 0, "0") else str(default)), key=key,
                         max_chars=_mc(max_digits), placeholder="Digits only")
    d = _digits_only(raw, max_digits)
    val = int(d) if d else 0
    if val > 0:
        box.caption(lt.inr(val))
    return val


VALID_TABS = set(MODULE_KEYS) | {"welcome", "soft_dashboard", "hard_eligibility", "final_dashboard"}
if s.get("active_tab") not in VALID_TABS:
    s["active_tab"] = "welcome"

current_nav_key = (
    "finance_iq"
    if s["active_tab"] in ("finance_iq", "soft_dashboard", "hard_eligibility", "final_dashboard")
    else s["active_tab"]
)

def _popover_host(label: str, tip: str = ""):
    """A drop-down panel that works on every Streamlit version; falls back to an expander."""
    try:
        return st.popover(label, help=tip or None)
    except TypeError:
        return st.popover(label)
    except Exception:
        return st.expander(label)


def _go_module(key: str) -> None:
    """Open a feature from the menu, the round-button strip or the welcome grid."""
    s["alert_msg"] = ""
    s["show_module_strip"] = False
    s["active_tab"] = key
    st.rerun()


def _icon_btn(glyph: str, material: str, key: str, tip: str) -> bool:
    """Icon-only round button. Uses a Material icon (one colour, matches the palette); older Streamlit falls back to a text glyph."""
    try:
        return st.button(" ", key=key, help=tip, icon=f":material/{material}:")
    except TypeError:
        return st.button(glyph, key=key, help=tip)


def _menu_body() -> None:
    """The left menu pane: every tool as a round pastel icon with its name beside it. Choosing one closes the pane."""
    for _fk, _fi, _fname, _fhint, _ffill in brand.FEATURES:
        _here = _fk == current_nav_key
        with st.container(key=f"menurow_{_fk}"):
            _mi_col, _mn_col = st.columns([1, 4], vertical_alignment="center")
            with _mi_col:
                with st.container(key=f"{'fnon_' if _here else 'fn_'}{_fk}"):
                    if st.button(_fi, key=f"fnbtn_{_fk}", help=f"{_fname}: {_fhint}"):
                        _go_module(_fk)
            with _mn_col:
                with st.container(key=f"{'fnnameon_' if _here else 'fnname_'}{_fk}"):
                    if st.button(_fname, key=f"fnname_btn_{_fk}", help=_fhint, **stretch()):
                        _go_module(_fk)


# st.dialog closes by itself when a tool is chosen (st.rerun) or when the visitor taps outside / presses Esc
_dialog_factory = getattr(st, "dialog", None) or getattr(st, "experimental_dialog", None)
try:
    _menu_dialog = _dialog_factory("Menu")(_menu_body) if _dialog_factory else None
except Exception:
    _menu_dialog = None


if s["active_tab"] != "welcome":
    with st.container(key="hdr_row"):
        hdr_home_col, hdr_menu_col, hdr_title_col = st.columns([1, 1, 9], vertical_alignment="center")
        with hdr_home_col:
            with st.container(key="hdr_home"):
                if _icon_btn("\u2302", "home", "back_to_welcome_btn", "Home"):
                    s["show_module_strip"] = False
                    s["active_tab"] = "welcome"
                    st.rerun()
        with hdr_menu_col:
            with st.container(key="hdr_menu"):
                if _menu_dialog is not None:
                    if _icon_btn("\u2630", "menu", "menu_open_btn", "Menu: open any tool"):
                        _menu_dialog()
                else:                                    # very old Streamlit: the same list in a drop-down
                    with _popover_host("\u2630", "Menu"):
                        for m_key, m_label in MODULE_OPTIONS:
                            here = "\u25cf " if m_key == current_nav_key else ""
                            if st.button(f"{here}{m_label}", key=f"menu_{m_key}", **stretch()):
                                _go_module(m_key)
        with hdr_title_col:
            mod_label_text = MODULE_LABELS.get(current_nav_key, "Finance IQ \u2014 Loan Eligibility Check")
            _lead, _, _rest = mod_label_text.partition(" ")
            if _rest and not _lead.isascii():        # drop the leading emoji from the title
                mod_label_text = _rest
            st.markdown(f'<div class="lq-module-title-bar">{_esc(mod_label_text)}</div>', unsafe_allow_html=True)

if s.get("alert_msg"):
    st.error(s["alert_msg"])

active_tab = s["active_tab"]

if active_tab == "welcome":
    st.markdown(
        '<div class="lq-hero">'
        '<div class="lq-eyebrow">Free · about 2 minutes · no credit-report pull</div>'
        '<h1 class="lq-h1">Know your loan eligibility before you apply.</h1>'
        '<p class="lq-lead">See what banks and NBFCs are likely to offer on Home, Personal, Business loans and LAP, '
        'and what to fix first so your application is stronger.</p>'
        '<div class="lq-chips"><span class="lq-chip">✓ Instant estimate</span><span class="lq-chip">✓ Top 20 lenders compared</span>'
        '<span class="lq-chip">✓ Your data stays private</span></div>'
        '</div>',
        unsafe_allow_html=True,
    )
    with st.container(key="welcome_cta"):
        if st.button("Check my loan eligibility  →", key="welcome_cta_btn", type="primary", **stretch()):
            _activate_welcome_module("finance_iq")
            st.rerun()
    st.markdown('<div class="lq-label-sm">Explore every tool</div>', unsafe_allow_html=True)
    with st.container(key="wfgrid"):
        for _row in range(0, len(brand.FEATURES), 4):
            _wcols = st.columns(4)
            for _col, (_fk, _fi, _fname, _fhint, _ffill) in zip(_wcols, brand.FEATURES[_row:_row + 4]):
                with _col:
                    with st.container(key=f"wf_{_fk}"):
                        if st.button(_fi, key=f"wfbtn_{_fk}", help=f"{_fname}: {_fhint}"):
                            _activate_welcome_module(_fk)
                            st.rerun()
                    st.markdown(f'<div class="lq-feat-lab">{_esc(_fname)}</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="lq-note">loaniq shows <b>indicative estimates</b>, not a loan offer. The lender decides the final amount, rate and approval after verifying your documents.</div>',
        unsafe_allow_html=True,
    )

elif active_tab == "finance_iq":
    hard_locked = not bool(s.get("soft_completed"))
    soft_subtab, hard_subtab = st.tabs([
        "Soft Eligibility",
        "🔒 Hard Eligibility (Complete Soft Eligibility First)" if hard_locked else "Hard Eligibility",
    ])

    with soft_subtab:
        def _sanitize_name_cb():
            if "in_s_name" in st.session_state:
                st.session_state["in_s_name"] = _letters_only_text(st.session_state["in_s_name"], 25)
                s["s_name"] = st.session_state["in_s_name"]

        def _sanitize_location_cb():
            if "in_s_location" in st.session_state:
                st.session_state["in_s_location"] = _letters_only_text(st.session_state["in_s_location"], 20)
                s["s_location"] = st.session_state["in_s_location"]

        def _sanitize_pin_cb():
            if "in_s_pin" in st.session_state:
                st.session_state["in_s_pin"] = _digits_only(st.session_state["in_s_pin"], 6)
                s["s_pin"] = st.session_state["in_s_pin"]

        def _sanitize_mobile_cb():
            if "in_s_mobile" in st.session_state:
                st.session_state["in_s_mobile"] = _mobile_digits(st.session_state["in_s_mobile"])
                s["s_mobile"] = st.session_state["in_s_mobile"]

        def _sanitize_vintage_cb():
            if "in_s_biz_vintage" in st.session_state:
                d = _digits_only(st.session_state["in_s_biz_vintage"], 3)
                if d and int(d) > 100:
                    d = "100"
                st.session_state["in_s_biz_vintage"] = d
                s["s_biz_vintage"] = d

        def _make_digit_cb(w_key: str, s_key: str, max_d: int):
            def _cb():
                if w_key in st.session_state:
                    d = _digits_only(st.session_state[w_key], max_d)
                    st.session_state[w_key] = d
                    s[s_key] = d
            return _cb

        # Pre-clean text inputs before widget instantiation so invalid characters never linger
        if "in_s_name" in st.session_state:
            st.session_state["in_s_name"] = _letters_only_text(st.session_state["in_s_name"], 25)
        if "in_s_location" in st.session_state:
            st.session_state["in_s_location"] = _letters_only_text(st.session_state["in_s_location"], 20)
        if "in_s_pin" in st.session_state:
            st.session_state["in_s_pin"] = _digits_only(st.session_state["in_s_pin"], 6)
        if "in_s_mobile" in st.session_state:
            st.session_state["in_s_mobile"] = _mobile_digits(st.session_state["in_s_mobile"])
        if "in_s_biz_vintage" in st.session_state:
            d_bv = _digits_only(st.session_state["in_s_biz_vintage"], 3)
            if d_bv and int(d_bv) > 100:
                d_bv = "100"
            st.session_state["in_s_biz_vintage"] = d_bv

        for w_k, _, m_d in [
            ("in_y1", "s_itr_y1_pat", 8),
            ("in_y2", "s_itr_y2_pat", 8),
            ("in_q1", "s_gst_q1", 8),
            ("in_q2", "s_gst_q2", 8),
            ("in_gm", "s_gst_margin_pct", 2),
            ("in_bc", "s_bank_credits_annual", 9),
            ("in_mi", "s_cash_monthly_inc", 7),
            ("in_me", "s_cash_monthly_exp", 7),
            ("in_dp", "s_cash_daily_profit", 7),
            ("in_dd", "s_cash_days_per_month", 2),
            ("in_s_sal_net", "s_sal_net", 7),
            ("in_lp_collateral_val", "lp_collateral_val", 9),
        ]:
            if w_k in st.session_state:
                st.session_state[w_k] = _digits_only(st.session_state[w_k], m_d)

        for k_item in list(st.session_state.keys()):
            if k_item.startswith("in_emi_amt_"):
                st.session_state[k_item] = _digits_only(st.session_state[k_item], 7)
            elif k_item.startswith("in_emi_lender_"):
                st.session_state[k_item] = _letters_only_text(st.session_state[k_item], 25)

        _sync_widget_state_to_session(s)
        _render_sticky_progress_and_mistakes(s)

        st.markdown("### Soft Eligibility")
        st.caption("Takes about 2 minutes. Fields marked * are needed for your instant estimate and the Top 20 lender comparison.")
        _sec(1, "About you", "So lenders can match your location and age rules.", first=True)

        c1, c2, c3 = st.columns(3)
        with c1:
            st.markdown('Name<span class="req-star">*</span>', unsafe_allow_html=True)
            raw_name = st.text_input(
                "Name",
                value=_letters_only_text(s["s_name"], 25),
                max_chars=25,
                placeholder="Full name (letters A–Z only)",
                label_visibility="collapsed",
                key="in_s_name",
                on_change=_sanitize_name_cb,
            )
            s["s_name"] = _letters_only_text(raw_name, 25)

        with c2:
            st.markdown('Mobile No.<span class="req-star">*</span>', unsafe_allow_html=True)
            raw_mob = st.text_input(
                "Mobile No.",
                value=_mobile_digits(s["s_mobile"]),
                max_chars=18,
                placeholder="10-digit mobile (6–9); +91 is fine",
                label_visibility="collapsed",
                key="in_s_mobile",
                on_change=_sanitize_mobile_cb,
            )
            s["s_mobile"] = _mobile_digits(raw_mob)

        with c3:
            st.markdown('Age (Years)<span class="req-star">*</span>', unsafe_allow_html=True)
            cur_age_val = _safe_int(s["s_age"], 0) if s["s_age"] not in (None, "") else ""
            age_idx = AGE_DROPDOWN_OPTIONS.index(cur_age_val) if cur_age_val in AGE_DROPDOWN_OPTIONS else 0
            picked_age = st.selectbox(
                "Age (Years)",
                options=AGE_DROPDOWN_OPTIONS,
                format_func=lambda x: "Select Age (18–75)" if x == "" else f"{x} Years",
                index=age_idx,
                label_visibility="collapsed",
                key="in_s_age",
            )
            s["s_age"] = int(picked_age) if picked_age != "" else None

        c4, c5, c6, c7 = st.columns([1.2, 1.0, 1.2, 1.0])
        with c4:
            st.markdown('State<span class="req-star">*</span>', unsafe_allow_html=True)
            state_choices = [""] + INDIAN_STATES
            s["s_state"] = st.selectbox(
                "State",
                options=state_choices,
                format_func=lambda x: "Select State" if x == "" else x,
                index=state_choices.index(s["s_state"]) if s["s_state"] in state_choices else 0,
                label_visibility="collapsed",
                key="in_s_state",
            )

        with c5:
            st.markdown('Pincode<span class="req-star">*</span>', unsafe_allow_html=True)
            raw_pin = st.text_input(
                "Pincode",
                value=_digits_only(s["s_pin"], 6),
                max_chars=14,
                placeholder="6-digit PIN (digits only)",
                label_visibility="collapsed",
                key="in_s_pin",
                on_change=_sanitize_pin_cb,
            )
            s["s_pin"] = _digits_only(raw_pin, 6)

        with c6:
            st.markdown('<span class="lq-lab">Location (Optional)</span>', unsafe_allow_html=True)
            raw_loc = st.text_input(
                "Location (Optional)",
                value=_letters_only_text(s["s_location"], 20),
                max_chars=20,
                placeholder="City / town (letters only)",
                label_visibility="collapsed",
                key="in_s_location",
                on_change=_sanitize_location_cb,
            )
            s["s_location"] = _letters_only_text(raw_loc, 20)

        with c7:
            st.markdown("&nbsp;", unsafe_allow_html=True)
            s["s_nri"] = st.checkbox("NRI", value=bool(s["s_nri"]), key="in_s_nri")

        _sec(2, "What you need", "Product and purpose decide which lenders and limits apply.")
        p1, p2, p3 = st.columns(3)
        with p1:
            st.markdown('Employment Type<span class="req-star">*</span>', unsafe_allow_html=True)
            emp_choices = ["", "Salaried", "Business"]
            s["s_emp_type"] = st.selectbox(
                "Employment Type",
                options=emp_choices,
                format_func=lambda x: "Select Employment Type" if x == "" else x,
                index=emp_choices.index(s["s_emp_type"]) if s["s_emp_type"] in emp_choices else 0,
                label_visibility="collapsed",
                key="in_s_emp_type",
            )

        with p2:
            st.markdown('Product<span class="req-star">*</span>', unsafe_allow_html=True)
            product_choices = ["", "Home Loan", "LAP", "Personal Loan", "Business Loan"]
            s["s_product"] = st.selectbox(
                "Product",
                options=product_choices,
                format_func=lambda x: "Select Product" if x == "" else x,
                index=product_choices.index(s["s_product"]) if s["s_product"] in product_choices else 0,
                label_visibility="collapsed",
                key="in_s_product",
            )

        with p3:
            st.markdown('Purpose of Loan<span class="req-star">*</span>', unsafe_allow_html=True)
            purpose_choices = [""] + LOAN_PURPOSES
            s["s_purpose"] = st.selectbox(
                "Purpose of Loan",
                options=purpose_choices,
                format_func=lambda x: "Select Purpose" if x == "" else x,
                index=purpose_choices.index(s["s_purpose"]) if s["s_purpose"] in purpose_choices else 0,
                label_visibility="collapsed",
                key="in_s_purpose",
            )

        if s["s_purpose"] == "Others":
            st.markdown('Specify Purpose<span class="req-star">*</span>', unsafe_allow_html=True)
            raw_op = st.text_input(
                "Specify Purpose",
                value=s["s_other_purpose"],
                max_chars=80,
                placeholder="Enter loan purpose",
                label_visibility="collapsed",
                key="in_s_other_purpose",
            )
            s["s_other_purpose"] = _clamp_text(raw_op, 80)

        if s["s_product"] in ("Home Loan", "LAP"):
            raw_col = st.text_input(
                "Estimated Property / Collateral Value (₹) *",
                value=_digits_only(str(s["lp_collateral_val"]), 9),
                max_chars=17,
                placeholder="Digits only, e.g. 6500000 (required)",
                key="in_lp_collateral_val",
                on_change=_make_digit_cb("in_lp_collateral_val", "lp_collateral_val", 9),
            )
            s["lp_collateral_val"] = _digits_only(raw_col, 9)

        cur_desired_ten = str(s.get("s_emi_desired_tenure", ""))
        ten_idx_default = (
            DESIRED_TENURE_CHOICES.index(cur_desired_ten)
            if cur_desired_ten in DESIRED_TENURE_CHOICES
            else 0
        )

        if s["s_emp_type"] == "Salaried":
            _sec(3, "Your income", "Use your average take-home pay.")
            sc1, sc2, sc3, sc4 = st.columns(4)
            with sc1:
                st.markdown('Avg Net Monthly Salary (₹)<span class="req-star">*</span>', unsafe_allow_html=True)
                raw_sal = st.text_input(
                    "Avg Net Monthly Salary (₹)",
                    value=_digits_only(str(s["s_sal_net"]), 7),
                    max_chars=15,
                    placeholder="Digits only",
                    label_visibility="collapsed",
                    key="in_s_sal_net",
                    on_change=_make_digit_cb("in_s_sal_net", "s_sal_net", 7),
                )
                s["s_sal_net"] = _digits_only(raw_sal, 7)

            with sc2:
                st.markdown('Salary Mode<span class="req-star">*</span>', unsafe_allow_html=True)
                sal_mode_choices = ["", "Bank", "Cash"]
                s["s_sal_mode"] = st.selectbox(
                    "Salary Mode",
                    options=sal_mode_choices,
                    format_func=lambda x: "Select Salary Mode" if x == "" else x,
                    index=sal_mode_choices.index(s["s_sal_mode"]) if s["s_sal_mode"] in sal_mode_choices else 0,
                    label_visibility="collapsed",
                    key="in_s_sal_mode",
                )

            with sc3:
                st.markdown('Employer Category<span class="req-star">*</span>', unsafe_allow_html=True)
                emp_cat_choices = ["", "MNC / Govt", "Pvt / Others"]
                s["s_employer_category"] = st.selectbox(
                    "Employer Category",
                    options=emp_cat_choices,
                    format_func=lambda x: "Select Category" if x == "" else x,
                    index=emp_cat_choices.index(s["s_employer_category"]) if s["s_employer_category"] in emp_cat_choices else 0,
                    label_visibility="collapsed",
                    key="in_s_employer_category",
                )

            with sc4:
                st.markdown('Work Experience<span class="req-star">*</span>', unsafe_allow_html=True)
                cur_exp = str(s.get("s_work_exp_yrs", ""))
                exp_idx = WORK_EXP_OPTIONS.index(cur_exp) if cur_exp in WORK_EXP_OPTIONS else 0
                s["s_work_exp_yrs"] = st.selectbox(
                    "Work Experience",
                    options=WORK_EXP_OPTIONS,
                    format_func=lambda x: "Select Years" if x == "" else x,
                    index=exp_idx,
                    label_visibility="collapsed",
                    key="in_s_work_exp_yrs",
                )

            st.markdown('Desired Tenure<span class="req-star">*</span>', unsafe_allow_html=True)
            s["s_emi_desired_tenure"] = st.selectbox(
                "Desired Tenure",
                options=DESIRED_TENURE_CHOICES,
                format_func=lambda x: "Select Desired Tenure" if x == "" else x,
                index=ten_idx_default,
                label_visibility="collapsed",
                key="in_s_emi_desired_tenure_sal",
            )
        elif s["s_emp_type"] == "Business":
            _sec(3, "Your business income", "Use figures from your ITR, GST or bank credits.")
            bc1, bc2, bc3 = st.columns(3)
            with bc1:
                st.markdown('Business Vintage (Years)<span class="req-star">*</span>', unsafe_allow_html=True)
                raw_bv = st.text_input(
                    "Business Vintage (Years)",
                    value=_digits_only(str(s["s_biz_vintage"]), 3),
                    max_chars=11,
                    placeholder="1–100 (digits only)",
                    label_visibility="collapsed",
                    key="in_s_biz_vintage",
                    on_change=_sanitize_vintage_cb,
                )
                bv_clean = _digits_only(raw_bv, 3)
                if bv_clean and int(bv_clean) > 100:
                    bv_clean = "100"
                s["s_biz_vintage"] = bv_clean

            with bc2:
                st.markdown('Income Basis<span class="req-star">*</span>', unsafe_allow_html=True)
                biz_modes = ["", "ITR", "GST", "Bank income", "Cash"]
                s["s_biz_inc_mode"] = st.selectbox(
                    "Income Basis",
                    options=biz_modes,
                    format_func=lambda x: "Select Income Basis" if x == "" else x,
                    index=biz_modes.index(s["s_biz_inc_mode"]) if s["s_biz_inc_mode"] in biz_modes else 0,
                    label_visibility="collapsed",
                    key="in_s_biz_inc_mode",
                )

            with bc3:
                st.markdown('Desired Tenure<span class="req-star">*</span>', unsafe_allow_html=True)
                s["s_emi_desired_tenure"] = st.selectbox(
                    "Desired Tenure",
                    options=DESIRED_TENURE_CHOICES,
                    format_func=lambda x: "Select Desired Tenure" if x == "" else x,
                    index=ten_idx_default,
                    label_visibility="collapsed",
                    key="in_s_emi_desired_tenure_biz",
                )

            if s["s_biz_inc_mode"] == "ITR":
                i1, i2 = st.columns(2)
                with i1:
                    st.markdown('Year 1 PAT (₹)<span class="req-star">*</span>', unsafe_allow_html=True)
                    s["s_itr_y1_pat"] = _digits_only(
                        st.text_input(
                            "Year 1 PAT (₹)",
                            value=_digits_only(str(s["s_itr_y1_pat"]), 8),
                            max_chars=16,
                            placeholder="Digits only",
                            label_visibility="collapsed",
                            key="in_y1",
                            on_change=_make_digit_cb("in_y1", "s_itr_y1_pat", 8),
                        ),
                        8,
                    )
                with i2:
                    st.markdown('Year 2 PAT (₹)<span class="req-star">*</span>', unsafe_allow_html=True)
                    s["s_itr_y2_pat"] = _digits_only(
                        st.text_input(
                            "Year 2 PAT (₹)",
                            value=_digits_only(str(s["s_itr_y2_pat"]), 8),
                            max_chars=16,
                            placeholder="Digits only",
                            label_visibility="collapsed",
                            key="in_y2",
                            on_change=_make_digit_cb("in_y2", "s_itr_y2_pat", 8),
                        ),
                        8,
                    )
            elif s["s_biz_inc_mode"] == "GST":
                g1, g2, g3 = st.columns(3)
                with g1:
                    st.markdown('Q1 Turnover (₹)<span class="req-star">*</span>', unsafe_allow_html=True)
                    s["s_gst_q1"] = _digits_only(
                        st.text_input(
                            "Q1 Turnover (₹)",
                            value=_digits_only(str(s["s_gst_q1"]), 8),
                            max_chars=16,
                            placeholder="Digits only",
                            label_visibility="collapsed",
                            key="in_q1",
                            on_change=_make_digit_cb("in_q1", "s_gst_q1", 8),
                        ),
                        8,
                    )
                with g2:
                    st.markdown('Q2 Turnover (₹)<span class="req-star">*</span>', unsafe_allow_html=True)
                    s["s_gst_q2"] = _digits_only(
                        st.text_input(
                            "Q2 Turnover (₹)",
                            value=_digits_only(str(s["s_gst_q2"]), 8),
                            max_chars=16,
                            placeholder="Digits only",
                            label_visibility="collapsed",
                            key="in_q2",
                            on_change=_make_digit_cb("in_q2", "s_gst_q2", 8),
                        ),
                        8,
                    )
                with g3:
                    st.markdown('Industry Margin (% — 5–95)<span class="req-star">*</span>', unsafe_allow_html=True)
                    s["s_gst_margin_pct"] = _digits_only(
                        st.text_input(
                            "Industry Margin (%)",
                            value=_digits_only(str(s["s_gst_margin_pct"]), 2),
                            max_chars=10,
                            placeholder="5–95",
                            label_visibility="collapsed",
                            key="in_gm",
                            on_change=_make_digit_cb("in_gm", "s_gst_margin_pct", 2),
                        ),
                        2,
                    )
            elif s["s_biz_inc_mode"] == "Bank income":
                st.markdown('Annual Bank Credits (₹)<span class="req-star">*</span>', unsafe_allow_html=True)
                s["s_bank_credits_annual"] = _digits_only(
                    st.text_input(
                        "Annual Bank Credits (₹)",
                        value=_digits_only(str(s["s_bank_credits_annual"]), 9),
                        max_chars=17,
                        placeholder="Digits only",
                        label_visibility="collapsed",
                        key="in_bc",
                        on_change=_make_digit_cb("in_bc", "s_bank_credits_annual", 9),
                    ),
                    9,
                )
            elif s["s_biz_inc_mode"] == "Cash":
                d1, d2, d3, d4, d5 = st.columns(5)
                with d1:
                    st.markdown('Monthly Income (₹)<span class="req-star">*</span>', unsafe_allow_html=True)
                    s["s_cash_monthly_inc"] = _digits_only(
                        st.text_input(
                            "Monthly Income (₹)",
                            value=_digits_only(str(s["s_cash_monthly_inc"]), 7),
                            max_chars=15,
                            placeholder="Digits only",
                            label_visibility="collapsed",
                            key="in_mi",
                            on_change=_make_digit_cb("in_mi", "s_cash_monthly_inc", 7),
                        ),
                        7,
                    )
                with d2:
                    st.markdown('<span class="lq-lab">Monthly Expense (₹)</span>', unsafe_allow_html=True)
                    s["s_cash_monthly_exp"] = _digits_only(
                        st.text_input(
                            "Monthly Expense (₹)",
                            value=_digits_only(str(s["s_cash_monthly_exp"]), 7),
                            max_chars=15,
                            placeholder="Digits only",
                            label_visibility="collapsed",
                            key="in_me",
                            on_change=_make_digit_cb("in_me", "s_cash_monthly_exp", 7),
                        ),
                        7,
                    )
                with d3:
                    st.markdown('Daily Profit (₹)<span class="req-star">*</span>', unsafe_allow_html=True)
                    s["s_cash_daily_profit"] = _digits_only(
                        st.text_input(
                            "Daily Profit (₹)",
                            value=_digits_only(str(s["s_cash_daily_profit"]), 7),
                            max_chars=15,
                            placeholder="Digits only",
                            label_visibility="collapsed",
                            key="in_dp",
                            on_change=_make_digit_cb("in_dp", "s_cash_daily_profit", 7),
                        ),
                        7,
                    )
                with d4:
                    st.markdown('Days / Month (1–31)<span class="req-star">*</span>', unsafe_allow_html=True)
                    s["s_cash_days_per_month"] = _digits_only(
                        st.text_input(
                            "Days / Month",
                            value=_digits_only(str(s["s_cash_days_per_month"]), 2),
                            max_chars=10,
                            placeholder="1–31",
                            label_visibility="collapsed",
                            key="in_dd",
                            on_change=_make_digit_cb("in_dd", "s_cash_days_per_month", 2),
                        ),
                        2,
                    )
                with d5:
                    st.markdown('Cash Profit Verified?<span class="req-star">*</span>', unsafe_allow_html=True)
                    cv_choices = ["", "Yes", "No"]
                    s["s_cash_verified"] = st.selectbox(
                        "Cash Profit Verified?",
                        options=cv_choices,
                        format_func=lambda x: "Select" if x == "" else x,
                        index=cv_choices.index(s["s_cash_verified"]) if s["s_cash_verified"] in cv_choices else 0,
                        label_visibility="collapsed",
                        key="in_cv",
                    )

        _sec(4, "Existing EMIs", "Include every running loan and credit-card EMI.")
        emi_radio_choices = ["No", "Yes"]
        cur_has_emi = s.get("s_has_emi", "")
        radio_idx = emi_radio_choices.index(cur_has_emi) if cur_has_emi in emi_radio_choices else None
        picked_emi = st.radio(
            "Any Existing EMI Obligation? *",
            options=emi_radio_choices,
            index=radio_idx,
            horizontal=True,
            key="in_s_has_emi",
        )
        if picked_emi is not None:
            s["s_has_emi"] = picked_emi

        if s["s_has_emi"] == "Yes":
            emi_list = list(s.get("s_emi_items") or [{"amount": "", "tenor": "", "lender": ""}])
            if not emi_list:
                emi_list = [{"amount": "", "tenor": "", "lender": ""}]

            for idx_e, item_e in enumerate(emi_list):
                def _make_emi_amt_cb(i_row: int):
                    k_a = f"in_emi_amt_{i_row}"
                    def _cb():
                        if k_a in st.session_state:
                            st.session_state[k_a] = _digits_only(st.session_state[k_a], 7)
                    return _cb

                def _make_emi_lnd_cb(i_row: int):
                    k_l = f"in_emi_lender_{i_row}"
                    def _cb():
                        if k_l in st.session_state:
                            st.session_state[k_l] = _letters_only_text(st.session_state[k_l], 25)
                    return _cb

                st.markdown(f"**EMI Obligation #{idx_e + 1}**")
                e1, e2, e3, e4 = st.columns([2.2, 2.0, 2.4, 0.8])
                with e1:
                    st.markdown('EMI Amount (₹)<span class="req-star">*</span>', unsafe_allow_html=True)
                    amt_in = st.text_input(
                        f"EMI Amount #{idx_e + 1}",
                        value=_digits_only(str(item_e.get("amount", "")), 7),
                        max_chars=15,
                        placeholder="Digits only",
                        label_visibility="collapsed",
                        key=f"in_emi_amt_{idx_e}",
                        on_change=_make_emi_amt_cb(idx_e),
                    )
                    item_e["amount"] = _digits_only(amt_in, 7)

                with e2:
                    st.markdown('Remaining Tenure<span class="req-star">*</span>', unsafe_allow_html=True)
                    cur_ten = item_e.get("tenor", "")
                    ten_idx = REMAINING_EMI_TENOR_OPTIONS.index(cur_ten) if cur_ten in REMAINING_EMI_TENOR_OPTIONS else 0
                    item_e["tenor"] = st.selectbox(
                        f"Remaining Tenure #{idx_e + 1}",
                        options=REMAINING_EMI_TENOR_OPTIONS,
                        format_func=lambda x: "Select Remaining Tenure *" if x == "" else x,
                        index=ten_idx,
                        label_visibility="collapsed",
                        key=f"in_emi_tenor_{idx_e}",
                    )

                with e3:
                    st.markdown('<span class="lq-lab">Bank / NBFC Name (Optional)</span>', unsafe_allow_html=True)
                    raw_lender = st.text_input(
                        f"Bank / NBFC #{idx_e + 1}",
                        value=_letters_only_text(str(item_e.get("lender", "")), 25),
                        max_chars=25,
                        placeholder="Letters only",
                        label_visibility="collapsed",
                        key=f"in_emi_lender_{idx_e}",
                        on_change=_make_emi_lnd_cb(idx_e),
                    )
                    item_e["lender"] = _letters_only_text(raw_lender, 25)

                with e4:
                    st.markdown("&nbsp;", unsafe_allow_html=True)
                    if len(emi_list) > 1 and st.button("✕", key=f"rem_emi_{idx_e}", help="Remove this EMI row"):
                        emi_list.pop(idx_e)
                        s["s_emi_items"] = emi_list
                        _clear_emi_widget_keys()
                        st.rerun()

            s["s_emi_items"] = emi_list
            if len(emi_list) >= MAX_EMI_ROWS:
                st.caption(f"Maximum {MAX_EMI_ROWS} EMI rows reached.")
            elif st.button("+ Add Another EMI", key="add_more_emi_btn"):
                s["s_emi_items"] = emi_list + [{"amount": "", "tenor": "", "lender": ""}]
                _clear_emi_widget_keys()
                st.rerun()

        _sec(5, "Consent", "Needed so we can calculate and keep your result.")
        s["dpdp_consent"] = st.checkbox(
            "I consent to loaniq processing my contact and financial inputs under India's DPDP Act to compute indicative loan eligibility and match bank/NBFC benchmarks. *",
            value=bool(s.get("dpdp_consent", False)),
            key="in_dpdp_consent",
        )

        st.markdown("<br/>", unsafe_allow_html=True)
        if st.button("Check Eligibility & Open Dashboard →", type="primary", **stretch()):
            _sync_widget_state_to_session(s)
            s["soft_submitted_once"] = True
            mistakes_now = collect_soft_mistakes(s)
            if mistakes_now:
                s["soft_click_errors"] = mistakes_now
                s["alert_msg"] = ""
            else:
                s["soft_click_errors"] = []
                s["soft_submitted_once"] = False
                s["alert_msg"] = ""
                calc_out = calculate_soft_eligibility(s, mw_bundle=mw_ctx)
                s["soft_result"] = calc_out
                s["soft_result_data"] = calc_out
                s["soft_completed"] = True
                _record_lead(
                    stage_label="Soft Eligibility",
                    s=s,
                    eligible_amt=int(calc_out["eligible_loan"]),
                    tenure_yrs=int(calc_out["effective_tenure_years"]),
                    emi_est=int(calc_out["indicative_emi"]),
                    status=calc_out["policy_status"],
                )
                s["active_tab"] = "soft_dashboard"
            st.rerun()

    with hard_subtab:
        if hard_locked:
            st.warning("Hard Eligibility is locked until Soft Eligibility is completed.")
        else:
            st.markdown(
                '<div class="lq-inapp-banner">📱 <strong>Opened from Instagram or Facebook?</strong> If PDF file upload does not open inside the app browser, tap <strong>⋮ / •••</strong> at the top-right corner and select <strong>Open in Chrome / Safari</strong>.</div>',
                unsafe_allow_html=True,
            )
            hard_out = render_hard_eligibility_section(
                soft_completed=bool(s.get("soft_completed")),
                soft_result=s.get("soft_result") or s.get("soft_result_data"),
                pdf_path=pdf_path_str,
            )
            if hard_out is not None:
                s["hard_completed"] = True
                s["hard_result"] = hard_out
                s["hard_result_data"] = hard_out
                _record_lead(
                    stage_label="Hard Eligibility",
                    s=s,
                    eligible_amt=_safe_int(hard_out.get("approved_max_loan", 0)),
                    tenure_yrs=_safe_int(hard_out.get("tenure_years", 0)),
                    emi_est=_safe_int(hard_out.get("indicative_emi", 0)),
                    status=str(hard_out.get("sanction_status", "")),
                )
                s["active_tab"] = "final_dashboard"
                st.rerun()

elif active_tab == "soft_dashboard" and not (s.get("soft_result") or s.get("soft_completed")):
    # FIX: reaching this page with an empty form used to compute and show an "eligibility" for a blank applicant.
    st.warning("Fill in the Soft Eligibility form first. There is nothing to show yet.")
    if st.button("← Go to Soft Eligibility", type="primary", key="sd_empty_go_soft", **stretch()):
        s["active_tab"] = "finance_iq"
        st.rerun()

elif active_tab == "soft_dashboard":
    res = s.get("soft_result") or calculate_soft_eligibility(s, mw_bundle=mw_ctx)

    st.markdown(
        '<div class="lq-inapp-banner">📱 <strong>Instagram / Facebook Browser Tip:</strong> If the PDF report button below does not start downloading inside Instagram/Facebook, tap <strong>⋮ / •••</strong> (top-right) → <strong>Open in Chrome / Safari</strong>.</div>',
        unsafe_allow_html=True,
    )

    ctrl1, ctrl2, ctrl3 = st.columns([2.2, 1.2, 1.2])
    with ctrl2:
        rep_bytes, rep_name, rep_mime = _build_soft_report_bytes(res)
        st.download_button(
            label="⬇ Download report (PDF)",
            data=rep_bytes,
            file_name=rep_name,
            mime=rep_mime,
            **stretch(),
        )
    with ctrl3:
        toggle_lbl = "Show offer details" if s.get("hide_offer_details") else "Remove offer details"
        if st.button(toggle_lbl, key="btn_toggle_offer_details", **stretch()):
            s["hide_offer_details"] = not bool(s.get("hide_offer_details"))
            st.rerun()

    _render_loaniq_html_dashboard(res, hide_offers=bool(s.get("hide_offer_details")))

    b1, b2, b3 = st.columns(3)
    if b1.button("← Edit soft eligibility", **stretch()):
        s["active_tab"] = "finance_iq"
        st.rerun()
    if b2.button("📈 Open Full Market Watch", **stretch()):
        s["active_tab"] = "market_watch"
        st.rerun()
    if b3.button("Check hard eligibility →", type="primary", **stretch()):
        s["alert_msg"] = ""
        s["active_tab"] = "hard_eligibility"
        st.rerun()

elif active_tab == "hard_eligibility":
    st.markdown(
        '<div class="lq-inapp-banner">📱 <strong>Opened from Instagram or Facebook?</strong> If PDF file upload does not open inside the app browser, tap <strong>⋮ / •••</strong> at the top-right corner and select <strong>Open in Chrome / Safari</strong>.</div>',
        unsafe_allow_html=True,
    )
    hard_out = render_hard_eligibility_section(
        soft_completed=bool(s.get("soft_completed")),
        soft_result=s.get("soft_result") or s.get("soft_result_data"),
        pdf_path=pdf_path_str,
    )
    if hard_out is not None:
        s["hard_completed"] = True
        s["hard_result"] = hard_out
        s["hard_result_data"] = hard_out
        _record_lead(
            stage_label="Hard Eligibility",
            s=s,
            eligible_amt=_safe_int(hard_out.get("approved_max_loan", 0)),
            tenure_yrs=_safe_int(hard_out.get("tenure_years", 0)),
            emi_est=_safe_int(hard_out.get("indicative_emi", 0)),
            status=str(hard_out.get("sanction_status", "")),
        )
        s["active_tab"] = "final_dashboard"
        st.rerun()

elif active_tab == "final_dashboard":
    hr = s.get("hard_result") or s.get("hard_result_data")
    if not hr:
        st.warning("Complete Hard Eligibility first to view the Final Approval Dashboard.")
        if st.button("← Go to Hard Eligibility", type="primary", **stretch()):
            s["active_tab"] = "hard_eligibility"
            st.rerun()
    else:
        st.markdown(
            f"""
            <div class="soft-hero-banner">
                <div style="font-size:0.82rem; font-weight:800; letter-spacing:0.06em; text-transform:uppercase; color:#00E5B8 !important;">
                    Final Approval Dashboard • {_esc(hr.get('sanction_status', ''))} • {_esc(s.get('s_name') or 'Applicant')}
                </div>
                <h2 style="margin:0.2rem 0 0 0; font-size:1.3rem; font-weight:800;">
                    Indicative Eligible Loan ({_esc(hr.get('product', ''))} — {_esc(hr.get('employment_type', ''))})
                </h2>
                <div class="soft-hero-amt">{_esc(format_inr(hr.get('approved_max_loan', 0)))}</div>
                <div style="font-size:0.92rem;">
                    Hard Score: <strong>{_safe_int(hr.get('score_pct', 0))} / 100</strong> &nbsp;•&nbsp;
                    Checklist Passed: <strong>{_safe_int(hr.get('passed_count', 0))} / {_safe_int(hr.get('total_items', 0))}</strong> &nbsp;•&nbsp;
                    Tenure: <strong>{_safe_int(hr.get('tenure_years', 0))} Years ({_safe_int(hr.get('tenure_months', 0))} mos)</strong> &nbsp;•&nbsp;
                    Indicative EMI: <strong>{_esc(format_inr(hr.get('indicative_emi', 0)))} / mo</strong>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        for blk in hr.get("blockers", []):
            st.error(f"Hard Blocker: {blk}")
        for flg in hr.get("red_flags", []):
            st.warning(f"Hard Flag: {flg}")

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Qualifying Income", format_inr(hr.get("qualifying_income", 0)))
        m2.metric("Net Obligations", format_inr(hr.get("net_obligations", 0)))
        m3.metric("Top Banks Limit", format_inr(hr.get("banks_loan", 0)))
        m4.metric("Top NBFCs Limit", format_inr(hr.get("nbfcs_loan", 0)))

        q_inc = max(Decimal("0"), _safe_decimal(hr.get("qualifying_income", 0)))
        n_obl = max(Decimal("0"), _safe_decimal(hr.get("net_obligations", 0)))
        hr_ten = max(1, _safe_int(hr.get("tenure_years", 10), 10, 1, 35))
        hr_prod = str(hr.get("product", s.get("s_product", "Home Loan")))
        hr_emp = str(hr.get("employment_type", s.get("s_emp_type", "Salaried")))
        collat_val = Decimal(str(_digits_to_int(str(s.get("lp_collateral_val", "")), 9)))
        mw_bm_hr = _get_benchmark_row(mw_ctx, hr_prod)
        mw_foir_hr = (_safe_decimal(mw_bm_hr["foir_benchmark_pct"], "65") / Decimal("100")) if (mw_bm_hr and mw_bm_hr.get("foir_benchmark_pct") is not None) else Decimal("0.65")
        hr_avail_emi = max(Decimal("0"), q_inc * mw_foir_hr - n_obl)
        if hr.get("blockers") or _safe_int(hr.get("approved_max_loan", 0)) <= 0:
            hr_avail_emi = Decimal("0")   # a blocked / declined profile is not shown lender loan amounts

        mw_b3, mw_n3, _, mw_all20 = _build_lender_offer_tiers(
            prod_key=hr_prod,
            emp_type=hr_emp,
            monthly_income=q_inc,
            existing_emi=n_obl,
            eligible_emi=hr_avail_emi,
            eff_tenure_yrs=hr_ten,
            mw_bundle=mw_ctx,
            collateral_value=collat_val,
        )

        if mw_b3 or mw_n3:
            st.markdown("### Market Watch Top 3 Banks & Top 3 NBFCs (Post-Hard Underwriting)")
            _render_top3_market_offers(mw_b3, mw_n3)
            if isinstance(mw_all20, pd.DataFrame) and not mw_all20.empty:
                disp_cols = [
                    c for c in [
                        "Rank", "Lender", "Category", "ROI Range", "FOIR (%)",
                        "LTV (%)", "Tenure", "Max Eligible Loan", "Est. Starting EMI",
                        "Foreclosure", "Part-Payment", "Source quality",
                    ] if c in mw_all20.columns
                ]
                with st.expander("Compare Market Watch Lenders for Approved Profile", expanded=False):
                    st.dataframe(mw_all20[disp_cols], **stretch(), hide_index=True)

        st.markdown("---")
        fb1, fb2, fb3 = st.columns(3)
        if fb1.button("← Edit Hard Eligibility Checklist", **stretch()):
            s["active_tab"] = "hard_eligibility"
            st.rerun()
        if fb2.button("📈 Open Market Watch", **stretch()):
            s["active_tab"] = "market_watch"
            st.rerun()
        if fb3.button("← Back to Soft Eligibility", **stretch()):
            s["active_tab"] = "finance_iq"
            st.rerun()

elif active_tab == "market_watch":
    mw_top_r1, mw_top_r2 = st.columns([4, 1])
    with mw_top_r1:
        if not mw_ctx.get("benchmarks_verified"):
            st.warning("Benchmarks not verified: the latest benchmark file is not loaded, so the figures below are indicative defaults."
                       + (f" Owner: place `{bs_store.WORKBOOK_NAME}` next to app.py and press Reload." if s.get("owner_authenticated") else ""))
            if s.get("owner_authenticated") and mw_ctx.get("benchmark_warnings"):
                st.caption("Owner: " + _md_plain(" | ".join(str(w) for w in mw_ctx["benchmark_warnings"][:3]), 400))
        else:
            st.caption(f"Benchmark source: {_esc(mw_ctx.get('benchmark_label', 'Quarterly benchmark'))}")
    with mw_top_r2:
        if st.button(
            "🔄 Reload",
            **stretch(),
            help=f"Reload the benchmark from {bs_store.WORKBOOK_NAME}",
        ):
            load_market_watch_cached.clear()
            st.rerun()
    mw_rendered = False
    if mw_ctx.get("benchmark_store") is not None:
        try:
            _render_market_watch_tab(mw_ctx, s)
            mw_rendered = True
        except Exception:
            log.exception("market watch workbook renderer failed")
            st.error("The Market Watch table could not be drawn right now. The benchmark summary is shown instead.")
    if not mw_rendered and callable(_mw_render_fn):
        try:
            _mw_render_fn(
                mw_bundle=mw_ctx,
                default_app_product=s.get("s_product", "Home Loan"),
                active_eligibility_context=s.get("soft_result"),
            )
            mw_rendered = True
        except Exception:
            log.exception("market watch renderer failed")
            st.error("The full Market Watch table could not be drawn right now. The benchmark summary is shown instead.")
    if not mw_rendered:
        bm_rows = []
        for p_name, p_data in (mw_ctx.get("benchmarks") or {}).items():
            bm_rows.append({"Product": p_name, **{k: v for k, v in p_data.items()}})
        if bm_rows:
            bm_df = pd.DataFrame(bm_rows).rename(columns={
                "roi_min_benchmark_pct": "ROI min (%)", "roi_max_benchmark_pct": "ROI max (%)", "foir_benchmark_pct": "FOIR (%)",
                "ltv_benchmark_pct": "LTV (%)", "max_tenure_benchmark_yrs": "Max tenure (yrs)"})
            st.dataframe(bm_df, hide_index=True, **stretch(st.dataframe))
        else:
            st.info("No benchmark data is available right now.")

elif active_tab == "banking_iq":
    MAX_STATEMENT_MB, MAX_STATEMENT_PAGES = 15, 80
    st.markdown(
        '<div class="lq-inapp-banner">📱 <strong>Opened from Instagram or Facebook?</strong> To upload a PDF bank statement smoothly on mobile, tap <strong>⋮ / •••</strong> (top-right) → <strong>Open in Chrome / Safari</strong>.</div>',
        unsafe_allow_html=True,
    )
    st.caption("Your PDF is read in this session to work out the figures below. The file itself is not saved to our database.")
    uploaded_file = st.file_uploader("Upload bank statement (PDF)", type=["pdf"], key="bq_pdf_uploader")
    if uploaded_file is not None:
        too_big = getattr(uploaded_file, "size", 0) and uploaded_file.size > MAX_STATEMENT_MB * 1024 * 1024
        if too_big:
            st.error(f"This file is larger than {MAX_STATEMENT_MB} MB. Please upload the statement PDF for the last 6 to 12 months only.")
        else:
            file_bytes = uploaded_file.getvalue()
            with st.form("bq_pdf_form"):
                pdf_pw = st.text_input("PDF Password (if protected)", type="password")
                go_btn = st.form_submit_button("Analyze Statement", type="primary")
            if go_btn and pymupdf is None:
                st.error("Statement reading is temporarily unavailable on this site. Everything else works. Please try again later.")
            elif go_btn:
                doc = None
                try:
                    doc = pymupdf.open(stream=file_bytes, filetype="pdf")
                    ok_auth = True if not doc.needs_pass else (bool(pdf_pw) and bool(doc.authenticate(pdf_pw)))
                    if not ok_auth:
                        st.error("Invalid or missing PDF password.")
                    elif doc.page_count > MAX_STATEMENT_PAGES:
                        st.error(f"This PDF has {doc.page_count} pages. Please upload at most {MAX_STATEMENT_PAGES} pages (a 6 to 12 month statement).")
                    else:
                        with st.spinner("Reading your statement..."):
                            full_txt = "\n\n".join(f"PAGE {i}\n\n{p.get_text('text')}" for i, p in enumerate(doc, start=1))
                            if len(full_txt.strip()) < 200:
                                bundle_out = {"error": "This PDF has almost no readable text. It looks like a scan or photo. Please download the original statement PDF from your bank's app or net banking."}
                            else:
                                bundle_out = run_unified_pipeline(full_txt)
                        s["bq_bundle"] = bundle_out
                        if bundle_out.get("error"):
                            st.warning(bundle_out["error"])
                        else:
                            mob_ok = len(_mobile_digits(s.get("s_mobile", ""))) == 10
                            if mob_ok:
                                _record_lead(stage_label="Banking IQ", s=s, status="Statement Analyzed")
                            st.success("Banking AI analysis complete.")
                except Exception:
                    log.exception("statement analysis failed")
                    st.error("We could not read this PDF. Please upload the original statement PDF from your bank (not a photo or scan) and check the password.")
                finally:
                    if doc is not None:
                        doc.close()

    bq = s.get("bq_bundle")
    if bq and bq.get("balance_metrics") and bq.get("abb_extras") and bq.get("tx_intelligence"):
        bm, ae, ti = bq["balance_metrics"], bq["abb_extras"], bq["tx_intelligence"]
        v_ok = _validation_passed(bq.get("validation"))
        if v_ok is True:
            st.success("Statement check passed: running balances reconcile with the transactions.")
        elif v_ok is False:
            st.error("Statement check FAILED: the balances do not reconcile with the transactions. The statement may be incomplete or edited. "
                     "Figures are shown for reference only and cannot be used for eligibility.")
        else:
            st.warning("We could not confirm the integrity of this statement automatically. Figures are indicative.")

        st.caption(f"Period: {bq.get('period_start', '-')} to {bq.get('period_end', '-')} ({bq.get('period_days', 0)} days, {bq.get('txn_count', 0)} transactions)")
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Total ABB", format_inr_int(bm.get("abb", 0)))
        k2.metric(f"First {ae['first_7_days_count']} Days ABB", format_inr_int(ae["first_7_days_abb"]))
        k3.metric("Total Credits", format_inr_int(ti.get("total_credit", 0)))
        k4.metric("Total Debits", format_inr_int(ti.get("total_debit", 0)))
        k5, k6, _k7, _k8 = st.columns(4)
        k5.metric("Days balance above ABB", _safe_int(ae.get("days_above_abb", 0)))
        k6.metric("Days balance below ABB", _safe_int(ae.get("days_below_abb", 0)))

        ann_credit, short_period = _annualised_credits(ti.get("total_credit", 0), bq.get("period_days", 1))
        cur_emp = str(s.get("s_emp_type", "")).strip()
        if v_ok is False:
            st.info("Credits cannot be copied to Soft Eligibility because the statement check failed.")
        elif cur_emp == "Salaried":
            st.info("Bank-credit income is used for business applicants. Your Finance IQ profile is Salaried, so it is left unchanged.")
        else:
            st.markdown(f"Annualised credits (statement credits scaled to 12 months): **{format_inr_int(ann_credit)}**"
                        + (" — the statement is shorter than 5 months, so this is a rough estimate." if short_period else ""))
            if st.button("Use these credits as my business income in Soft Eligibility →", type="primary"):
                s["s_emp_type"] = "Business"
                s["s_biz_inc_mode"] = "Bank income"
                s["s_bank_credits_annual"] = _digits_only(str(ann_credit), 9)
                for w_stale in ("in_s_emp_type", "in_s_biz_inc_mode", "in_bc"):
                    st.session_state.pop(w_stale, None)
                s["active_tab"] = "finance_iq"
                st.rerun()

        if bq.get("text_report"):
            st.download_button(
                "Download full analysis (TXT)",
                data=str(bq["text_report"]).encode("utf-8"),
                file_name="loaniq_statement_analysis.txt",
                mime="text/plain",
            )
            with st.expander("View detailed report"):
                st.code(bq["text_report"], language="text")
        if len(_mobile_digits(s.get("s_mobile", ""))) != 10:
            st.caption("Add your name and mobile in Finance IQ so an advisor can discuss this statement with you.")

elif active_tab == "credit_iq":
    st.caption("loaniq does not pull your credit report. Enter the score you know, or let loaniq estimate your band from a few facts.")

    ci_mode = st.radio(
        "How would you like to start?",
        ["I know my score", "I don't know my score"],
        index=0 if s.get("ci_mode", "known") == "known" else 1,
        horizontal=True,
        key="ci_mode_w",
    )
    s["ci_mode"] = "known" if ci_mode == "I know my score" else "estimate"
    est_mode = s["ci_mode"] == "estimate"

    _sec(1, "Your credit facts", "Use your latest statements or credit-card app. Rough answers are fine.", first=True)
    ci1, ci2, ci3 = st.columns(3)
    with ci1:
        if est_mode:
            s["ci_nohist"] = st.checkbox("I have never had a loan or credit card", value=bool(s.get("ci_nohist", False)), key="ci_nohist_w")
        else:
            s["ci_nohist"] = False
            score_in = st.number_input("Your credit score (300–900)", min_value=300, max_value=900,
                                       value=(_safe_int(s.get("ci_score_known"), 0, 300, 900) or None), step=1,
                                       placeholder="e.g. 742", key="ci_score_w")
            s["ci_score_known"] = int(score_in) if score_in else 0
        s["ci_missed"] = st.selectbox("Missed / late payments in last 12 months", [0, 1, 2, 3, 4],
                                      format_func=lambda x: "None" if x == 0 else (f"{x}" if x < 4 else "4 or more"),
                                      index=_safe_int(s.get("ci_missed"), 0, 0, 4), key="ci_missed_w")
    with ci2:
        s["ci_card_out"] = _amt_input("Credit card outstanding (₹)", s.get("ci_card_out", ""), "ci_card_out_w", 7, ci2)
        s["ci_card_lim"] = _amt_input("Total credit card limit (₹)", s.get("ci_card_lim", ""), "ci_card_lim_w", 8, ci2)
    with ci3:
        s["ci_enq"] = int(st.number_input("Loan / card applications in last 6 months", min_value=0, max_value=30,
                                          value=_safe_int(s.get("ci_enq"), 0, 0, 30), step=1, key="ci_enq_w"))
        s["ci_oldest"] = int(st.number_input("Oldest credit account (years)", min_value=0, max_value=50,
                                             value=_safe_int(s.get("ci_oldest"), 3, 0, 50), step=1, key="ci_oldest_w"))
    cj1, cj2, cj3, cj4 = st.columns(4)
    s["ci_overdue"] = cj1.checkbox("Any account overdue today", value=bool(s.get("ci_overdue", False)), key="ci_overdue_w")
    s["ci_settled"] = cj2.checkbox("Any settled / written-off account", value=bool(s.get("ci_settled", False)), key="ci_settled_w")
    s["ci_unsec"] = int(cj3.number_input("Active unsecured loans", min_value=0, max_value=20, value=_safe_int(s.get("ci_unsec"), 0, 0, 20), step=1, key="ci_unsec_w"))
    s["ci_secured"] = cj4.checkbox("I have a secured loan (home / vehicle)", value=bool(s.get("ci_secured", False)), key="ci_secured_w")

    s["ci_score"] = None
    ci_est = None
    if est_mode:
        if s["ci_nohist"]:
            ci_est = lt.estimate_cibil(has_any_credit=False)
        else:
            ci_est = lt.estimate_cibil(
                util_pct=lt.utilisation_pct(s["ci_card_out"], s["ci_card_lim"]), missed_12m=s["ci_missed"], overdue_now=s["ci_overdue"],
                enquiries_6m=s["ci_enq"], oldest_acct_years=s["ci_oldest"], written_off_or_settled=s["ci_settled"],
                unsecured_loans_active=s["ci_unsec"], has_secured_loan=s["ci_secured"])
            s["ci_score"] = ci_est["est_score"]
    elif s.get("ci_score_known"):
        s["ci_score"] = int(s["ci_score_known"])

    if s["ci_score"] is None:
        if est_mode and ci_est is not None and ci_est.get("note"):
            st.markdown(f'<div class="lq-note"><b>No credit history yet.</b> {_esc(ci_est["note"])}</div>', unsafe_allow_html=True)
        else:
            st.info("Enter your score above to see your band. If you do not know it, choose “I don't know my score”.")
        st.markdown(
            '<div class="lq-card"><h4>Get your real score — free</h4><ul>'
            '<li>CIBIL gives <b>one free score and report per calendar year</b> at '
            '<b>cibil.com/freecibilscore</b>.</li>'
            '<li>Checking your own score <b>does not lower it</b>.</li>'
            '<li>loaniq never asks for your PAN, OTP or password for this.</li></ul></div>',
            unsafe_allow_html=True,
        )
        st.link_button("Open the free CIBIL report page ↗", "https://www.cibil.com/freecibilscore", **stretch())
    else:
        s["ci_score"] = int(max(300, min(900, int(s["ci_score"]))))

    if s.get("ci_score") is not None:
        util = lt.utilisation_pct(s["ci_card_out"], s["ci_card_lim"])
        ch = lt.credit_health(
            s["ci_score"], util_pct=util, missed_12m=s["ci_missed"], overdue_now=s["ci_overdue"], enquiries_6m=s["ci_enq"],
            oldest_acct_years=s["ci_oldest"], written_off_or_settled=s["ci_settled"],
            unsecured_loans_active=s["ci_unsec"], has_secured_loan=s["ci_secured"],
        )
        cb = lt.cibil_band(ch["score"])
        tone = {"green": ("#047857", "#ECFDF5"), "amber": ("#92400E", "#FFFBEB"), "red": ("#B91C1C", "#FEF2F2")}[ch["colour"]]
        ready_tone = {"Ready to apply": "#047857", "Apply with care": "#92400E", "Fix first": "#B91C1C"}[ch["readiness"]]
        if est_mode and ci_est and ci_est.get("est_score"):
            band_kicker = "ESTIMATED BAND · NOT A BUREAU SCORE"
            band_line = f'{cb["name"]} · likely {ci_est["low"]}–{ci_est["high"]}'
        else:
            band_kicker = "YOUR BUREAU BAND"
            band_line = f'{ch["score"]} — {ch["band"]}'
        st.markdown(
            f'<div class="white-card" style="border-left:6px solid {tone[0]};background:{tone[1]} !important">'
            f'<div style="font-size:.8rem;font-weight:700;color:#475569 !important">{_esc(band_kicker)}</div>'
            f'<div style="font-size:1.6rem;font-weight:800;color:{tone[0]} !important">{_esc(band_line)}</div>'
            f'<div style="font-size:.95rem;color:#334155 !important;margin-top:.15rem">{_esc(cb["meaning"])}</div>'
            f'<div style="font-size:1.05rem;font-weight:700;color:{ready_tone} !important;margin-top:.35rem">Readiness: {_esc(ch["readiness"])}</div>'
            f'</div>',
            unsafe_allow_html=True,
        )
        st.markdown(brand.cibil_ladder(ch["score"]), unsafe_allow_html=True)
        if est_mode:
            st.markdown(
                '<div class="lq-note warn"><b>This is an estimate.</b> It comes from loaniq\'s own simple model and the facts you entered, '
                'not from the credit bureau. Your real score can differ by 50 points or more.</div>',
                unsafe_allow_html=True,
            )
        st.caption("Band names vary slightly between lenders. 750 and above is the level most lenders treat as strong.")
        bm_ci = _get_benchmark_row(mw_ctx, _normalize_product_key(s.get("s_product") or "Home Loan"))
        if bm_ci and bm_ci.get("roi_min_benchmark_pct") is not None:
            st.caption(
                f"Market Watch rate band for {_normalize_product_key(s.get('s_product') or 'Home Loan')}: "
                f"{_q2(_safe_decimal(bm_ci.get('roi_min_benchmark_pct')))}% to {_q2(_safe_decimal(bm_ci.get('roi_max_benchmark_pct', bm_ci.get('roi_min_benchmark_pct'))))}% p.a. "
                f"({'verified benchmark' if mw_ctx.get('benchmarks_verified') else 'indicative default'}). Higher scores are usually priced nearer the lower end."
            )
        _sec(2, "What is helping and what is hurting", "Each line shows the rule behind it.")
        icon = {"ok": "✅", "warn": "⚠️", "bad": "❌"}
        rows_html = "".join(
            f'<tr><td style="padding:6px 8px;color:#03274A !important">{icon[c["level"]]} <b>{_esc(c["name"])}</b></td>'
            f'<td style="padding:6px 8px;color:#334155 !important">{_esc(c["detail"])}</td></tr>'
            for c in ch["checks"]
        )
        st.markdown(f'<div class="white-card"><table style="width:100%;border-collapse:collapse">{rows_html}</table></div>', unsafe_allow_html=True)
        if ch["actions"]:
            _sec(3, "What to do first", "In order of impact.")
            for i_a, act in enumerate(ch["actions"][:5], start=1):
                st.markdown(f"{i_a}. {act}")
        else:
            st.success("Your bureau profile looks ready for a loan application.")
        st.markdown(
            '<div class="lq-card"><h4>Get your exact score — free</h4><ul>'
            '<li>CIBIL gives <b>one free score and report per calendar year</b> at '
            '<b>cibil.com/freecibilscore</b>. '
            'The RBI also lets you download one free full report a year from each credit bureau.</li>'
            '<li>Checking your own score <b>does not lower it</b>. Many lender applications in a short time can.</li>'
            '<li>Found a mistake in the report? Raise a dispute with the bureau; it is free.</li>'
            '<li>loaniq never asks for your PAN, OTP or password for this.</li></ul></div>',
            unsafe_allow_html=True,
        )
        st.link_button("Open the free CIBIL report page ↗", "https://www.cibil.com/freecibilscore", **stretch())
        nb1, nb2 = st.columns(2)
        if nb1.button("⚡ Check my loan eligibility", type="primary", key="ci_to_fin", **stretch()):
            s["active_tab"] = "finance_iq"
            st.rerun()
        if nb2.button("🧭 Open Loan Profiler", key="ci_to_lp", **stretch()):
            s["lp_credit_band"] = ("750+ (Prime)" if ch["score"] >= 750 else "700–749 (Standard)" if ch["score"] >= 700
                                   else "650–699 (Build-up)" if ch["score"] >= 650 else "<650 (Review)")
            s["active_tab"] = "loan_profiler"
            st.rerun()

elif active_tab == "doc_iq":
    st.caption("A typical list for your profile. Each lender may ask for more or fewer documents. Tick what you already have.")
    d1, d2, d3, d4 = st.columns(4)
    emp_opts = ["Salaried", "Business"]
    prod_opts = ["Home Loan", "LAP", "Personal Loan", "Business Loan"]
    doc_emp = d1.selectbox("Employment", emp_opts, index=emp_opts.index(s["s_emp_type"]) if s.get("s_emp_type") in emp_opts else 0, key="doc_emp_w")
    doc_prod = d2.selectbox("Product", prod_opts, index=prod_opts.index(s["s_product"]) if s.get("s_product") in prod_opts else 0, key="doc_prod_w")
    doc_basis = None
    if doc_emp == "Business":
        basis_opts = ["ITR", "GST", "Bank income", "Cash"]
        doc_basis = d3.selectbox("Income basis", basis_opts, index=basis_opts.index(s["s_biz_inc_mode"]) if s.get("s_biz_inc_mode") in basis_opts else 0, key="doc_basis_w")
    doc_emi = d4.checkbox("I have running EMIs", value=(s.get("s_has_emi") == "Yes"), key="doc_emi_w")
    d5, d6 = st.columns(2)
    doc_nri = d5.checkbox("NRI applicant", value=bool(s.get("s_nri")), key="doc_nri_w")
    doc_co = d6.checkbox("Applying with a co-applicant", value=False, key="doc_co_w")

    sections = lt.doc_checklist(doc_emp, doc_prod, income_basis=doc_basis, has_emi=doc_emi, nri=doc_nri, co_applicant=doc_co)
    sig = f"{doc_emp}|{doc_prod}|{doc_basis}|{int(doc_emi)}|{int(doc_nri)}|{int(doc_co)}"
    if s.get("doc_sig") != sig:
        s["doc_sig"], s["doc_ticked"] = sig, []
    ticked = set(s.get("doc_ticked") or [])
    new_ticked: set[str] = set()
    for sec_d in sections:
        st.markdown(f"**{_esc(sec_d['section'])}**")
        for it in sec_d["items"]:
            label = it["text"] + ("" if it["required"] else "  (if applicable)")
            if st.checkbox(label, value=(it["id"] in ticked), key=f"doc_{zlib.crc32(sig.encode()) % 10**8}_{it['id']}"):
                new_ticked.add(it["id"])
    s["doc_ticked"] = sorted(new_ticked)
    done_d, total_d, pct_d = lt.doc_progress(sections, new_ticked)
    st.progress(pct_d / 100 if total_d else 0.0, text=f"{done_d} of {total_d} required documents ready ({pct_d}%)")
    if total_d and done_d == total_d:
        st.success("You have every required document. You can now run Finance IQ and apply.")
    st.download_button("Download checklist (TXT)", data=lt.doc_text(sections, new_ticked).encode("utf-8"),
                       file_name="loaniq_document_checklist.txt", mime="text/plain")

elif active_tab == "loan_profiler":
    st.caption("Four quick signals lenders look at: collateral, savings buffer, bureau band and repayment room.")
    soft_res = s.get("soft_result") or s.get("soft_result_data")
    prod_opts_lp = ["Home Loan", "LAP", "Personal Loan", "Business Loan"]
    lp0, lp1, lp2, lp3 = st.columns(4)
    lp_prod = lp0.selectbox("Product", prod_opts_lp, index=prod_opts_lp.index(s["s_product"]) if s.get("s_product") in prod_opts_lp else 0, key="lp_prod_w")
    s["lp_collateral_val"] = str(_amt_input("Collateral / Property Value (₹)", s.get("lp_collateral_val", ""), "lp_col_w", 9, lp1) or "")
    s["lp_monthly_savings"] = str(_amt_input("Monthly Savings / SIP (₹)", s.get("lp_monthly_savings", ""), "lp_sav_w", 7, lp2) or "")
    band_idx = lt.BUREAU_BANDS.index(s["lp_credit_band"]) if s.get("lp_credit_band") in lt.BUREAU_BANDS else 0
    s["lp_credit_band"] = lp3.selectbox("Bureau Band", lt.BUREAU_BANDS, index=band_idx, key="lp_band_w")

    bm_lp = _get_benchmark_row(mw_ctx, _normalize_product_key(lp_prod))
    ltv_lp = _safe_int(bm_lp.get("ltv_benchmark_pct"), 0) if bm_lp and bm_lp.get("ltv_benchmark_pct") is not None else (80 if lp_prod == "Home Loan" else 65 if lp_prod == "LAP" else 0)
    prof = lt.loan_profile(
        lp_prod, _digits_to_int(s["lp_collateral_val"], 9), _digits_to_int(s["lp_monthly_savings"], 7), s["lp_credit_band"], ltv_lp,
        indicative_emi=(soft_res or {}).get("indicative_emi", 0), existing_emi=(soft_res or {}).get("existing_emi", 0),
        eligible_loan=(soft_res or {}).get("eligible_loan", 0), monthly_income=(soft_res or {}).get("monthly_income", 0),
    )
    lvl_col = {"ok": ("#047857", "#ECFDF5", "Good"), "warn": ("#92400E", "#FFFBEB", "Watch"), "bad": ("#B91C1C", "#FEF2F2", "Fix")}
    st.markdown(f"#### {_esc(prof['overall'])}")
    chip_cols = st.columns(len(prof["chips"]))
    for col_c, chip in zip(chip_cols, prof["chips"]):
        fg, bg, tag = lvl_col[chip["level"]]
        col_c.markdown(
            f'<div class="white-card" style="background:{bg} !important;border-left:5px solid {fg};padding:.8rem .9rem">'
            f'<div style="font-size:.78rem;font-weight:800;color:{fg} !important">{_esc(chip["name"]).upper()} · {tag}</div>'
            f'<div style="font-size:.9rem;color:#03274A !important;margin-top:.2rem">{_esc(chip["text"])}</div></div>',
            unsafe_allow_html=True,
        )
    if prof["max_funding"] is not None:
        st.metric("Most a lender would fund on this property", lt.inr(prof["max_funding"]))
    if prof["emergency_fund"]:
        st.metric("Suggested emergency fund (6 months of EMIs)", lt.inr(prof["emergency_fund"]))
    if prof["steps"]:
        st.markdown("#### Next steps")
        for i_s, step in enumerate(prof["steps"], start=1):
            st.markdown(f"{i_s}. {step}")
    if not soft_res:
        st.info("Complete Soft Eligibility to bring your income and EMIs into this profile.")
    pb1, pb2 = st.columns(2)
    if pb1.button("⚡ Go to Finance IQ", type="primary", key="lp_to_fin", **stretch()):
        s["active_tab"] = "finance_iq"
        st.rerun()
    if pb2.button("📊 Open Credit IQ", key="lp_to_ci", **stretch()):
        s["active_tab"] = "credit_iq"
        st.rerun()

elif active_tab == "loan_calculators":
    st.caption("Illustrative calculators. They do not check your eligibility; use Finance IQ for that.")
    base_roi_calc = float(_market_benchmark_rate(s.get("s_product") or "Home Loan", s.get("s_emp_type") or "Salaried", mw_bundle=mw_ctx))
    tab_emi, tab_ltv, tab_am, tab_aff, tab_pre, tab_bt, tab_ten = st.tabs(
        ["EMI", "LTV", "Amortisation", "Affordability", "Part-payment", "Balance transfer", "Compare tenures"])

    with tab_emi:
        c1, c2, c3 = st.columns(3)
        p_in = _amt_input("Loan Principal (₹)", 2500000, "calc_p", 9, c1)
        r_in = c2.number_input("Annual Interest Rate (%)", min_value=1.0, max_value=36.0, value=min(36.0, max(1.0, base_roi_calc)), step=0.05, format="%.2f", key="calc_r")
        y_in = int(c3.number_input("Tenure (Years)", min_value=1, max_value=30, value=15, step=1, key="calc_y"))
        if p_in < 10000:
            st.warning("Enter a loan amount of at least ₹10,000.")
        else:
            sc = lt.schedule(p_in, r_in, y_in * 12)
            m1, m2, m3 = st.columns(3)
            m1.metric("Monthly EMI", lt.inr(sc["emi"]))
            m2.metric("Total Interest", lt.inr(sc["total_interest"]))
            m3.metric("Total Payable", lt.inr(sc["total_paid"]))
            _int_share = float(sc["total_interest"] / sc["total_paid"] * 100) if sc["total_paid"] > 0 else 0.0
            st.markdown(brand.stack_bar(100 - _int_share, f"Loan {100 - _int_share:.0f}%", f"Interest {_int_share:.0f}%"), unsafe_allow_html=True)
            st.caption("Share of what you pay back that is the loan itself and the share that is interest.")
            yearly: dict[int, dict] = {}
            for row_m in sc["rows"]:
                yr = (row_m["month"] - 1) // 12 + 1
                yv = yearly.setdefault(yr, {"Year": yr, "Principal paid": Decimal("0"), "Interest paid": Decimal("0"), "Closing balance": Decimal("0")})
                yv["Principal paid"] += row_m["principal"]
                yv["Interest paid"] += row_m["interest"]
                yv["Closing balance"] = row_m["balance"]
            y_df = pd.DataFrame([{k: (float(v) if isinstance(v, Decimal) else v) for k, v in r.items()} for r in yearly.values()])
            st.bar_chart(y_df.set_index("Year")[["Principal paid", "Interest paid"]])
            with st.expander("Year-wise repayment table"):
                st.dataframe(y_df.round(0).astype({"Year": int}), hide_index=True, **stretch(st.dataframe))

    with tab_ltv:
        st.caption("How much a lender can finance against a property. Home-loan limits are set by the RBI; for a loan against property each lender decides.")
        ltv_purpose = st.radio("What is the loan for?", ["Buy a home", "Loan against my property (LAP)"], horizontal=True, key="ltv_purpose_w")
        is_home = ltv_purpose == "Buy a home"
        lv1, lv2 = st.columns(2)
        ltv_value = _amt_input("Property value (₹)", 5000000, "ltv_val_w", 10, lv1)
        if is_home:
            ltv_type = "Residential flat / house"
            lv2.markdown('<span class="lq-lab">Property type</span>', unsafe_allow_html=True)
            lv2.caption("Residential flat / house (home-loan limits apply to homes only)")
        else:
            lap_types = lt.lap_property_types()
            ltv_type = lv2.selectbox("Property type", lap_types, key="ltv_type_w")
        lv3, lv4 = st.columns(2)
        ltv_exist = 0 if is_home else _amt_input("Existing loan on this property (₹)", 0, "ltv_ex_w", 9, lv3)
        ltv_req = _amt_input("Loan you want (₹) — optional", 0, "ltv_req_w", 9, lv4)
        ltv_res = lt.ltv_check("home" if is_home else "lap", ltv_value, ltv_type, ltv_exist, ltv_req)
        if not ltv_res["ok"]:
            st.warning(ltv_res["message"])
        else:
            rng = "" if is_home else f"{int(ltv_res['low_pct'])}–{int(ltv_res['high_pct'])}%"
            kp = [("Most you can borrow", lt.inr(ltv_res["net_plan"] if ltv_res["existing"] > 0 else ltv_res["plan"]), True),
                  ("Loan-to-value used", f"{ltv_res['plan_pct']:.0f}%" if not is_home else f"{ltv_res['plan_pct']:.1f}%", False),
                  ("Your own money needed", lt.inr(ltv_res["own_contribution"]), False)]
            if not is_home:
                kp.insert(1, ("Typical range", f"{lt.inr(ltv_res['low'])} – {lt.inr(ltv_res['high'])}", False))
            st.markdown(brand.kpi_grid(kp), unsafe_allow_html=True)
            share = float(ltv_res["plan_pct"])
            st.markdown(brand.stack_bar(share, f"Lender {share:.0f}%", f"You {100 - share:.0f}%"), unsafe_allow_html=True)
            st.markdown(f'<div class="lq-note"><b>{_esc(ltv_res["basis"])}</b><br>{_esc(ltv_res["note"])}</div>', unsafe_allow_html=True)
            if ltv_res["existing"] > 0:
                if ltv_res["existing_blocks"]:
                    st.warning("Your existing loan already uses up the usual limit for this property, so little or no extra loan is likely.")
                else:
                    st.caption(f"Planning figure {lt.inr(ltv_res['plan'])} minus existing loan {lt.inr(ltv_res['existing'])} = {lt.inr(ltv_res['net_plan'])}.")
            if "requested" in ltv_res:
                tail = f"{lt.inr(ltv_res['requested'])} is {ltv_res['requested_pct']}% of the property value"
                if ltv_res["requested_status"] == "within":
                    st.success(f"{tail}: within the usual limit.")
                elif ltv_res["requested_status"] == "stretch":
                    st.warning(f"{tail}: above the usual planning level but inside the top of the range. Some lenders may agree, others will not.")
                else:
                    st.error(f"{tail}: above what lenders usually allow for this property. Lower the loan or add your own money.")
            ltv_tenure = int(st.slider("Check the EMI for this tenure (years)", 5, 30, 20, 1, key="ltv_ten_w"))
            ltv_basis_loan = ltv_res["net_plan"] if ltv_res["existing"] > 0 else ltv_res["plan"]
            if ltv_basis_loan >= 10000:
                st.caption(f"At {base_roi_calc:.2f}% for {ltv_tenure} years, a loan of {lt.inr(ltv_basis_loan)} has an EMI of about {lt.inr(lt.emi(ltv_basis_loan, base_roi_calc, ltv_tenure * 12))}.")
        with st.expander("How these limits work"):
            st.markdown(
                "- **Home loans (RBI):** up to ₹30 lakh, the lender can finance up to 90% of the property value; ₹30–75 lakh, up to 80%; above ₹75 lakh, up to 75%. "
                "Stamp duty and registration charges are not part of the property value.\n"
                "- **Loan against property:** there is no RBI ceiling. Lenders commonly finance about 60–70% of a residential property, about 50–60% of a commercial one and about 40–55% of an industrial one. "
                "Residential plots vary a lot, and agricultural land is usually not accepted.\n"
                "- The \"planning\" figure is a cautious point inside those ranges. Your lender's own valuation and policy decide the real number."
            )

    with tab_am:
        st.caption("A month-by-month repayment schedule with dates. Download it as Excel or CSV.")
        am1, am2, am3 = st.columns(3)
        am_p = _amt_input("Loan amount (₹)", 2500000, "am_p_w", 9, am1)
        am_r = am2.number_input("Annual interest rate (%)", min_value=1.0, max_value=36.0, value=min(36.0, max(1.0, base_roi_calc)), step=0.05, format="%.2f", key="am_r_w")
        am_y = int(am3.number_input("Tenure (years)", min_value=1, max_value=40, value=15, step=1, key="am_y_w"))
        _now = datetime.now()
        _nm = _now.month % 12 + 1
        _ny = _now.year + (1 if _now.month == 12 else 0)
        am4, am5, am6 = st.columns(3)
        _mon_names = list(lt._MONTHS)
        am_mon = am4.selectbox("First EMI month", _mon_names, index=_nm - 1, key="am_mon_w")
        _years = list(range(_now.year, _now.year + 4))
        am_yr = am5.selectbox("First EMI year", _years, index=_years.index(_ny) if _ny in _years else 0, key="am_yr_w")
        am_x = _amt_input("Extra payment every month (₹) — optional", 0, "am_x_w", 7, am6)
        if am_p < 10000:
            st.warning("Enter a loan amount of at least ₹10,000.")
        else:
            am_tab = lt.amortisation_table(am_p, am_r, am_y * 12, int(am_yr), _mon_names.index(am_mon) + 1, extra_monthly=am_x)
            n_m = am_tab["months_taken"]
            st.markdown(brand.kpi_grid([
                ("Monthly EMI", lt.inr(am_tab["emi"]), True), ("Total interest", lt.inr(am_tab["total_interest"]), False),
                ("Total payable", lt.inr(am_tab["total_paid"]), False), ("Loan ends", am_tab["rows"][-1]["Date"], False)]), unsafe_allow_html=True)
            if am_x > 0:
                st.caption(f"With the extra payment the loan closes in {n_m // 12} years {n_m % 12} months instead of {am_y} years.")
            df_am = pd.DataFrame([{k: (float(v) if isinstance(v, Decimal) else v) for k, v in r.items() if k not in ("Loan year", "Interest so far")} for r in am_tab["rows"]])
            st.line_chart(df_am.set_index("No")[["Closing balance"]])
            st.dataframe(df_am.set_index("No"), height=380, **stretch(st.dataframe))
            with st.expander("Year-wise summary"):
                df_y = pd.DataFrame([{k: (float(v) if isinstance(v, Decimal) else v) for k, v in y.items()} for y in am_tab["yearly"]])
                st.dataframe(df_y.set_index("Loan year"), **stretch(st.dataframe))
            dl1, dl2 = st.columns(2)
            dl1.download_button("⬇ Download Excel", data=lt.amortisation_xlsx(am_tab), file_name="loaniq_amortisation_schedule.xlsx",
                                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="am_dl_xlsx", **stretch())
            dl2.download_button("⬇ Download CSV", data=lt.amortisation_csv(am_tab["rows"]), file_name="loaniq_amortisation_schedule.csv",
                                mime="text/csv", key="am_dl_csv", **stretch())
            st.caption("Indicative schedule on a reducing balance. Your lender's own schedule governs.")

    with tab_aff:
        a1, a2, a3 = st.columns(3)
        inc_a = _amt_input("Net monthly income (₹)", s.get("s_sal_net", "") or 80000, "aff_inc", 7, a1)
        emi_a = _amt_input("Existing EMIs per month (₹)", _get_total_emi_amount(s) or 0, "aff_emi", 7, a2)
        foir_a = a3.slider("Share of income for EMIs (FOIR %)", 30, 70, 50, 1, key="aff_foir")
        a4, a5 = st.columns(2)
        r_a = a4.number_input("Interest rate (%)", min_value=1.0, max_value=36.0, value=min(36.0, max(1.0, base_roi_calc)), step=0.05, format="%.2f", key="aff_r")
        y_a = int(a5.number_input("Tenure (years)", min_value=1, max_value=30, value=20, step=1, key="aff_y"))
        af = lt.affordable_loan(inc_a, emi_a, foir_a, r_a, y_a)
        m1, m2, m3 = st.columns(3)
        m1.metric("EMI room per month", lt.inr(af["emi_room"]))
        m2.metric("Loan this EMI can support", lt.inr(af["max_loan"]))
        m3.metric("Income left after EMIs", lt.inr(af["income_left"]))
        if inc_a > 0 and af["emi_room"] <= 0:
            st.warning("Your existing EMIs already use the whole EMI share. Close a loan or lower other EMIs first.")

    with tab_pre:
        q1, q2, q3 = st.columns(3)
        p_p = _amt_input("Loan amount (₹)", 2500000, "pre_p", 9, q1)
        r_p = q2.number_input("Interest rate (%)", min_value=1.0, max_value=36.0, value=min(36.0, max(1.0, base_roi_calc)), step=0.05, format="%.2f", key="pre_r")
        y_p = int(q3.number_input("Tenure (years)", min_value=1, max_value=30, value=20, step=1, key="pre_y"))
        q4, q5, q6 = st.columns(3)
        ex_p = _amt_input("Extra payment every month (₹)", 0, "pre_x", 7, q4)
        ls_p = _amt_input("One-time part-payment (₹)", 0, "pre_l", 9, q5)
        lm_p = int(q6.number_input("...paid in month no.", min_value=1, max_value=max(1, y_p * 12), value=12, step=1, key="pre_lm"))
        if p_p >= 10000:
            pe = lt.prepayment_effect(p_p, r_p, y_p * 12, ex_p, ls_p, lm_p)
            m1, m2, m3 = st.columns(3)
            m1.metric("Interest saved", lt.inr(pe["interest_saved"]))
            m2.metric("Time saved", f"{pe['months_saved'] // 12} yr {pe['months_saved'] % 12} mo")
            m3.metric("New tenure", f"{pe['with_prepay']['months_taken'] // 12} yr {pe['with_prepay']['months_taken'] % 12} mo")
            st.caption("Check your lender's part-payment rules and charges. Floating-rate home loans usually have none for individuals.")
        else:
            st.warning("Enter a loan amount of at least ₹10,000.")

    with tab_bt:
        b1, b2, b3 = st.columns(3)
        out_b = _amt_input("Outstanding loan (₹)", 2000000, "bt_o", 9, b1)
        r_now = b2.number_input("Current rate (%)", min_value=1.0, max_value=36.0, value=10.5, step=0.05, format="%.2f", key="bt_r1")
        y_rem = int(b3.number_input("Years remaining", min_value=1, max_value=30, value=15, step=1, key="bt_y"))
        b4, b5, b6 = st.columns(3)
        r_new = b4.number_input("New lender's rate (%)", min_value=1.0, max_value=36.0, value=max(1.0, min(36.0, base_roi_calc)), step=0.05, format="%.2f", key="bt_r2")
        fee_b = b5.number_input("Processing fee (% of loan)", min_value=0.0, max_value=5.0, value=0.5, step=0.05, format="%.2f", key="bt_fee")
        oth_b = _amt_input("Other costs: legal, stamp, etc. (₹)", 5000, "bt_c", 6, b6)
        if out_b >= 10000:
            rf = lt.refinance_compare(out_b, r_now, y_rem * 12, r_new, y_rem * 12, fee_b, oth_b)
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("EMI now", lt.inr(rf["emi_now"]))
            m2.metric("EMI after transfer", lt.inr(rf["emi_new"]))
            m3.metric("Switching cost", lt.inr(rf["switch_cost"]))
            m4.metric("Net saving", lt.inr(rf["net_saving"]))
            if rf["worth_it"]:
                st.success(f"Switching looks worthwhile on these numbers" + (f": the cost is recovered in about {rf['breakeven_months']} months." if rf["breakeven_months"] else "."))
            else:
                st.warning("On these numbers the switch does not pay off. A bigger rate gap or a lower fee is needed.")
        else:
            st.warning("Enter an outstanding amount of at least ₹10,000.")

    with tab_ten:
        t1, t2 = st.columns(2)
        p_t = _amt_input("Loan amount (₹)", 2500000, "ten_p", 9, t1)
        r_t = t2.number_input("Interest rate (%)", min_value=1.0, max_value=36.0, value=min(36.0, max(1.0, base_roi_calc)), step=0.05, format="%.2f", key="ten_r")
        if p_t >= 10000:
            cmp_rows = lt.compare_tenures(p_t, r_t, [5, 10, 15, 20, 25, 30])
            cmp_df = pd.DataFrame([{"Tenure (years)": r["years"], "EMI": lt.inr(r["emi"]), "Total interest": lt.inr(r["total_interest"]), "Total paid": lt.inr(r["total_paid"])} for r in cmp_rows])
            st.dataframe(cmp_df, hide_index=True, **stretch(st.dataframe))
            st.caption("A longer tenure lowers the EMI but raises the total interest you pay.")
        else:
            st.warning("Enter a loan amount of at least ₹10,000.")

elif active_tab == "help_support":
    st.markdown(f'<div class="lq-note warn"><b>Demo page.</b> {_esc(support.DEMO_NOTICE)}</div>', unsafe_allow_html=True)

    _sec(1, "Talk to us", "Contact details appear here once they are added.", first=True)
    _contacts = support.contact_details(_get_secret)
    _cards = []
    for _c in _contacts:
        _label = _esc(_c["label"])
        if _c["value"]:
            _val = _esc(_c["value"])
            _body = f'<a href="{_esc(_c["href"])}" target="_blank" rel="noopener noreferrer">{_val}</a>' if _c["href"] else _val
        else:
            _body = '<span class="lq-soon">Coming soon</span>'
        _cards.append(f'<div class="lq-card"><h4>{_label}</h4><p>{_body}</p></div>')
    _cc1, _cc2 = st.columns(2)
    with _cc1:
        st.markdown("".join(_cards[0::2]), unsafe_allow_html=True)
    with _cc2:
        st.markdown("".join(_cards[1::2]), unsafe_allow_html=True)

    _sec(2, "Common questions", "Short answers. Tap a question to open it.")
    for _q, _a in support.FAQS:
        with st.expander(_q):
            st.write(_a)

    _sec(3, "Ask for a call-back", "Leave your number and an adviser can contact you. Optional.")
    if s.get("support_cb_done"):
        st.success("Thank you. Your request is saved and someone will contact you. You can send another request below if you need to.")
    with st.form("support_cb_form", clear_on_submit=False):
        _fn, _fm = st.columns(2)
        _cb_name = _fn.text_input("Your name *", max_chars=40, key="sup_name", placeholder="As on your ID")
        _cb_mobile = _fm.text_input("Mobile number *", max_chars=18, key="sup_mobile", placeholder="10-digit mobile (6-9); +91 is fine")
        _cb_topic = st.selectbox("What is it about?", list(support.CALLBACK_TOPICS), key="sup_topic")
        _cb_consent = st.checkbox("I agree that loaniq may contact me about this request, as described under India's DPDP Act. *", key="sup_consent")
        _cb_go = st.form_submit_button("Request a call-back", type="primary")
    if _cb_go:
        _cb_errors = []
        _cb_name_clean = _letters_only_text(_cb_name, 25).strip()
        _cb_mob = _mobile_digits(_cb_mobile)[:10]
        if not (str(_cb_name or "").strip() == _cb_name_clean and _is_valid_applicant_name(_cb_name_clean)):
            _cb_errors.append("Name: use English letters and spaces only (no numbers or symbols; at least 2 letters).")
        if not (len(_cb_mob) == 10 and not _is_unnatural_mobile(_cb_mob) and is_valid_mobile(_cb_mob)):
            _cb_errors.append("Mobile: enter a valid 10-digit Indian mobile starting with 6-9.")
        if not _cb_consent:
            _cb_errors.append("Please tick the consent box so we are allowed to contact you.")
        if _cb_topic not in support.CALLBACK_TOPICS:
            _cb_errors.append("Please choose a topic from the list.")
        if _cb_errors:
            s["support_cb_done"] = False
            for _e in _cb_errors:
                st.error(_e)
        else:
            _record_lead(
                "Help & Support",
                {"s_name": _cb_name_clean, "s_mobile": _cb_mob, "dpdp_consent": True,
                 "utm_source": s.get("utm_source", ""), "utm_medium": s.get("utm_medium", ""), "utm_campaign": s.get("utm_campaign", "")},
                status=f"Call-back: {_cb_topic}",
            )
            s["support_cb_done"] = True
            st.success("Thank you. Your request is saved and someone will contact you.")

    _sec(4, "Your privacy", "What loaniq does and does not do with your data.")
    st.markdown('<div class="lq-card"><ul>' + "".join(f"<li>{_esc(_p)}</li>" for _p in support.PRIVACY_POINTS) + "</ul></div>", unsafe_allow_html=True)

    _hb1, _hb2 = st.columns(2)
    if _hb1.button("Check my loan eligibility →", key="help_to_soft", type="primary", **stretch()):
        _activate_welcome_module("finance_iq")
        st.rerun()
    if _hb2.button("⌂ Back to Welcome", key="help_to_welcome", **stretch()):
        s["active_tab"] = "welcome"
        st.rerun()

# Owner-only lead export & diagnostics
OWNER_PIN_MIN_LEN = 8
OWNER_PIN_OK = len(OWNER_PIN) >= OWNER_PIN_MIN_LEN          # a shorter PIN never opens the vault (it can be guessed too quickly)
_PIN_SESSION_TRIES, _PIN_SESSION_WINDOW = 5, 15 * 60


@st.cache_resource(show_spinner=False)
def _owner_gate() -> OwnerGate:
    # Whole-site brake only: generous enough that a stranger's guesses cannot lock the real owner out for long,
    # tight enough that guessing an 8+ character PIN is hopeless. The strict per-visitor limit is in _owner_pin_attempt.
    return OwnerGate(OWNER_PIN, max_tries=30, lock_minutes=15)


def _owner_pin_attempt(pin_input, sess) -> tuple[bool, str]:
    """One PIN try. Each browser session gets 5 wrong tries per 15 minutes; the whole site gets 30 (see _owner_gate)."""
    now = time.time()
    fails = [t for t in (sess.get("_owner_pin_fails") or []) if now - t < _PIN_SESSION_WINDOW]
    if len(fails) >= _PIN_SESSION_TRIES:
        sess["_owner_pin_fails"] = fails
        return False, "Too many wrong attempts in this session. Try again in a few minutes."
    ok_pin, why = _owner_gate().check(pin_input)
    if ok_pin:
        sess["_owner_pin_fails"] = []
        return True, ""
    if not why.startswith("Too many"):
        fails.append(now)
    sess["_owner_pin_fails"] = fails
    return False, why


# The vault is only drawn when an owner PIN is configured. Visitors never see a "set your PIN" hint or a PIN box on a
# site that has no PIN, and wrong tries are rate-limited (constant-time compare, lock-out after 6 misses for 15 minutes).
if OWNER_PIN and (s.get("owner_authenticated") or _owner_link_present()):
    st.markdown("<br/><hr/>", unsafe_allow_html=True)
    with st.expander("Owner Lead Vault & System Diagnostics", expanded=bool(s.get("owner_authenticated"))):
        if not OWNER_PIN_OK:
            st.error(f"The owner vault is switched off: LOANIQ_OWNER_PIN in the app secrets must be at least {OWNER_PIN_MIN_LEN} characters. "
                     "Set a longer PIN there, save, and reload.")
        elif not s.get("owner_authenticated"):
            pin_input = st.text_input("Owner Access PIN", type="password", key="owner_pin_box")
            if st.button("Unlock Lead Database", key="owner_unlock_btn"):
                ok_pin, why = _owner_pin_attempt(pin_input, st.session_state)
                if ok_pin:
                    s["owner_authenticated"] = True
                    st.rerun()
                else:
                    st.error(why)
        else:
            st.info(f"Storage Mode: **{_cloud_storage_status()}**")
            _bw = list(mw_ctx.get("benchmark_warnings") or [])
            if _bw:
                st.warning(f"The benchmark workbook has {len(_bw)} problem(s). Lenders and rates use the built-in defaults where a cell is ignored:\n\n"
                           + "\n".join(f"- {_md_plain(w, 200)}" for w in _bw[:15]))
            _chk = _gsheet_setup_check()
            if _chk["sheet_url"]:
                st.markdown(f"[Open the Google Sheet]({_chk['sheet_url']}) (opens only for the Google account that owns it)")
            # NOT an expander: Streamlit forbids an expander inside another expander (the vault itself is one).
            st.markdown("**Google Sheet connection check**")
            st.write(f"- gspread library installed: **{'yes' if _chk['gspread'] else 'no'}**")
            st.write(f"- LOANIQ_GSHEET_ID: **{'looks valid' if _chk['id_valid'] else ('set but malformed' if _chk['id_set'] else 'missing')}**")
            st.write(f"- GOOGLE_SERVICE_ACCOUNT_JSON: **{'valid' if _chk['json_valid'] else ('set but unreadable' if _chk['json_set'] else 'missing')}**")
            st.write(f"- Connected to the sheet: **{'yes' if _chk['connected'] else 'no'}**")
            if _chk["client_email"]:
                st.caption("Share the Google Sheet with this address as Editor, and with nobody else:")
                st.code(_chk["client_email"], language="text")
            if _STORE_HEALTH:
                st.warning("Storage problems seen since the app started: " + ", ".join(f"{k} ({v})" for k, v in _STORE_HEALTH.items())
                           + ". Leads are still saved in the local database.")
            if st.button("Refresh Leads", key="refresh_cloud_leads_btn"):
                st.session_state["leads_df"] = _load_leads_df()
                st.rerun()
            if "leads_df" not in st.session_state:
                st.session_state["leads_df"] = _load_leads_df()
            leads_df = st.session_state.get("leads_df", pd.DataFrame())
            _sm = _leads_summary(leads_df)
            _k1, _k2, _k3, _k4 = st.columns(4)
            _k1.metric("Lead rows", _sm["total"])
            _k2.metric("Unique mobiles", _sm["unique_mobiles"])
            _k3.metric("Last 7 days", _sm["last7"])
            _k4.metric("Consent recorded", f"{_sm['consent_pct']:.0f}%")
            st.caption(f"Today: {_sm['today']} | Last 30 days: {_sm['last30']} | Average eligible loan: Rs {_sm['avg_eligible']:,}")
            for _label, _counts in _sm["breakdowns"].items():
                if _counts:
                    st.caption(f"Leads by {_label.lower()}")
                    try:
                        st.bar_chart(pd.Series(_counts))
                    except Exception:
                        st.dataframe(pd.DataFrame({"Rows": pd.Series(_counts)}))
            if isinstance(leads_df, pd.DataFrame) and not leads_df.empty:
                safe_leads_df = leads_df.copy()
                for col in safe_leads_df.columns:
                    safe_leads_df[col] = safe_leads_df[col].fillna("").map(lambda v: xl_safe(v) if isinstance(v, str) else v)
                try:
                    st.dataframe(safe_leads_df, hide_index=True, **stretch(st.dataframe))
                except Exception:
                    st.dataframe(safe_leads_df.astype(str), hide_index=True)
                buf = BytesIO()
                with pd.ExcelWriter(buf, engine="openpyxl") as writer:
                    safe_leads_df.to_excel(writer, sheet_name="Leads", index=False)
                st.download_button(
                    label="Export Lead Database (.xlsx)",
                    data=buf.getvalue(),
                    file_name=LEADS_XLSX_NAME,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    type="primary",
                    **stretch(st.download_button),
                )
            if st.button("Lock vault", key="owner_lock_btn"):
                s["owner_authenticated"] = False
                st.rerun()
            if st.button("Run Built-In Self-Test Suite", key="run_diag_tests_btn"):
                t_ok, t_logs = run_self_tests()
                if t_ok:
                    st.success("All automated checks passed!")
                else:
                    st.error("One or more checks failed.")
                st.code("\n".join(t_logs), language="text")
