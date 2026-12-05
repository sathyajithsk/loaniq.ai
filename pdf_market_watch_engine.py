from pathlib import Path
from typing import Dict, Any, Optional
import os
import re
import pandas as pd
from pypdf import PdfReader

try:                                            # the editable benchmark workbook (loaniq_benchmarks.xlsx); optional
    import loaniq_benchmark_store as _bstore
except Exception:                               # pragma: no cover - app keeps working on the built-in baseline
    _bstore = None

DEFAULT_PDF_CANDIDATES = [
    "LoanIQ_Market_Watch_Quarterly.pdf",
    "Retail Lending Benchmark Top 10 Banks vs Top 10 NBFCs HFCs.pdf",
    # names the app itself looks for (app.py BENCHMARK_PDF_CANDIDATES), so both agree
    "loaniq_quarterly_bank_nbfc_benchmarks.pdf",
    "market_watch_benchmarks.pdf",
]


def get_pdf_path(custom_path: str | Path | None = None) -> Path:
    """Resolve the active quarterly benchmark PDF."""
    if custom_path:
        p = Path(custom_path)
        if p.exists():
            return p
        raise FileNotFoundError(f"Market Watch PDF not found: {p}")

    search_dirs = [
        Path.cwd(),
        Path(__file__).resolve().parent,
        Path(__file__).resolve().parent.parent,
    ]
    for folder in search_dirs:
        for name in DEFAULT_PDF_CANDIDATES:
            candidate = folder / name
            if candidate.exists():
                return candidate
        # Fallback: pick any PDF matching 'benchmark' or 'market_watch'
        for pdf_file in folder.glob("*.pdf"):
            low = pdf_file.name.lower()
            if "benchmark" in low or "market" in low or "loaniq" in low:
                return pdf_file

    raise FileNotFoundError(
        f"No Market Watch PDF found in {', '.join(str(d) for d in search_dirs)}."
    )


def get_pdf_version_token(custom_path: str | Path | None = None) -> tuple[str, float]:
    """Return (path_str, mtime) so Streamlit cache refreshes when a new PDF is saved."""
    path = get_pdf_path(custom_path)
    return str(path), os.path.getmtime(path)


def extract_pdf_pages(pdf_path: Path) -> list[dict[str, Any]]:
    """Extract text page by page from the quarterly benchmark PDF."""
    reader = PdfReader(str(pdf_path))
    pages = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = page.extract_text() or ""
        pages.append({"page": idx, "text": txt})
    return pages


