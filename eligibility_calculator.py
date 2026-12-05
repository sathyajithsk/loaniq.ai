from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from pdf_market_watch_engine import (
    load_pdf_market_watch,
    get_eligibility_inputs_from_pdf,
    get_calculator_benchmark_context,
)

# Product categorization for UI and LTV rules (supports both display names and short codes)
SECURED_PRODUCTS = {
    "Home Loan",
    "HL",
    "Loan Against Property",
    "LAP",
    "New Car Loan",
    "Used Car Loan",
    "Gold Loan",
}
UNSECURED_PRODUCTS = {
    "Personal Loan",
    "PL",
    "Unsecured Business Loan",
    "UBL",
}
ALL_PRODUCTS = [
    "Home Loan",
    "Loan Against Property",
    "New Car Loan",
    "Used Car Loan",
    "Gold Loan",
    "Personal Loan",
    "Unsecured Business Loan",
]

_PRODUCT_CODE_MAP = {
    "home loan": "HL",
    "hl": "HL",
    "loan against property": "LAP",
    "lap": "LAP",
    "personal loan": "PL",
    "pl": "PL",
    "unsecured business loan": "UBL",
    "ubl": "UBL",
}


def _to_pdf_product_code(product: str) -> str:
    code = _PRODUCT_CODE_MAP.get(product.strip().lower())
    if code is None:
        # FIX: car / gold loans used to be silently benchmarked as LAP. Refuse instead of showing a wrong number.
        raise ValueError(f"Product '{product}' has no benchmark in the Market Watch file")
    return code


def _to_decimal(val: Any, default: str = "0") -> Decimal:
    if val is None:
        return Decimal(default)
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except Exception:
        return Decimal(default)


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q0(val: Decimal) -> Decimal:
    return val.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def max_loan_from_emi(max_emi: Decimal, annual_rate_pct: Decimal, tenure_months: int) -> Decimal:
    """Present value of an annuity: P = EMI * ((1+r)^n - 1) / (r * (1+r)^n)."""
    if max_emi <= Decimal("0") or tenure_months <= 0:
        return Decimal("0")
    if annual_rate_pct <= Decimal("0"):
        return _q0(max_emi * Decimal(tenure_months))

    r = (annual_rate_pct / Decimal("100")) / Decimal("12")
    one_plus_r_n = (Decimal("1") + r) ** tenure_months
    pv = max_emi * (one_plus_r_n - Decimal("1")) / (r * one_plus_r_n)
    return _q0(pv)


def emi_from_principal(principal: Decimal, annual_rate_pct: Decimal, tenure_months: int) -> Decimal:
    """Standard monthly EMI formula."""
    if principal <= Decimal("0") or tenure_months <= 0:
        return Decimal("0")
    if annual_rate_pct <= Decimal("0"):
        return _q2(principal / Decimal(tenure_months))

    r = (annual_rate_pct / Decimal("100")) / Decimal("12")
    one_plus_r_n = (Decimal("1") + r) ** tenure_months
    emi = principal * r * one_plus_r_n / (one_plus_r_n - Decimal("1"))
    return _q2(emi)


