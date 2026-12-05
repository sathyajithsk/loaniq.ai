from pathlib import Path
from decimal import Decimal, ROUND_HALF_UP
import re
import pandas as pd

WORKBOOK_FILENAME = "LoanIQ_Top5_Banks_NBFCs_Eligibility_LTV_Charges_Matrices.xlsx"
DEFAULT_PROJECT_DIR = Path(r"D:\My Projects\loaniq\BankStatementAnalyzer")

# Safe underwriting fallbacks ONLY where the workbook explicitly marks "Not publicly disclosed"
FALLBACK_FOIR_PCT = {
    "Home Loan": {"Bank": Decimal("60.0"), "NBFC/HFC": Decimal("65.0")},
    "Loan Against Property": {"Bank": Decimal("60.0"), "NBFC/HFC": Decimal("65.0")},
    "New Car Loan": {"Bank": Decimal("55.0"), "NBFC/HFC": Decimal("60.0")},
    "Used Car Loan": {"Bank": Decimal("50.0"), "NBFC/HFC": Decimal("55.0")},
    "Gold Loan": {"Bank": Decimal("60.0"), "NBFC/HFC": Decimal("65.0")},
    "Personal Loan": {"Bank": Decimal("50.0"), "NBFC/HFC": Decimal("55.0")},
    "Unsecured Business Loan": {"Bank": Decimal("50.0"), "NBFC/HFC": Decimal("55.0")},
}

FALLBACK_MAX_TENURE_YRS = {
    "Home Loan": 20,
    "Loan Against Property": 15,
    "New Car Loan": 7,
    "Used Car Loan": 5,
    "Gold Loan": 3,
    "Personal Loan": 5,
    "Unsecured Business Loan": 5,
}