def _baseline_lenders_2026_q3() -> list[dict[str, Any]]:
    """Structured rows aligned to the 28 Nov 2026 Retail Lending Benchmark PDF."""
    return [
        # --- HL Banks ---
        {"product": "HL", "lender_type": "Bank", "lender_name": "SBI", "roi_start_pct": 7.50, "max_tenure_yrs": 30, "pf_notes": "0.35%, min 3,000, max 12,000 + GST", "charges_notes": "Nil floating individual (RBI); +10 bps LTV>80-90% <=30L or non-sal CIBIL<825"},
        {"product": "HL", "lender_type": "Bank", "lender_name": "HDFC Bank", "roi_start_pct": 7.45, "max_tenure_yrs": 30, "pf_notes": "Up to 0.50%, min 4,000", "charges_notes": "Nil floating individual (RBI); up to 13.45% by profile"},
        {"product": "HL", "lender_type": "Bank", "lender_name": "ICICI Bank", "roi_start_pct": 7.70, "max_tenure_yrs": 30, "pf_notes": "n/v", "charges_notes": "Nil floating individual (RBI); fixed 8.90-11.20%"},
        {"product": "HL", "lender_type": "Bank", "lender_name": "Axis Bank", "roi_start_pct": 7.55, "max_tenure_yrs": 30, "pf_notes": "Up to 1%, min 10,000", "charges_notes": "Nil floating individual (RBI); 8.00-9.10% floating, up to 11.90%"},
        {"product": "HL", "lender_type": "Bank", "lender_name": "Kotak Mahindra Bank", "roi_start_pct": 7.60, "max_tenure_yrs": 30, "pf_notes": "Up to 2% + GST (zero online)", "charges_notes": "Nil floating individual (RBI); fixed 12.00%"},
        {"product": "HL", "lender_type": "Bank", "lender_name": "Bank of Baroda", "roi_start_pct": 7.20, "max_tenure_yrs": 30, "pf_notes": "8,500 to 25,000", "charges_notes": "Nil floating individual (RBI); 7.20-8.95% floating (predates 8 Oct hike)"},
        {"product": "HL", "lender_type": "Bank", "lender_name": "PNB", "roi_start_pct": 7.45, "max_tenure_yrs": 30, "pf_notes": "0.35%, min 2,500, max 15,000", "charges_notes": "Nil floating individual (RBI); 7.50-9.35% floating"},
        {"product": "HL", "lender_type": "Bank", "lender_name": "Canara Bank", "roi_start_pct": 7.40, "max_tenure_yrs": 30, "pf_notes": "n/v", "charges_notes": "Nil floating individual (RBI); BankBazaar lists 8.50-10.75%"},
        {"product": "HL", "lender_type": "Bank", "lender_name": "Union Bank of India", "roi_start_pct": 7.15, "max_tenure_yrs": 30, "pf_notes": "0.50%, max 15,000 + GST", "charges_notes": "Nil floating individual (RBI); 7.15-9.35% (predates Oct hikes)"},
        {"product": "HL", "lender_type": "Bank", "lender_name": "IDFC FIRST Bank", "roi_start_pct": 7.75, "max_tenure_yrs": 30, "pf_notes": "Up to 3%", "charges_notes": "Nil floating individual (RBI); 7.75-7.80% onwards"},
        # --- HL NBFC/HFC ---
        {"product": "HL", "lender_type": "NBFC", "lender_name": "Bajaj Housing Finance", "roi_start_pct": 7.45, "max_tenure_yrs": 30, "pf_notes": "Up to ~4% (verify)", "charges_notes": "Nil floating individual (RBI); HL sits in Bajaj Housing"},
        {"product": "HL", "lender_type": "NBFC", "lender_name": "LIC Housing Finance", "roi_start_pct": 7.15, "max_tenure_yrs": 30, "pf_notes": "0.25% (<=1Cr), max 15,000 + GST", "charges_notes": "Nil floating individual (RBI); cheapest HL start rate"},
        {"product": "HL", "lender_type": "NBFC", "lender_name": "Tata Capital (TCHFL)", "roi_start_pct": 7.50, "max_tenure_yrs": 30, "pf_notes": "Up to 3% + GST (BB 999 initial)", "charges_notes": "Nil floating individual (RBI); 7.50-7.75% onwards"},
        {"product": "HL", "lender_type": "NBFC", "lender_name": "Aditya Birla Capital (ABHFL)", "roi_start_pct": 7.75, "max_tenure_yrs": 30, "pf_notes": "0.25%", "charges_notes": "Nil floating individual (RBI); 7.75% onwards"},
        {"product": "HL", "lender_type": "NBFC", "lender_name": "L&T Finance", "roi_start_pct": 7.80, "max_tenure_yrs": 30, "pf_notes": "n/v", "charges_notes": "Nil floating individual (RBI); rate conversion ~0.5% or 10k"},
        {"product": "HL", "lender_type": "NBFC", "lender_name": "PNB Housing Finance", "roi_start_pct": 7.50, "max_tenure_yrs": 30, "pf_notes": "1% + GST, min 3,000 (1 May 2026)", "charges_notes": "7.50-10.05% (sal 7.50%, non-sal 7.75%, fixed 14.75%)"},
        {"product": "HL", "lender_type": "NBFC", "lender_name": "Piramal Finance", "roi_start_pct": 9.99, "max_tenure_yrs": 25, "pf_notes": "n/v", "charges_notes": "9.99% onwards (non-prime mix)"},
        # --- LAP Banks ---
        {"product": "LAP", "lender_type": "Bank", "lender_name": "SBI", "roi_start_pct": 10.10, "max_tenure_yrs": 15, "pf_notes": "n/v", "charges_notes": "10.10-11.65%; 60-70% LAP market LTV"},
        {"product": "LAP", "lender_type": "Bank", "lender_name": "HDFC Bank", "roi_start_pct": 8.55, "max_tenure_yrs": 15, "pf_notes": "Up to 1%, min 7,500", "charges_notes": "8.55-13.00% (repo + 3.05% to 7.50%, Oct 2026)"},
        {"product": "LAP", "lender_type": "Bank", "lender_name": "ICICI Bank", "roi_start_pct": 10.60, "max_tenure_yrs": 15, "pf_notes": "n/v", "charges_notes": "10.60-12.50%"},
        {"product": "LAP", "lender_type": "Bank", "lender_name": "Axis Bank", "roi_start_pct": 9.90, "max_tenure_yrs": 20, "pf_notes": "1% or 10,000 whichever higher", "charges_notes": "9.90-10.95% (sources conflict); up to 20 yrs"},
        {"product": "LAP", "lender_type": "Bank", "lender_name": "Kotak Mahindra Bank", "roi_start_pct": 9.15, "max_tenure_yrs": 15, "pf_notes": "n/v", "charges_notes": "9.15% onwards"},
        {"product": "LAP", "lender_type": "Bank", "lender_name": "Bank of Baroda", "roi_start_pct": 10.85, "max_tenure_yrs": 15, "pf_notes": "n/v", "charges_notes": "10.85-16.50%"},
        {"product": "LAP", "lender_type": "Bank", "lender_name": "PNB", "roi_start_pct": 10.15, "max_tenure_yrs": 15, "pf_notes": "n/v", "charges_notes": "10.15-14.00%"},
        {"product": "LAP", "lender_type": "Bank", "lender_name": "Union Bank of India", "roi_start_pct": 10.45, "max_tenure_yrs": 15, "pf_notes": "n/v", "charges_notes": "10.45-13.15%"},
        {"product": "LAP", "lender_type": "Bank", "lender_name": "IDFC FIRST Bank", "roi_start_pct": 8.75, "max_tenure_yrs": 15, "pf_notes": "n/v", "charges_notes": "8.75-16.25% (BB 9.50% onwards)"},
        # --- LAP NBFC/HFC ---
        {"product": "LAP", "lender_type": "NBFC", "lender_name": "Bajaj Finance / Bajaj Housing", "roi_start_pct": 8.00, "max_tenure_yrs": 18, "pf_notes": "Up to 3.54% incl. taxes", "charges_notes": "8.00-18.00% (BHFL 9.75-18%); tickets up to 10.5 Cr"},
        {"product": "LAP", "lender_type": "NBFC", "lender_name": "Tata Capital", "roi_start_pct": 9.00, "max_tenure_yrs": 15, "pf_notes": "Up to 3%", "charges_notes": "9.00-17.00% floating; TCHFL 9.85-10.10%"},
        {"product": "LAP", "lender_type": "NBFC", "lender_name": "LIC Housing Finance", "roi_start_pct": 9.50, "max_tenure_yrs": 15, "pf_notes": "n/v", "charges_notes": "9.50-12.85%"},
        {"product": "LAP", "lender_type": "NBFC", "lender_name": "Aditya Birla Capital", "roi_start_pct": 8.95, "max_tenure_yrs": 15, "pf_notes": "Up to 1.5% + GST", "charges_notes": "8.95-12.00% floating (Nov 2026); 2-4% biz/firm"},
        {"product": "LAP", "lender_type": "NBFC", "lender_name": "L&T Finance", "roi_start_pct": 9.50, "max_tenure_yrs": 15, "pf_notes": "n/v", "charges_notes": "9.50-9.60% onwards; up to 2% floating / 3-4% fixed"},
        {"product": "LAP", "lender_type": "NBFC", "lender_name": "PNB Housing Finance", "roi_start_pct": 8.99, "max_tenure_yrs": 15, "pf_notes": "2% + GST (non-home), min 3,000", "charges_notes": "8.99-15.00%; 3% on biz loans <=31 Dec 2025"},
        # --- PL Banks ---
        {"product": "PL", "lender_type": "Bank", "lender_name": "SBI", "roi_start_pct": 10.00, "max_tenure_yrs": 7, "pf_notes": "Up to 1.50%", "charges_notes": "50L / 84m; fixed PL 1-5% post 6-12m cooling"},
        {"product": "PL", "lender_type": "Bank", "lender_name": "HDFC Bank", "roi_start_pct": 10.25, "max_tenure_yrs": 7, "pf_notes": "Up to 6,500", "charges_notes": "50L / 84m; fixed PL 1-5% post 6-12m cooling"},
        {"product": "PL", "lender_type": "Bank", "lender_name": "ICICI Bank", "roi_start_pct": 10.35, "max_tenure_yrs": 6, "pf_notes": "Up to 2% (page also 2.5%)", "charges_notes": "50L / 72m; fixed PL 1-5% post 6-12m cooling"},
        {"product": "PL", "lender_type": "Bank", "lender_name": "Axis Bank", "roi_start_pct": 9.99, "max_tenure_yrs": 7, "pf_notes": "Up to 2%", "charges_notes": "9.99%* start; 40L / 84m"},
        {"product": "PL", "lender_type": "Bank", "lender_name": "Kotak Mahindra Bank", "roi_start_pct": 9.95, "max_tenure_yrs": 6, "pf_notes": "Up to 5%", "charges_notes": "9.95%* start; 1Cr / 72m"},
        {"product": "PL", "lender_type": "Bank", "lender_name": "Bank of Baroda", "roi_start_pct": 10.40, "max_tenure_yrs": 7, "pf_notes": "Up to 2%", "charges_notes": "50L / 84m"},
        {"product": "PL", "lender_type": "Bank", "lender_name": "PNB", "roi_start_pct": 10.50, "max_tenure_yrs": 7, "pf_notes": "Up to 1%", "charges_notes": "10.50-17.05%; 20L / 84m"},
        {"product": "PL", "lender_type": "Bank", "lender_name": "Canara Bank", "roi_start_pct": 9.95, "max_tenure_yrs": 7, "pf_notes": "Up to 0.50%", "charges_notes": "9.95-16.00%; 30L / 84m"},
        {"product": "PL", "lender_type": "Bank", "lender_name": "Union Bank of India", "roi_start_pct": 9.15, "max_tenure_yrs": 7, "pf_notes": "Up to 1%", "charges_notes": "9.15-12.90%; 50L / 84m"},
        {"product": "PL", "lender_type": "Bank", "lender_name": "IDFC FIRST Bank", "roi_start_pct": 9.99, "max_tenure_yrs": 5, "pf_notes": "Zero per table (text up to 2%)", "charges_notes": "15L / 60m"},
        # --- PL NBFC ---
        {"product": "PL", "lender_type": "NBFC", "lender_name": "Bajaj Finance", "roi_start_pct": 10.00, "max_tenure_yrs": 9, "pf_notes": "Up to 1.2%", "charges_notes": "10.00-30.50%; 55L / 108m"},
        {"product": "PL", "lender_type": "NBFC", "lender_name": "Tata Capital", "roi_start_pct": 10.99, "max_tenure_yrs": 6, "pf_notes": "Up to 3.5%", "charges_notes": "35L / 72m"},
        # --- UBL Banks ---
        {"product": "UBL", "lender_type": "Bank", "lender_name": "HDFC Bank", "roi_start_pct": 9.99, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "9.99%* start (15 Oct 2026); fixed biz up to 4%"},
        {"product": "UBL", "lender_type": "Bank", "lender_name": "Kotak Mahindra Bank", "roi_start_pct": 9.50, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "9.50% start (15 Oct 2026); fixed biz up to 4%"},
        {"product": "UBL", "lender_type": "Bank", "lender_name": "IDFC FIRST Bank", "roi_start_pct": 13.00, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "13.00% start (15 Oct 2026)"},
        {"product": "UBL", "lender_type": "Bank", "lender_name": "Axis Bank", "roi_start_pct": 14.00, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "14.00%* start (15 Oct 2026)"},
        {"product": "UBL", "lender_type": "Bank", "lender_name": "ICICI Bank", "roi_start_pct": 14.00, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "14.00%* start (15 Oct 2026)"},
        # --- UBL NBFC ---
        {"product": "UBL", "lender_type": "NBFC", "lender_name": "Bajaj Finance", "roi_start_pct": 14.00, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "14.00%* start (15 Oct 2026)"},
        {"product": "UBL", "lender_type": "NBFC", "lender_name": "Tata Capital", "roi_start_pct": 12.00, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "12.00% start (15 Oct 2026)"},
        {"product": "UBL", "lender_type": "NBFC", "lender_name": "Aditya Birla Capital", "roi_start_pct": 14.00, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "14.00%* start (15 Oct 2026)"},
        {"product": "UBL", "lender_type": "NBFC", "lender_name": "HDB Financial Services", "roi_start_pct": 13.00, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "13.00% start (15 Oct 2026)"},
        {"product": "UBL", "lender_type": "NBFC", "lender_name": "L&T Finance", "roi_start_pct": 10.00, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "10.00% start (15 Oct 2026)"},
        {"product": "UBL", "lender_type": "NBFC", "lender_name": "Poonawalla Fincorp", "roi_start_pct": 15.00, "max_tenure_yrs": 5, "pf_notes": "Typical UBL PF up to 5%", "charges_notes": "15.00% start (15 Oct 2026)"},
    ]