def calculate_loaniq_eligibility(
    product: str,
    employment_type: str,  # "Salaried" or "Self-Employed"
    age_years: int,
    retirement_age: int,
    net_monthly_income: Decimal,
    existing_monthly_emis: Decimal,
    credit_card_outstanding: Decimal = Decimal("0"),
    requested_tenure_years: int | None = None,
    collateral_value: Decimal | None = None,
    se_method: str = "ITR",
    pdf_path: str | None = None,
) -> dict:
    """
    Computes LoanIQ eligibility directly from the quarterly Market Watch PDF.
    """
    net_monthly_income = _to_decimal(net_monthly_income)
    existing_monthly_emis = _to_decimal(existing_monthly_emis)
    credit_card_outstanding = _to_decimal(credit_card_outstanding)
    collateral_value = _to_decimal(collateral_value) if collateral_value is not None else None

    mw = load_pdf_market_watch(pdf_path)
    prod_code = _to_pdf_product_code(product)
    is_salaried = employment_type.strip().lower() == "salaried"
    is_secured = product in SECURED_PRODUCTS or prod_code in {"HL", "LAP"}

    bank_ctx = get_eligibility_inputs_from_pdf(
        mw_data=mw,
        product=prod_code,
        lender_type="Bank",
        borrower_type="Salaried" if is_salaried else "Self-Employed",
        monthly_income=float(net_monthly_income),
        se_method=se_method,
        property_value=float(collateral_value) if collateral_value is not None else None,
    )
    nbfc_ctx = get_eligibility_inputs_from_pdf(
        mw_data=mw,
        product=prod_code,
        lender_type="NBFC",
        borrower_type="Salaried" if is_salaried else "Self-Employed",
        monthly_income=float(net_monthly_income),
        se_method=se_method,
        property_value=float(collateral_value) if collateral_value is not None else None,
    )

    # 1. Age & Tenure Cap
    if is_salaried:
        effective_max_maturity_age = min(62, int(retirement_age))
    else:
        effective_max_maturity_age = 70

    remaining_age_years = max(0, effective_max_maturity_age - int(age_years))
    matrix_max_tenure = int(
        max(bank_ctx["max_tenure_yrs"], nbfc_ctx["max_tenure_yrs"])
    )

    if requested_tenure_years and requested_tenure_years > 0:
        effective_tenure_years = min(int(requested_tenure_years), matrix_max_tenure, remaining_age_years)
    else:
        effective_tenure_years = min(matrix_max_tenure, remaining_age_years)

    tenure_months = effective_tenure_years * 12

    # 2. Minimum Income Check (PDF does not set a rigid floor; 0 indicates no hard floor)
    min_income_req = Decimal("0")
    income_shortfall = Decimal("0")

    # 3. Total Monthly Obligations (Active EMIs + 5% of Credit Card Outstanding)
    cc_obligation = _q2(credit_card_outstanding * Decimal("0.05"))
    total_obligations = _q2(existing_monthly_emis + cc_obligation)

    # 4. LTV Cap (for Secured products when collateral value is provided)
    ltv_pct = _to_decimal(bank_ctx["ltv_pct"]) * Decimal("100")
    ltv_cap_amount = None
    if is_secured and collateral_value is not None and collateral_value > Decimal("0") and ltv_pct > Decimal("0"):
        ltv_cap_amount = _q0(collateral_value * (ltv_pct / Decimal("100")))

    # 5. Compute Bank vs NBFC/HFC Eligibility from PDF benchmarks
    tier_configs = [
        ("top_10_banks", "Top-10 Banks PDF Benchmark", bank_ctx),
        ("top_10_nbfcs", "Top-10 NBFCs / HFCs PDF Benchmark", nbfc_ctx),
    ]
    results = {}

    for tier_key, tier_label, t_ctx in tier_configs:
        foir_pct = _q2(_to_decimal(t_ctx["foir_pct"]) * Decimal("100"))
        rate_pa = _q2(_to_decimal(t_ctx["benchmark_roi_pct"]))

        gross_permissible_emi = _q2(net_monthly_income * (foir_pct / Decimal("100")))
        net_available_emi = max(Decimal("0"), _q2(gross_permissible_emi - total_obligations))

        # FIX: tenure and LTV are worked out per tier. Before, banks were given the (longer) NBFC tenure and the bank LTV was reused for NBFCs.
        tier_max_ten = int(t_ctx["max_tenure_yrs"])
        want_ten = int(requested_tenure_years) if (requested_tenure_years and requested_tenure_years > 0) else tier_max_ten
        tier_ten_yrs = max(0, min(want_ten, tier_max_ten, remaining_age_years))
        tier_months = tier_ten_yrs * 12
        tier_ltv_pct = _to_decimal(t_ctx["ltv_pct"]) * Decimal("100")
        tier_ltv_cap = None
        if is_secured and collateral_value is not None and collateral_value > Decimal("0") and tier_ltv_pct > Decimal("0"):
            tier_ltv_cap = _q0(collateral_value * (tier_ltv_pct / Decimal("100")))

        income_based_loan = max_loan_from_emi(net_available_emi, rate_pa, tier_months)
        if tier_ltv_cap is not None:
            final_eligible_loan = min(income_based_loan, tier_ltv_cap)
            limiting_factor = "LTV / Collateral Ceiling" if tier_ltv_cap < income_based_loan else "Income / FOIR Capacity"
        else:
            final_eligible_loan = income_based_loan
            limiting_factor = "Income / FOIR Capacity"

        if tier_months <= 0:
            final_eligible_loan = Decimal("0")
            limiting_factor = "Age / Maturity Cap Reached"

        prod_lenders = mw["lenders"][mw["lenders"]["product"] == prod_code]
        sample_size = int(
            prod_lenders[prod_lenders["lender_type"] == ("NBFC" if tier_key == "top_10_nbfcs" else "Bank")][
                "roi_start_pct"
            ].count()
        )

        results[tier_key] = {
            "label": tier_label,
            "rate_pa": rate_pa,
            "roi_sample_size": sample_size,
            "foir_pct": foir_pct,
            "foir_note": f"{mw['benchmark_label']} ({employment_type} / {prod_code})",
            "gross_permissible_emi": gross_permissible_emi,
            "net_available_emi": net_available_emi,
            "income_based_loan": income_based_loan,
            "ltv_cap_amount": tier_ltv_cap,
            "tenure_years": tier_ten_yrs,
            "tenure_months": tier_months,
            "final_eligible_loan": final_eligible_loan,
            "limiting_factor": limiting_factor,
        }

    prod_lender_rows = (
        mw["lenders"][mw["lenders"]["product"] == prod_code]
        .sort_values("roi_start_pct", na_position="last")
        .to_dict(orient="records")
    )

    return {
        "matrix_loaded": True,
        "matrix_path": mw["pdf_path"],
        "benchmark_label": mw["benchmark_label"],
        "repo_rate_pct": mw["repo_rate_pct"],
        "product": product,
        "product_code": prod_code,
        "category": "Secured" if is_secured else "Unsecured",
        "employment_type": employment_type,
        "age_years": age_years,
        "effective_max_maturity_age": effective_max_maturity_age,
        "matrix_max_tenure_years": matrix_max_tenure,
        "effective_tenure_years": effective_tenure_years,
        "tenure_months": tenure_months,
        "net_monthly_income": net_monthly_income,
        "min_income_req": min_income_req,
        "income_shortfall": income_shortfall,
        "existing_monthly_emis": existing_monthly_emis,
        "cc_obligation": cc_obligation,
        "total_obligations": total_obligations,
        "avg_max_ltv_pct": ltv_pct,
        "avg_min_processing_fee_pct": None,
        "avg_min_foreclosure_fee_pct": Decimal("0"),
        "avg_min_part_payment_fee_pct": Decimal("0"),
        "lender_rows": prod_lender_rows,
        "summary_df": mw["summary"],
        "banks": results["top_10_banks"],
        "nbfcs": results["top_10_nbfcs"],
    }