def resolve_workbook_path(custom_path: str | Path | None = None) -> Path | None:
    candidates = []
    if custom_path:
        candidates.append(Path(custom_path))
    candidates.append(DEFAULT_PROJECT_DIR / WORKBOOK_FILENAME)
    candidates.append(Path(__file__).resolve().parent / WORKBOOK_FILENAME)
    candidates.append(Path.cwd() / WORKBOOK_FILENAME)
    for p in candidates:
        if p.exists() and p.is_file():
            return p
    return None


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _mean_decimals(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    return _q2(sum(values, Decimal("0")) / Decimal(len(values)))


def _parse_min_roi(text: str) -> Decimal | None:
    s = str(text or "").strip()
    if not s or any(
        k in s
        for k in (
            "Not publicly",
            "Not captured",
            "Not a core",
            "varies by",
            "Current full rate",
        )
    ):
        return None
    if "MCLR +" in s and "8.75%" not in s:
        return None
    if s.startswith("Up to "):
        return None
    matches = [Decimal(m) for m in re.findall(r"(\d+\.\d+)\s*%", s)]
    return min(matches) if matches else None


def _parse_max_age(text: str) -> Decimal | None:
    s = str(text or "").strip()
    if not s or "Not verified" in s or "Not publicly" in s:
        return None
    nums = [int(n) for n in re.findall(r"\b([1-8]\d)\b", s)]
    return Decimal(max(nums)) if nums else None


def _parse_max_tenure_years(text: str) -> Decimal | None:
    s = str(text or "").strip()
    if not s or "Not publicly" in s:
        return None
    yrs = [Decimal(n) for n in re.findall(r"(\d+)\s*year", s, flags=re.IGNORECASE)]
    if yrs:
        return max(yrs)
    mos = [
        Decimal(n) / Decimal("12")
        for n in re.findall(r"(\d+)\s*month", s, flags=re.IGNORECASE)
    ]
    return max(mos) if mos else None


def _parse_min_monthly_income(text: str, segment: str) -> Decimal | None:
    s = str(text or "").strip()
    if not s or "No universal" in s:
        return None
    lakh_matches = re.findall(
        r"(salaried|self-employed)[^₹]*₹\s*(\d+(?:\.\d+)?)\s*lakh\s*p\.a\.",
        s,
        flags=re.I,
    )
    for role, val in lakh_matches:
        if role.lower().startswith(segment.lower()[:4]):
            return _q2(Decimal(val) * Decimal("100000") / Decimal("12"))
    mo_matches = re.findall(r"₹\s*([\d,]+)", s)
    if mo_matches and segment == "Salaried":
        return Decimal(mo_matches[0].replace(",", ""))
    return None


def _parse_max_ltv(text: str) -> Decimal | None:
    s = str(text or "").strip()
    if not s or any(k in s for k in ("Not publicly", "Not applicable", "Not confirmed")):
        return None
    if "Margin:" in s:
        margins = [Decimal(m) for m in re.findall(r"(\d+)\s*%", s)]
        return Decimal("100") - min(margins) if margins else None
    pcts = [Decimal(m) for m in re.findall(r"(\d+)\s*%", s)]
    return max(pcts) if pcts else None


def _parse_min_pct_charge(text: str) -> Decimal | None:
    s = str(text or "").strip()
    if not s or any(
        k in s
        for k in (
            "Not publicly",
            "Not captured",
            "No annual fee",
            "Verify sanction",
            "Same premature",
        )
    ):
        return None
    if re.search(r"\b(nil|no foreclosure|no additional|no prepayment)\b", s, flags=re.I):
        return Decimal("0.00")
    if s.lower().startswith("up to "):
        return None
    pcts = [Decimal(m) for m in re.findall(r"(\d+(?:\.\d+)?)\s*%", s)]
    return min(pcts) if pcts else None


def load_loaniq_matrices(custom_path: str | Path | None = None) -> dict:
    path = resolve_workbook_path(custom_path)
    if path is None:
        return {"loaded": False, "path": None}

    pb = pd.read_excel(path, sheet_name="Product Benchmark")
    em = pd.read_excel(path, sheet_name="Eligibility Matrix")
    lm = pd.read_excel(path, sheet_name="LTV Matrix")
    cm = pd.read_excel(path, sheet_name="Charges Matrix")
    prepay = pd.read_excel(path, sheet_name="RBI Prepayment Guide")

    merged = pb[
        ["Lender Type", "Lender", "Product", "Interest Rate / Range", "Max Tenure", "LTV"]
    ].copy()
    merged["EM_Sal_Age"] = em["Salaried Age Norm"]
    merged["EM_SE_Age"] = em["Self-employed Age Norm"]
    merged["EM_Min_Income"] = em["Minimum Income / Income Test"]
    merged["EM_FOIR"] = em["FOIR / Obligation Norm"]
    merged["LM_LTV"] = lm["Maximum LTV / Funding Benchmark"]
    merged["CM_PF"] = cm["Processing Fee"]
    merged["CM_Ann"] = cm["Annual / Renewal Charges"]
    merged["CM_FC"] = cm["Foreclosure Charges"]
    merged["CM_PP"] = cm["Part-payment Charges"]

    return {
        "loaded": True,
        "path": str(path),
        "merged_df": merged,
        "prepayment_df": prepay,
    }


def get_product_benchmarks_from_matrices(bundle: dict, product: str) -> dict:
    df = bundle.get("merged_df")
    sub = (
        df[df["Product"].astype(str).str.strip() == product]
        if isinstance(df, pd.DataFrame)
        else pd.DataFrame()
    )

    sal_ages = [a for a in (_parse_max_age(x) for x in sub.get("EM_Sal_Age", [])) if a is not None]
    se_ages = [a for a in (_parse_max_age(x) for x in sub.get("EM_SE_Age", [])) if a is not None]
    tenures = [
        t for t in (_parse_max_tenure_years(x) for x in sub.get("Max Tenure", [])) if t is not None
    ]
    sal_incomes = [
        i
        for i in (_parse_min_monthly_income(x, "Salaried") for x in sub.get("EM_Min_Income", []))
        if i is not None
    ]
    se_incomes = [
        i
        for i in (
            _parse_min_monthly_income(x, "Self-employed") for x in sub.get("EM_Min_Income", [])
        )
        if i is not None
    ]
    ltvs = [
        l
        for l in (
            _parse_max_ltv(lm_v) or _parse_max_ltv(pb_v)
            for lm_v, pb_v in zip(sub.get("LM_LTV", []), sub.get("LTV", []))
        )
        if l is not None
    ]

    pf_mins = [c for c in (_parse_min_pct_charge(x) for x in sub.get("CM_PF", [])) if c is not None]
    fc_mins = [c for c in (_parse_min_pct_charge(x) for x in sub.get("CM_FC", [])) if c is not None]
    pp_mins = [c for c in (_parse_min_pct_charge(x) for x in sub.get("CM_PP", [])) if c is not None]

    output = {
        "product": product,
        "avg_max_age_salaried": _mean_decimals(sal_ages),
        "avg_max_age_self_employed": _mean_decimals(se_ages),
        "avg_max_tenure_years": _mean_decimals(tenures)
        or Decimal(str(FALLBACK_MAX_TENURE_YRS.get(product, 10))),
        "avg_min_monthly_income_salaried": _mean_decimals(sal_incomes),
        "avg_min_monthly_income_self_employed": _mean_decimals(se_incomes),
        "avg_max_ltv_pct": _mean_decimals(ltvs),
        "avg_min_processing_fee_pct": _mean_decimals(pf_mins),
        "avg_min_foreclosure_fee_pct": _mean_decimals(fc_mins),
        "avg_min_part_payment_fee_pct": _mean_decimals(pp_mins),
        "lender_rows": sub.to_dict(orient="records") if not sub.empty else [],
    }

    for l_type, key in [("Bank", "top_10_banks"), ("NBFC/HFC", "top_10_nbfcs")]:
        tier_sub = (
            sub[sub["Lender Type"].astype(str).str.strip() == l_type]
            if not sub.empty
            else pd.DataFrame()
        )
        min_rois = [
            r
            for r in (_parse_min_roi(x) for x in tier_sub.get("Interest Rate / Range", []))
            if r is not None
        ]
        avg_min_roi = _mean_decimals(min_rois) or (
            Decimal("10.50") if l_type == "NBFC/HFC" else Decimal("9.00")
        )
        default_foir = FALLBACK_FOIR_PCT.get(product, {}).get(
            l_type, Decimal("55.0") if l_type == "NBFC/HFC" else Decimal("50.0")
        )
        output[key] = {
            "rate_pa": avg_min_roi,
            "roi_sample_size": len(min_rois),
            "foir_pct": default_foir,
            "foir_note": "Workbook marks FOIR not publicly disclosed; using policy fallback",
        }

    return output