def _parse_metadata_from_pdf(full_text: str, pdf_name: str) -> dict[str, Any]:
    """Extract as-of date and repo rate from PDF text when present."""
    as_of = pdf_name
    date_match = re.search(
        r"(?:as of|as on)\s+(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})", full_text, re.IGNORECASE
    )
    if date_match:
        as_of = f"Benchmark as of {date_match.group(1)}"

    repo_rate = 6.00                            # RBI repo rate after the 4 Dec 2026 MPC (used only when a PDF does not state one)
    repo_match = re.search(r"repo rate[^0-9]{0,25}(\d+\.\d{2})\s*%", full_text, re.IGNORECASE)
    if repo_match:
        repo_rate = float(repo_match.group(1))

    return {"benchmark_label": as_of, "repo_rate_pct": repo_rate}


PRODUCT_LABEL = {"HL": "Home Loan", "LAP": "LAP", "PL": "Personal Loan", "UBL": "Business Loan"}
DEFAULT_ROI_PCT = {"HL": 8.35, "LAP": 10.15, "PL": 11.50, "UBL": 14.50}      # same numbers the app falls back to
DEFAULT_TENURE_YRS = {"HL": 30, "LAP": 15, "PL": 5, "UBL": 5}
_CACHE: dict = {}
_CACHE_MAX = 8