def run_soft_eligibility(
    product: str,
    lender_type: str,
    borrower_type: str,
    monthly_income: float,
    existing_monthly_emis: float = 0.0,
    se_method: str = "ITR",
    property_value: float | None = None,
    requested_tenure_yrs: int | None = None,
    custom_roi_pct: float | None = None,
    pdf_path: str | None = None,
) -> dict:
    """Soft eligibility calculation driven directly by the quarterly Market Watch PDF."""
    prod_code = _to_pdf_product_code(product)
    ctx = get_calculator_benchmark_context(
        product=prod_code,
        lender_type=lender_type,
        borrower_type=borrower_type,
        monthly_income=monthly_income,
        se_method=se_method,
        property_value=property_value,
        pdf_path=pdf_path,
    )

    roi_pct = _to_decimal(custom_roi_pct) if custom_roi_pct is not None else _to_decimal(ctx["roi_pct"])
    tenure_yrs = (
        min(int(requested_tenure_yrs), int(ctx["max_tenure_yrs"]))
        if requested_tenure_yrs
        else int(ctx["max_tenure_yrs"])
    )
    tenure_months = tenure_yrs * 12
    foir_pct = _to_decimal(ctx["foir_pct"])

    max_allowed_emi = _to_decimal(monthly_income) * foir_pct
    net_emi_capacity = max(Decimal("0"), max_allowed_emi - max(Decimal("0"), _to_decimal(existing_monthly_emis)))
    foir_loan_cap = max_loan_from_emi(net_emi_capacity, roi_pct, tenure_months)

    if prod_code in ("HL", "LAP") and ctx["max_ltv_loan"] is not None:
        ltv_loan_cap = _q0(_to_decimal(ctx["max_ltv_loan"]))
        eligible_amount = min(foir_loan_cap, ltv_loan_cap)
        limiting_factor = "LTV Cap" if ltv_loan_cap < foir_loan_cap else "FOIR / EMI Capacity"
    else:
        ltv_loan_cap = None
        eligible_amount = foir_loan_cap
        limiting_factor = "FOIR / EMI Capacity"

    return {
        "mode": "Soft Eligibility",
        "benchmark_label": ctx["benchmark_label"],
        "repo_rate_pct": ctx["repo_rate_pct"],
        "roi_pct": float(_q2(roi_pct)),
        "foir_pct": float(foir_pct),
        "ltv_pct": float(ctx["ltv_pct"]),
        "tenure_yrs": tenure_yrs,
        "net_emi_capacity": float(_q2(net_emi_capacity)),
        "foir_loan_cap": float(foir_loan_cap),
        "ltv_loan_cap": float(ltv_loan_cap) if ltv_loan_cap is not None else None,
        "eligible_loan_amount": float(eligible_amount),
        "estimated_emi": float(emi_from_principal(eligible_amount, roi_pct, tenure_months)),
        "limiting_factor": limiting_factor,
    }