def _num(v) -> Optional[float]:
    """float(v) or None for blank / NaN / text. Workbook cells can be blank, so every number goes through here."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def _workbook_dirs(custom_path) -> list:
    return [Path(custom_path).parent if custom_path else None, Path(__file__).resolve().parent, Path.cwd(), Path(__file__).resolve().parent.parent]


def _file_sig(p) -> tuple:
    try:
        st = os.stat(p)
        return (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(p), None, None)


def _source_signature(custom_path) -> tuple:
    """Changes whenever the PDF or the benchmark workbook is replaced / edited, so a cached load is never stale."""
    parts = []
    try:
        parts.append(_file_sig(get_pdf_path(custom_path)))
    except Exception:
        parts.append(("no-pdf",))
    if _bstore is not None:
        try:
            wb = _bstore.find_workbook(*_workbook_dirs(custom_path))
            parts.append(_file_sig(wb) if wb else ("no-workbook",))
        except Exception:
            parts.append(("workbook-error",))
    return tuple(parts)


def load_pdf_market_watch(custom_path: str | Path | None = None) -> Dict[str, Any]:
    """Cached front door: the hard-eligibility path calls this on every click, so the PDF and workbook are read once and
    re-read only when either file changes on disk. Callers get their own top-level dict (the tables inside are shared; do not edit them in place)."""
    key = (str(custom_path) if custom_path else "", _source_signature(custom_path))
    hit = _CACHE.get(key)
    if hit is None:
        hit = _load_pdf_market_watch_uncached(custom_path)
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.clear()
        _CACHE[key] = hit
    return dict(hit)


def _load_pdf_market_watch_uncached(custom_path: str | Path | None = None) -> Dict[str, Any]:
    """
    Single PDF Market Watch loader powering:
      - Market Watch Tab
      - Eligibility Calculation
      - Dashboard Summary
    """
    # FOOLPROOF: if the quarterly PDF is missing or unreadable (for example it was never committed to GitHub),
    # keep every page working on the built-in baseline table below instead of crashing.
    try:
        pdf_path = get_pdf_path(custom_path)
        pages = extract_pdf_pages(pdf_path)
        pdf_label = pdf_path.name
    except Exception:
        pdf_path = Path("built-in-baseline")
        pages = []
        pdf_label = "Built-in baseline (quarterly PDF not found)"
    full_text = "\n".join(p["text"] for p in pages)
    meta = _parse_metadata_from_pdf(full_text, pdf_label)

    # The editable workbook is the primary source when it is present and readable; otherwise the PDF + baseline path below runs.
    bm, bm_problem = None, ""
    if _bstore is not None:
        try:
            wb_path = _bstore.find_workbook(*_workbook_dirs(custom_path))
            if wb_path is not None:
                bm = _bstore.read_workbook(wb_path)
        except Exception as exc:               # a broken workbook must never take the site down
            bm, bm_problem = None, f"{type(exc).__name__}: {str(exc)[:160]}"

    lenders_df = pd.DataFrame(_baseline_lenders_2026_q3())
    foir_override = None
    if bm is not None:
        wb_lenders, wb_foir = _bstore.legacy_frames(bm)
        if not wb_lenders.empty:
            lenders_df = wb_lenders
            meta = {"benchmark_label": bm.label, "repo_rate_pct": bm.repo_rate_pct}
            if not wb_foir.empty:
                foir_override = wb_foir

    # Allow live PDF rate overrides when 'Lender | ROI p.a.' lines appear in future quarterly PDFs (baseline path only:
    # a name-only match would overwrite every product of that lender, so it never runs on the product-aware workbook)
    for line in (full_text.splitlines() if bm is None else []):
        m = re.match(r"^\s*([A-Za-z0-9 &./()-]{2,35})\s*\|\s*(\d{1,2}\.\d{2})\s*%", line)
        if m:
            raw_name = m.group(1).strip()
            rate_val = float(m.group(2))
            mask = lenders_df["lender_name"].str.lower() == raw_name.lower()
            if mask.any() and 6.0 <= rate_val <= 36.0:
                lenders_df.loc[mask, "roi_start_pct"] = rate_val

    foir_rows = [
        {"borrower_category": "Salaried", "slab": "20k-40k", "product": "HL", "bank_foir": 0.45, "nbfc_foir": 0.50},
        {"borrower_category": "Salaried", "slab": "20k-40k", "product": "LAP", "bank_foir": 0.45, "nbfc_foir": 0.50},
        {"borrower_category": "Salaried", "slab": "20k-40k", "product": "PL", "bank_foir": 0.43, "nbfc_foir": 0.50},
        {"borrower_category": "Salaried", "slab": "40k-75k", "product": "HL", "bank_foir": 0.53, "nbfc_foir": 0.58},
        {"borrower_category": "Salaried", "slab": "40k-75k", "product": "LAP", "bank_foir": 0.53, "nbfc_foir": 0.58},
        {"borrower_category": "Salaried", "slab": "40k-75k", "product": "PL", "bank_foir": 0.48, "nbfc_foir": 0.55},
        {"borrower_category": "Salaried", "slab": "75k-1L", "product": "HL", "bank_foir": 0.58, "nbfc_foir": 0.63},
        {"borrower_category": "Salaried", "slab": "75k-1L", "product": "LAP", "bank_foir": 0.58, "nbfc_foir": 0.63},
        {"borrower_category": "Salaried", "slab": "75k-1L", "product": "PL", "bank_foir": 0.53, "nbfc_foir": 0.58},
        {"borrower_category": "Salaried", "slab": "1L+", "product": "HL", "bank_foir": 0.65, "nbfc_foir": 0.70},
        {"borrower_category": "Salaried", "slab": "1L+", "product": "LAP", "bank_foir": 0.65, "nbfc_foir": 0.70},
        {"borrower_category": "Salaried", "slab": "1L+", "product": "PL", "bank_foir": 0.58, "nbfc_foir": 0.63},
        {"borrower_category": "Self-Employed", "slab": "ITR", "product": "HL_LAP", "bank_foir": 0.55, "nbfc_foir": 0.60},
        {"borrower_category": "Self-Employed", "slab": "ITR", "product": "UBL", "bank_foir": 0.50, "nbfc_foir": 0.55},
        {"borrower_category": "Self-Employed", "slab": "GST", "product": "HL_LAP", "bank_foir": 0.50, "nbfc_foir": 0.55},
        {"borrower_category": "Self-Employed", "slab": "GST", "product": "UBL", "bank_foir": 0.45, "nbfc_foir": 0.50},
        {"borrower_category": "Self-Employed", "slab": "Banking", "product": "HL_LAP", "bank_foir": 0.50, "nbfc_foir": 0.55},
        {"borrower_category": "Self-Employed", "slab": "Banking", "product": "UBL", "bank_foir": 0.45, "nbfc_foir": 0.50},
        {"borrower_category": "Self-Employed", "slab": "Cash", "product": "HL_LAP", "bank_foir": 0.45, "nbfc_foir": 0.50},
    ]
    foir_df = foir_override if foir_override is not None else pd.DataFrame(foir_rows)

    summary_rows = []
    for prod in ["HL", "LAP", "PL", "UBL"]:
        sub = lenders_df[lenders_df["product"] == prod]
        banks = sub[sub["lender_type"] == "Bank"]["roi_start_pct"].dropna()
        nbfcs = sub[sub["lender_type"] == "NBFC"]["roi_start_pct"].dropna()
        ltv_cap = 0.90 if prod == "HL" else (0.70 if prod == "LAP" else 0.0)
        roi_all = pd.to_numeric(sub["roi_start_pct"], errors="coerce").dropna()
        ten_all = pd.to_numeric(sub["max_tenure_yrs"], errors="coerce").dropna()
        summary_rows.append({
            "product": prod,
            "bank_avg_roi_pct": round(float(banks.mean()), 2) if not banks.empty else None,
            "nbfc_avg_roi_pct": round(float(nbfcs.mean()), 2) if not nbfcs.empty else None,
            "min_start_roi_pct": round(float(roi_all.min()), 2) if not roi_all.empty else None,
            "max_start_roi_pct": round(float(roi_all.max()), 2) if not roi_all.empty else None,
            "max_ltv_pct": ltv_cap,
            # a product with no usable tenure in the data (for example a workbook that lists only some products) gets the shipped default
            "max_tenure_yrs": int(ten_all.max()) if not ten_all.empty else DEFAULT_TENURE_YRS[prod],
            "floating_ind_foreclosure": "Nil (RBI)",
        })

    out = {
        "pdf_path": str(pdf_path),
        "page_count": len(pages),
        "benchmark_label": meta["benchmark_label"],
        "repo_rate_pct": meta["repo_rate_pct"],
        "pages": pages,
        "lenders": lenders_df,
        "foir": foir_df,
        "summary": pd.DataFrame(summary_rows),
    }
    if bm is not None:
        pb = _bstore.product_benchmarks(bm)
        out["benchmarks"] = {k: {a: b for a, b in v.items() if a not in ("basis", "lenders_counted")} for k, v in pb.items()}
        out["benchmark_basis"] = {k: v["basis"] for k, v in pb.items()}
        out["benchmark_store"] = bm
        out["workbook_path"] = bm.path
        out["benchmark_warnings"] = list(bm.warnings)
    elif bm_problem:
        out["benchmark_warnings"] = [f"Benchmark workbook ignored ({bm_problem}); built-in baseline used."]
    return out


def get_eligibility_inputs_from_pdf(
    mw_data: Dict[str, Any],
    product: str,
    lender_type: str = "Bank",
    borrower_type: str = "Salaried",
    monthly_income: float = 75000.0,
    se_method: str = "ITR",
    property_value: Optional[float] = None,
) -> Dict[str, Any]:
    """Calculate ROI, FOIR, LTV, and max tenure directly from the loaded quarterly PDF."""
    prod = product.upper()
    l_type = "NBFC" if lender_type.upper().startswith("NBFC") else "Bank"
    foir_col = "nbfc_foir" if l_type == "NBFC" else "bank_foir"

    p_rows = mw_data["lenders"][
        (mw_data["lenders"]["product"] == prod) & (mw_data["lenders"]["lender_type"] == l_type)
    ]
    # ROI: the same benchmark the soft check uses (typed override > median of trusted lenders > shipped default), so the soft and hard
    # screens never quote two different rates for one product. Only when no benchmark table exists does it fall back to the lender rows.
    pb = (mw_data.get("benchmarks") or {}).get(PRODUCT_LABEL.get(prod, ""), {})
    benchmark_roi = _num(pb.get("roi_min_benchmark_pct"))
    if benchmark_roi is None or benchmark_roi <= 0:
        row_roi = _num(pd.to_numeric(p_rows["roi_start_pct"], errors="coerce").mean()) if not p_rows.empty else None
        benchmark_roi = row_roi if (row_roi is not None and row_roi > 0) else DEFAULT_ROI_PCT.get(prod, 10.0)
    benchmark_roi = round(float(benchmark_roi), 2)
    row_ten = _num(pd.to_numeric(p_rows["max_tenure_yrs"], errors="coerce").max()) if not p_rows.empty else None
    if row_ten is None or row_ten < 1:
        row_ten = _num(pb.get("max_tenure_benchmark_yrs"))
    max_tenure_yrs = int(row_ten) if (row_ten is not None and row_ten >= 1) else DEFAULT_TENURE_YRS.get(prod, 5)

    foir_df = mw_data["foir"]
    foir_val = 0.50
    if borrower_type.lower().startswith("sal"):
        slab = "20k-40k" if monthly_income < 40000 else ("40k-75k" if monthly_income < 75000 else ("75k-1L" if monthly_income < 100000 else "1L+"))
        m = foir_df[(foir_df["borrower_category"] == "Salaried") & (foir_df["product"] == prod) & (foir_df["slab"] == slab)]
        if not m.empty:
            foir_val = float(m[foir_col].iloc[0])
    else:
        p_key = "UBL" if prod == "UBL" else "HL_LAP"
        m = foir_df[(foir_df["borrower_category"] == "Self-Employed") & (foir_df["product"] == p_key) & (foir_df["slab"].str.upper() == se_method.upper())]
        if not m.empty:
            foir_val = float(m[foir_col].iloc[0])

    ltv_pct = 0.0
    max_ltv_loan = None
    if prod == "HL":
        if property_value is not None:
            ltv_pct = 0.90 if property_value <= 3_000_000 else (0.80 if property_value <= 7_500_000 else 0.75)
            max_ltv_loan = property_value * ltv_pct
            try:                                   # RBI's size bands on the loan, same helper the soft check uses
                import loaniq_tools as _lt
                hm = _lt.housing_max_loan(property_value)
                if property_value > 0 and hm["max_loan"] > 0:
                    max_ltv_loan = float(hm["max_loan"])
                    ltv_pct = max_ltv_loan / float(property_value)
            except Exception:
                pass
        else:
            ltv_pct = 0.90
    elif prod == "LAP":
        ltv_pct = 0.70
        if property_value is not None:
            max_ltv_loan = property_value * ltv_pct

    return {
        "product": prod,
        "lender_type": l_type,
        "benchmark_roi_pct": benchmark_roi,
        "foir_pct": foir_val,
        "ltv_pct": ltv_pct,
        "max_ltv_loan": max_ltv_loan,
        "max_tenure_yrs": max_tenure_yrs,
    }


def get_dashboard_summary_from_pdf(mw_data: Dict[str, Any], product: str) -> Dict[str, Any]:
    """Return Dashboard Summary metrics and top bank/NBFC rows from the PDF dataset."""
    prod = product.upper()
    s_row = mw_data["summary"][mw_data["summary"]["product"] == prod]
    sub = mw_data["lenders"][mw_data["lenders"]["product"] == prod].sort_values("roi_start_pct")
    return {
        "benchmark_label": mw_data["benchmark_label"],
        "repo_rate_pct": mw_data["repo_rate_pct"],
        "product": prod,
        "summary": s_row.to_dict(orient="records")[0] if not s_row.empty else {},
        "top_banks": sub[sub["lender_type"] == "Bank"].head(3),
        "top_nbfcs": sub[sub["lender_type"] == "NBFC"].head(3),
    }
def get_calculator_benchmark_context(
    product: str,
    lender_type: str = "Bank",
    borrower_type: str = "Salaried",
    monthly_income: float = 75000.0,
    se_method: str = "ITR",
    property_value: float | None = None,
    pdf_path: str | None = None,
) -> dict:
    """
    Unified Market Watch context for both eligibility_calculator.py (Soft)
    and hard_eligibility_calculator.py (Hard).
    """
    mw = load_pdf_market_watch(pdf_path)
    params = get_eligibility_inputs_from_pdf(
        mw_data=mw,
        product=product,
        lender_type=lender_type,
        borrower_type=borrower_type,
        monthly_income=monthly_income,
        se_method=se_method,
        property_value=property_value,
    )

    prod = product.upper()
    lenders_df = mw["lenders"][mw["lenders"]["product"] == prod].copy()
    lenders_df = lenders_df.sort_values("roi_start_pct", na_position="last")

    return {
        "benchmark_label": mw["benchmark_label"],
        "repo_rate_pct": mw["repo_rate_pct"],
        "roi_pct": params["benchmark_roi_pct"],
        "foir_pct": params["foir_pct"],
        "ltv_pct": params["ltv_pct"],
        "max_ltv_loan": params["max_ltv_loan"],
        "max_tenure_yrs": params["max_tenure_yrs"],
        "lenders_table": lenders_df,
        "summary_table": mw["summary"],
    }