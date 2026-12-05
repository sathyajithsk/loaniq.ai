import logging
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
import streamlit as st



def format_inr_int(amount) -> str:
    """Indian digit grouping: 1234567 -> ₹12,34,567 (self-contained so this module needs no other loaniq file)."""
    try:
        n = int(_q0(Decimal(str(amount))))
    except Exception:
        return "₹0"
    sign = "-" if n < 0 else ""
    s_ = str(abs(n))
    if len(s_) > 3:
        head, tail = s_[:-3], s_[-3:]
        parts = []
        while len(head) > 2:
            parts.append(head[-2:]); head = head[:-2]
        if head:
            parts.append(head)
        s_ = ",".join(reversed(parts)) + "," + tail
    return f"{sign}₹{s_}"

from st_compat import stretch

log = logging.getLogger("loaniq.hard")
HARD_UPLIFT_CAP_X = Decimal("1.5")   # un-verified answers may lift the soft estimate by at most 50%

from eligibility_calculator import (
    calculate_loaniq_eligibility,
    emi_from_principal,
)
from pdf_market_watch_engine import load_pdf_market_watch


def _q0(val: Decimal) -> Decimal:
    return val.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def format_inr(amount: Any) -> str:
    """FIX: Indian digit grouping (12,34,567). The old version printed 1,234,567."""
    return "—" if amount is None else format_inr_int(amount)


def compute_ple(rate_pa: Decimal, tenure_years: int) -> Decimal:
    """Per Lakh EMI (PLE) for ₹1,00,000 principal."""
    months = max(1, int(tenure_years) * 12)
    if rate_pa <= Decimal("0"):
        return _q2(Decimal("100000") / Decimal(months))
    monthly_rate = rate_pa / Decimal("1200")
    factor = (Decimal("1") + monthly_rate) ** months
    ple = Decimal("100000") * (monthly_rate * factor) / (factor - Decimal("1"))
    return _q2(ple)


def normalize_hard_track(product: str, employment_type: str) -> str:
    p = (product or "").strip().lower()
    e = (employment_type or "").strip().lower()
    is_lap = p in ("lap", "loan against property")
    is_se = e in ("business", "self-employed", "self employed")
    if not is_lap and not is_se:
        return "HL_SALARIED"
    if not is_lap and is_se:
        return "HL_SELF_EMPLOYED"
    if is_lap and not is_se:
        return "LAP_SALARIED"
    return "LAP_SELF_EMPLOYED"


# -------------------------------------------------------------------------
# 4-TRACK HARD ELIGIBILITY CHECKLIST SPECIFICATIONS
# Each item has:
#   id, question, opt1 (positive/standard), opt2 (risk/exception),
#   weight (points out of 100), critical_blocker (bool), fields (optional inputs)
# -------------------------------------------------------------------------

HARD_CHECKLIST_SPECS: dict[str, dict[str, Any]] = {
    "HL_SALARIED": {
        "title": "Home Loan — Salaried (HL + SALARIED)",
        "product_label": "Home Loan",
        "employment_label": "Salaried",
        "items": [
            {
                "id": "hl_sal_1_bureau",
                "question": "1. Past settlement, write-off, or bureau default?",
                "opt1": "Clean / Minor Delay",
                "opt2": "Settlement / Write-off",
                "weight": 15,
                "critical_blocker": True,
                "fields": [
                    {"key": "cibil_score", "label": "Optional: CIBIL Score (300–900)", "type": "int", "min": 0, "max": 900, "step": 1, "default": 0},
                ],
            },
            {
                "id": "hl_sal_2_employer",
                "question": "2. Employer category & work vintage?",
                "opt1": "Govt/PSU or MNC/Listed",
                "opt2": "Pvt Ltd / Firm / Cash",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "work_experience_yrs", "label": "Optional: Work Experience (Yrs)", "type": "int", "min": 0, "max": 45, "step": 1, "default": 0},
                ],
            },
            {
                "id": "hl_sal_3_pf_bank",
                "question": "3. Is PF deducted & salary credited to bank?",
                "opt1": "Yes (Bank + PF)",
                "opt2": "No (Non-PF / Cash)",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "salary_mode", "label": "Optional: Salary Mode", "type": "select", "options": ["Bank", "Cash"], "default": "Bank"},
                ],
            },
            {
                "id": "hl_sal_4_tax",
                "question": "4. Any Income Tax / TDS or Professional Tax?",
                "opt1": "Yes (TDS / PT Deducted)",
                "opt2": "No / Minimal Tax",
                "weight": 8,
                "critical_blocker": False,
                "fields": [
                    {"key": "annual_tds_inr", "label": "Optional: Annual TDS (₹)", "type": "int", "min": 0, "max": 50000000, "step": 1000, "default": 0},
                    {"key": "prof_tax_monthly_inr", "label": "Optional: Prof. Tax Monthly (₹)", "type": "int", "min": 0, "max": 10000, "step": 50, "default": 0},
                ],
            },
            {
                "id": "hl_sal_5_extra_inc",
                "question": "5. Any bonus, variable pay, rent, or other income?",
                "opt1": "Yes (Bonus/Rent/Other)",
                "opt2": "No Extra Income",
                "weight": 8,
                "critical_blocker": False,
                "fields": [
                    {"key": "monthly_extra_income_inr", "label": "Optional: Monthly Extra Income (₹)", "type": "int", "min": 0, "max": 5000000, "step": 1000, "default": 0},
                ],
            },
            {
                "id": "hl_sal_6_emi_track",
                "question": "6. Any missed EMIs or loan closing in <12 months?",
                "opt1": "EMI Closing <12m / None",
                "opt2": "Missed EMI Added",
                "weight": 12,
                "critical_blocker": False,
                "fields": [
                    {"key": "missed_emi_inr", "label": "Optional: Missed EMI Amount (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                    {"key": "closing_12m_emi_inr", "label": "Optional: Closing <12m EMI (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                ],
            },
            {
                "id": "hl_sal_7_cc_pos",
                "question": "7. Credit card dues > 150% of monthly income?",
                "opt1": "Below 150% (Safe)",
                "opt2": "Above 150% (High POS)",
                "weight": 9,
                "critical_blocker": False,
                "fields": [
                    {"key": "cc_total_pos_inr", "label": "Optional: Credit Card Total POS (₹)", "type": "int", "min": 0, "max": 50000000, "step": 1000, "default": 0},
                ],
            },
            {
                "id": "hl_sal_8_sip",
                "question": "8. Investing monthly in SIP, RD, PPF, or MF?",
                "opt1": "Yes (Regular SIP/RD)",
                "opt2": "No Monthly SIP/RD",
                "weight": 6,
                "critical_blocker": False,
                "fields": [
                    {"key": "monthly_sip_rd_inr", "label": "Optional: Monthly SIP/RD (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                ],
            },
            {
                "id": "hl_sal_9_coapp",
                "question": "9. Co-applicant & property co-owners aligned?",
                "opt1": "Yes (Aligned / Spouse)",
                "opt2": "Need Co-App / Owner >60y",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "coapp_income_inr", "label": "Optional: Co-Applicant Income (₹/mo)", "type": "int", "min": 0, "max": 5000000, "step": 1000, "default": 0},
                    {"key": "property_owner_age", "label": "Optional: Property Owner Age", "type": "int", "min": 0, "max": 95, "step": 1, "default": 0},
                ],
            },
            {
                "id": "hl_sal_10_property",
                "question": "10. Property finalized with clear title & NA land?",
                "opt1": "Yes (Ready / Clear Title)",
                "opt2": "Searching / Pending Check",
                "weight": 12,
                "critical_blocker": False,
                "fields": [
                    {"key": "property_rv_inr", "label": "Optional: Property RV (₹)", "type": "int", "min": 0, "max": 500000000, "step": 50000, "default": 0},
                    {"key": "property_dv_inr", "label": "Optional: Property DV (₹)", "type": "int", "min": 0, "max": 500000000, "step": 50000, "default": 0},
                    {"key": "area_sqft", "label": "Optional: Area (Sq.Ft)", "type": "int", "min": 0, "max": 1000000, "step": 50, "default": 0},
                ],
            },
        ],
    },
    "HL_SELF_EMPLOYED": {
        "title": "Home Loan — Self-Employed (HL + SELF_EMPLOYED)",
        "product_label": "Home Loan",
        "employment_label": "Self-Employed",
        "items": [
            {
                "id": "hl_se_1_bureau",
                "question": "1. Past settlement, write-off, or bureau default?",
                "opt1": "Clean / Minor Delay",
                "opt2": "Settlement / Write-off",
                "weight": 14,
                "critical_blocker": True,
                "fields": [
                    {"key": "cibil_score", "label": "Optional: CIBIL Score (300–900)", "type": "int", "min": 0, "max": 900, "step": 1, "default": 0},
                ],
            },
            {
                "id": "hl_se_2_vintage",
                "question": "2. Business vintage ≥ 2 yrs (or ≥ 3 yrs for >35L)?",
                "opt1": "3+ Years Vintage",
                "opt2": "2 Years / Under 2 Years",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "business_vintage_yrs", "label": "Optional: Business Vintage (Yrs)", "type": "int", "min": 0, "max": 60, "step": 1, "default": 0},
                ],
            },
            {
                "id": "hl_se_3_income_track",
                "question": "3. Primary income proof track?",
                "opt1": "ITR / Cash Profit / GST",
                "opt2": "ABB / Assessed Cash Flow",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "pat_inr", "label": "Optional: Annual PAT (₹)", "type": "int", "min": 0, "max": 500000000, "step": 10000, "default": 0},
                    {"key": "depreciation_inr", "label": "Optional: Depreciation Add-back (₹)", "type": "int", "min": 0, "max": 100000000, "step": 5000, "default": 0},
                    {"key": "interest_addback_inr", "label": "Optional: Interest Add-back (₹)", "type": "int", "min": 0, "max": 100000000, "step": 5000, "default": 0},
                ],
            },
            {
                "id": "hl_se_4_yoy",
                "question": "4. Did business profit drop >30% last year?",
                "opt1": "Stable / Growth (≤150% cap)",
                "opt2": "Drop > 30% (Red Flag)",
                "weight": 12,
                "critical_blocker": False,
                "fields": [
                    {"key": "yoy_change_pct", "label": "Optional: YoY Profit Change (%)", "type": "int", "min": -100, "max": 500, "step": 1, "default": 0},
                ],
            },
            {
                "id": "hl_se_5_tax_other",
                "question": "5. TDS/tax paid or rental/other verified income?",
                "opt1": "Yes (Verified Tax/Other)",
                "opt2": "No / One-Time Only",
                "weight": 8,
                "critical_blocker": False,
                "fields": [
                    {"key": "annual_tds_inr", "label": "Optional: Annual TDS (₹)", "type": "int", "min": 0, "max": 50000000, "step": 1000, "default": 0},
                    {"key": "monthly_other_income_inr", "label": "Optional: Monthly Other Income (₹)", "type": "int", "min": 0, "max": 5000000, "step": 1000, "default": 0},
                ],
            },
            {
                "id": "hl_se_6_banking",
                "question": "6. Cheque bounces ≤3% (≤1% ABB) & healthy ABB?",
                "opt1": "Clean Banking / High ABB",
                "opt2": "Bounces >3% or Low ABB",
                "weight": 12,
                "critical_blocker": False,
                "fields": [
                    {"key": "abb_6m_inr", "label": "Optional: 6M ABB (₹)", "type": "int", "min": 0, "max": 500000000, "step": 5000, "default": 0},
                    {"key": "bounce_pct", "label": "Optional: Bounce %", "type": "float", "min": 0.0, "max": 100.0, "step": 0.1, "default": 0.0},
                ],
            },
            {
                "id": "hl_se_7_emi_track",
                "question": "7. Any missed EMIs or loan closing in <12 months?",
                "opt1": "EMI Closing <12m / None",
                "opt2": "Missed EMI Added",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "missed_emi_inr", "label": "Optional: Missed EMI Amount (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                    {"key": "closing_12m_emi_inr", "label": "Optional: Closing <12m EMI (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                ],
            },
            {
                "id": "hl_se_8_sip",
                "question": "8. Investing monthly in SIP, RD, PPF, or MF?",
                "opt1": "Yes (Regular SIP/RD)",
                "opt2": "No Monthly SIP/RD",
                "weight": 6,
                "critical_blocker": False,
                "fields": [
                    {"key": "monthly_sip_rd_inr", "label": "Optional: Monthly SIP/RD (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                ],
            },
            {
                "id": "hl_se_9_coapp",
                "question": "9. All co-owners & ≥51% partners/directors on loan?",
                "opt1": "Yes (Aligned / Family)",
                "opt2": "Need Co-App / >51% Check",
                "weight": 8,
                "critical_blocker": False,
                "fields": [
                    {"key": "coapp_income_inr", "label": "Optional: Co-Applicant Income (₹/mo)", "type": "int", "min": 0, "max": 5000000, "step": 1000, "default": 0},
                    {"key": "property_owner_age", "label": "Optional: Property Owner Age", "type": "int", "min": 0, "max": 95, "step": 1, "default": 0},
                ],
            },
            {
                "id": "hl_se_10_property",
                "question": "10. Property clear/NA & within RV/DV LTV & FOIR+LTV?",
                "opt1": "Yes (Clean & Within Cap)",
                "opt2": "Searching / High LTV",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "property_rv_inr", "label": "Optional: Property RV (₹)", "type": "int", "min": 0, "max": 500000000, "step": 50000, "default": 0},
                    {"key": "property_dv_inr", "label": "Optional: Property DV (₹)", "type": "int", "min": 0, "max": 500000000, "step": 50000, "default": 0},
                    {"key": "area_sqft", "label": "Optional: Area (Sq.Ft)", "type": "int", "min": 0, "max": 1000000, "step": 50, "default": 0},
                ],
            },
        ],
    },
    "LAP_SALARIED": {
        "title": "LAP — Salaried (LAP + SALARIED)",
        "product_label": "Loan Against Property",
        "employment_label": "Salaried",
        "items": [
            {
                "id": "lap_sal_1_bureau",
                "question": "1. Past settlement, write-off, or bureau default?",
                "opt1": "Clean / Minor Delay",
                "opt2": "Settlement / Write-off",
                "weight": 15,
                "critical_blocker": True,
                "fields": [
                    {"key": "cibil_score", "label": "Optional: CIBIL Score (300–900)", "type": "int", "min": 0, "max": 900, "step": 1, "default": 0},
                ],
            },
            {
                "id": "lap_sal_2_end_use",
                "question": "2. Permitted LAP end-use & tenor within 3–20 yrs?",
                "opt1": "Permitted Use (Exp/BT/etc)",
                "opt2": "Speculative / Unclear Use",
                "weight": 12,
                "critical_blocker": True,
                "fields": [
                    {"key": "lap_end_use", "label": "Optional: LAP End Use", "type": "text", "default": ""},
                    {"key": "desired_tenure_yrs", "label": "Optional: Desired Tenure (Yrs)", "type": "int", "min": 0, "max": 25, "step": 1, "default": 0},
                ],
            },
            {
                "id": "lap_sal_3_age_exp",
                "question": "3. Age 25–62 (70 Govt pension) & experience met?",
                "opt1": "Eligible Age & Exp",
                "opt2": "Age/Exp Near Limit",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "applicant_age", "label": "Optional: Applicant Age", "type": "int", "min": 0, "max": 80, "step": 1, "default": 0},
                    {"key": "work_experience_yrs", "label": "Optional: Work Experience (Yrs)", "type": "int", "min": 0, "max": 45, "step": 1, "default": 0},
                ],
            },
            {
                "id": "lap_sal_4_pf_tax",
                "question": "4. PF deducted, TDS/PT accounted & extra income?",
                "opt1": "Yes (PF / Verified Extra)",
                "opt2": "No PF / Tax Only",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "annual_tds_inr", "label": "Optional: Annual TDS (₹)", "type": "int", "min": 0, "max": 50000000, "step": 1000, "default": 0},
                    {"key": "prof_tax_monthly_inr", "label": "Optional: Prof. Tax Monthly (₹)", "type": "int", "min": 0, "max": 10000, "step": 50, "default": 0},
                    {"key": "monthly_extra_income_inr", "label": "Optional: Monthly Extra Income (₹)", "type": "int", "min": 0, "max": 5000000, "step": 1000, "default": 0},
                ],
            },
            {
                "id": "lap_sal_5_emi_pos",
                "question": "5. Missed EMIs, <12m closing EMIs, or card POS >150%?",
                "opt1": "Low / Closing <12m",
                "opt2": "Missed EMI / High Card POS",
                "weight": 12,
                "critical_blocker": False,
                "fields": [
                    {"key": "missed_emi_inr", "label": "Optional: Missed EMI (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                    {"key": "closing_12m_emi_inr", "label": "Optional: Closing <12m EMI (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                    {"key": "cc_total_pos_inr", "label": "Optional: Credit Card POS (₹)", "type": "int", "min": 0, "max": 50000000, "step": 1000, "default": 0},
                ],
            },
            {
                "id": "lap_sal_6_sip",
                "question": "6. Investing monthly in SIP, RD, PPF, or MF?",
                "opt1": "Yes (Regular SIP/RD)",
                "opt2": "No Monthly SIP/RD",
                "weight": 7,
                "critical_blocker": False,
                "fields": [
                    {"key": "monthly_sip_rd_inr", "label": "Optional: Monthly SIP/RD (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                ],
            },
            {
                "id": "lap_sal_7_coapp",
                "question": "7. Co-applicant & property co-owners aligned?",
                "opt1": "Yes (Aligned / Spouse)",
                "opt2": "Need Co-App / Owner >60y",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "coapp_income_inr", "label": "Optional: Co-Applicant Income (₹/mo)", "type": "int", "min": 0, "max": 5000000, "step": 1000, "default": 0},
                    {"key": "property_owner_age", "label": "Optional: Property Owner Age", "type": "int", "min": 0, "max": 95, "step": 1, "default": 0},
                ],
            },
            {
                "id": "lap_sal_8_collat_type",
                "question": "8. Ready collateral type (Vacant Comm not for Salaried)?",
                "opt1": "Residential / Comm / Plot",
                "opt2": "Industrial / Special / Other",
                "weight": 12,
                "critical_blocker": False,
                "fields": [
                    {"key": "lap_property_type", "label": "Optional: LAP Property Type", "type": "select", "options": ["Residential", "Commercial", "Plot", "Vacant Commercial", "Industrial", "Special"], "default": "Residential"},
                    {"key": "property_rv_inr", "label": "Optional: Property RV (₹)", "type": "int", "min": 0, "max": 500000000, "step": 50000, "default": 0},
                ],
            },
            {
                "id": "lap_sal_9_ready_title",
                "question": "9. Ready property (No under-const/auction), clear & NA?",
                "opt1": "Yes (Ready & Clear Title)",
                "opt2": "Under-Const / Issue",
                "weight": 12,
                "critical_blocker": True,
                "fields": [
                    {"key": "area_sqft", "label": "Optional: Area (Sq.Ft)", "type": "int", "min": 0, "max": 1000000, "step": 50, "default": 0},
                    {"key": "property_age_yrs", "label": "Optional: Property Age (Yrs)", "type": "int", "min": 0, "max": 80, "step": 1, "default": 0},
                ],
            },
        ],
    },
    "LAP_SELF_EMPLOYED": {
        "title": "LAP — Self-Employed (LAP + SELF_EMPLOYED)",
        "product_label": "Loan Against Property",
        "employment_label": "Self-Employed",
        "items": [
            {
                "id": "lap_se_1_bureau",
                "question": "1. Past settlement, write-off, or bureau default?",
                "opt1": "Clean / Minor Delay",
                "opt2": "Settlement / Write-off",
                "weight": 14,
                "critical_blocker": True,
                "fields": [
                    {"key": "cibil_score", "label": "Optional: CIBIL Score (300–900)", "type": "int", "min": 0, "max": 900, "step": 1, "default": 0},
                ],
            },
            {
                "id": "lap_se_2_end_use",
                "question": "2. Permitted LAP end-use (Cash-out >5Cr needs CA cert)?",
                "opt1": "Permitted Use (Exp/BT/etc)",
                "opt2": "Speculative / Unclear Use",
                "weight": 10,
                "critical_blocker": True,
                "fields": [
                    {"key": "lap_end_use", "label": "Optional: LAP End Use", "type": "text", "default": ""},
                    {"key": "requested_loan_inr", "label": "Optional: Requested Loan (₹)", "type": "int", "min": 0, "max": 500000000, "step": 100000, "default": 0},
                ],
            },
            {
                "id": "lap_se_3_age_vintage",
                "question": "3. Age 25–70 & ≥3 yrs in same business/location?",
                "opt1": "Yes (≥3 Yrs Same Bus)",
                "opt2": "<3 Yrs / Clubbed Co-App",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "applicant_age", "label": "Optional: Applicant Age", "type": "int", "min": 0, "max": 85, "step": 1, "default": 0},
                    {"key": "business_vintage_yrs", "label": "Optional: Business Vintage (Yrs)", "type": "int", "min": 0, "max": 60, "step": 1, "default": 0},
                ],
            },
            {
                "id": "lap_se_4_profit",
                "question": "4. ITR/GST/ABB income & no >30% YoY profit drop?",
                "opt1": "Strong / Stable Profit",
                "opt2": "Drop >30% or Low Income",
                "weight": 12,
                "critical_blocker": False,
                "fields": [
                    {"key": "pat_inr", "label": "Optional: Annual PAT (₹)", "type": "int", "min": 0, "max": 500000000, "step": 10000, "default": 0},
                    {"key": "abb_6m_inr", "label": "Optional: 6M ABB (₹)", "type": "int", "min": 0, "max": 500000000, "step": 5000, "default": 0},
                    {"key": "yoy_change_pct", "label": "Optional: YoY Profit Change (%)", "type": "int", "min": -100, "max": 500, "step": 1, "default": 0},
                ],
            },
            {
                "id": "lap_se_5_banking",
                "question": "5. TDS accounted, bounces ≤3% (≤1% ABB) & good ABB?",
                "opt1": "Clean Banking & Tax",
                "opt2": "Bounces >3% or Low ABB",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "annual_tds_inr", "label": "Optional: Annual TDS (₹)", "type": "int", "min": 0, "max": 50000000, "step": 1000, "default": 0},
                    {"key": "bounce_pct", "label": "Optional: Bounce %", "type": "float", "min": 0.0, "max": 100.0, "step": 0.1, "default": 0.0},
                ],
            },
            {
                "id": "lap_se_6_emi_track",
                "question": "6. Any missed EMIs or loan closing in <12 months?",
                "opt1": "EMI Closing <12m / None",
                "opt2": "Missed EMI Added",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "missed_emi_inr", "label": "Optional: Missed EMI (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                    {"key": "closing_12m_emi_inr", "label": "Optional: Closing <12m EMI (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                ],
            },
            {
                "id": "lap_se_7_sip",
                "question": "7. Investing monthly in SIP, RD, PPF, or MF?",
                "opt1": "Yes (Regular SIP/RD)",
                "opt2": "No Monthly SIP/RD",
                "weight": 6,
                "critical_blocker": False,
                "fields": [
                    {"key": "monthly_sip_rd_inr", "label": "Optional: Monthly SIP/RD (₹)", "type": "int", "min": 0, "max": 5000000, "step": 500, "default": 0},
                ],
            },
            {
                "id": "lap_se_8_coapp",
                "question": "8. All co-owners, woman co-app (SBL) & ≥51% stake?",
                "opt1": "Yes (Compliant Structure)",
                "opt2": "Need Co-App / >51% Check",
                "weight": 8,
                "critical_blocker": False,
                "fields": [
                    {"key": "coapp_income_inr", "label": "Optional: Co-Applicant Income (₹/mo)", "type": "int", "min": 0, "max": 5000000, "step": 1000, "default": 0},
                    {"key": "property_owner_age", "label": "Optional: Property Owner Age", "type": "int", "min": 0, "max": 95, "step": 1, "default": 0},
                ],
            },
            {
                "id": "lap_se_9_collat_type",
                "question": "9. Collateral type & RV LTV (incl. Vacant Comm)?",
                "opt1": "Resi / Comm / Industrial",
                "opt2": "Plot / Special / Other",
                "weight": 10,
                "critical_blocker": False,
                "fields": [
                    {"key": "lap_property_type", "label": "Optional: LAP Property Type", "type": "select", "options": ["Residential", "Commercial", "Industrial", "Vacant Commercial", "Plot", "Special"], "default": "Residential"},
                    {"key": "property_rv_inr", "label": "Optional: Property RV (₹)", "type": "int", "min": 0, "max": 500000000, "step": 50000, "default": 0},
                ],
            },
            {
                "id": "lap_se_10_ready_title",
                "question": "10. Ready property (No under-const/auction), clear & NA?",
                "opt1": "Yes (Ready & Clear Title)",
                "opt2": "Under-Const / Issue",
                "weight": 10,
                "critical_blocker": True,
                "fields": [
                    {"key": "area_sqft", "label": "Optional: Area (Sq.Ft)", "type": "int", "min": 0, "max": 1000000, "step": 50, "default": 0},
                    {"key": "property_age_yrs", "label": "Optional: Property Age (Yrs)", "type": "int", "min": 0, "max": 80, "step": 1, "default": 0},
                ],
            },
        ],
    },
}


def _resolve_pdf_ltv_cap(
    track_key: str,
    rv_val: Decimal,
    dv_val: Decimal,
) -> Decimal | None:
    """
    Computes LTV cap aligned to the PDF benchmark:
      - HL: RBI slabs (90% up to ₹30L, 80% ₹30L-₹75L, 75% above ₹75L) on property valuation
      - LAP: Market norm 60%-70% (65% base, up to 70% for prime/commercial)
    """
    valid_vals = [v for v in (rv_val, dv_val) if v > Decimal("0")]
    if not valid_vals:
        return None
    min_prop_val = min(valid_vals)

    if "HL_" in track_key:
        if min_prop_val <= Decimal("3000000"):
            ltv_ratio = Decimal("0.90")
        elif min_prop_val <= Decimal("7500000"):
            ltv_ratio = Decimal("0.80")
        else:
            ltv_ratio = Decimal("0.75")
    else:
        ltv_ratio = Decimal("0.65")

    return _q0(min_prop_val * ltv_ratio)


def evaluate_hard_eligibility(
    track_key: str,
    responses: dict[str, dict[str, Any]],
    soft_result: dict[str, Any],
    pdf_path: str | None = None,
) -> dict[str, Any]:
    """Evaluates the two-dot checklist answers + optional exact values into Hard Eligibility using the quarterly PDF."""
    spec = HARD_CHECKLIST_SPECS[track_key]
    items = spec["items"]
    mw = load_pdf_market_watch(pdf_path)

    earned_weight = 0
    total_weight = sum(int(it["weight"]) for it in items)
    red_flags: list[str] = []
    blockers: list[str] = []
    passed_items: list[str] = []

    flat_vals: dict[str, Any] = {}
    for item in items:
        item_id = item["id"]
        entry = responses.get(item_id, {})
        choice = entry.get("choice")          # FIX: no answer is no longer treated as the favourable option
        shown = choice if choice else "Not answered"
        vals = entry.get("values", {})
        flat_vals.update(vals)

        if choice == item["opt1"]:
            earned_weight += int(item["weight"])
            passed_items.append(item["question"])
        else:
            if item.get("critical_blocker"):
                blockers.append(f"{item['question']} → Selected '{shown}'")
            else:
                red_flags.append(f"{item['question']} → Selected '{shown}'")

    cibil = int(flat_vals.get("cibil_score") or 0)
    if 0 < cibil < 650:
        blockers.append(f"CIBIL score {cibil} is below minimum 650 underwriting floor.")
    elif 650 <= cibil < 700:
        red_flags.append(f"CIBIL score {cibil} is near-prime (650–699); pricing/LTV haircut may apply.")

    yoy_pct = int(flat_vals.get("yoy_change_pct") or 0)
    if yoy_pct < -30:
        red_flags.append(f"YoY profit drop of {abs(yoy_pct)}% exceeds 30% policy threshold.")

    bounce_pct = float(flat_vals.get("bounce_pct") or 0.0)
    if bounce_pct > 3.0:
        red_flags.append(f"Cheque/ECS bounce rate ({bounce_pct:.1f}%) exceeds 3% policy cap.")

    req_loan = Decimal(str(int(flat_vals.get("requested_loan_inr") or 0)))
    if track_key == "LAP_SELF_EMPLOYED" and req_loan > Decimal("50000000"):
        red_flags.append("Cash-out LAP > ₹5 Cr requires CA end-use certification.")

    notes: list[str] = []
    base_monthly_inc = Decimal(str(soft_result.get("monthly_income", 0)))
    soft_income = base_monthly_inc
    base_existing_emi = Decimal(str(soft_result.get("existing_emi", 0)))
    age_val = int(flat_vals.get("applicant_age") or soft_result.get("age") or 0)
    if age_val <= 0:
        blockers.append("Applicant age is missing.")        # FIX: used to silently assume age 33
        age_val = 33

    pat_annual = Decimal(str(int(flat_vals.get("pat_inr") or 0)))
    dep_annual = Decimal(str(int(flat_vals.get("depreciation_inr") or 0)))
    int_annual = Decimal(str(int(flat_vals.get("interest_addback_inr") or 0)))
    if pat_annual > Decimal("0"):
        refined = _q0((pat_annual + dep_annual + int_annual) / Decimal("12"))
        if soft_income > 0 and refined > soft_income * Decimal("1.5"):
            notes.append("Declared profit gives much more income than the soft estimate; counted at 1.5x until documents are verified.")
            refined = _q0(soft_income * Decimal("1.5"))
        base_monthly_inc = max(base_monthly_inc, refined)

    extra_m = Decimal(str(int(flat_vals.get("monthly_extra_income_inr") or 0)))
    other_m = Decimal(str(int(flat_vals.get("monthly_other_income_inr") or 0)))
    coapp_m = Decimal(str(int(flat_vals.get("coapp_income_inr") or 0)))
    prof_tax_m = Decimal(str(int(flat_vals.get("prof_tax_monthly_inr") or 0)))
    cap_extra = _q0(soft_income * Decimal("0.5"))
    if soft_income > 0 and (extra_m > cap_extra or other_m > cap_extra or coapp_m > soft_income):
        notes.append("Extra / other / co-applicant income was limited (50% / 50% / 100% of the soft income) until documents are verified.")
    extra_m, other_m = min(extra_m, cap_extra), min(other_m, cap_extra)
    coapp_m = min(coapp_m, soft_income) if soft_income > 0 else Decimal("0")

    qualifying_income = _q0(
        base_monthly_inc
        + (Decimal("0.50") * extra_m)
        + (Decimal("0.50") * other_m)
        + (Decimal("0.75") * coapp_m)
        - prof_tax_m
    )
    qualifying_income = max(Decimal("0"), qualifying_income)

    missed_emi = Decimal(str(int(flat_vals.get("missed_emi_inr") or 0)))
    closing_12m_emi = Decimal(str(int(flat_vals.get("closing_12m_emi_inr") or 0)))
    soft_closing = Decimal(str(soft_result.get("closing_emi_total", 0) or 0))
    if closing_12m_emi > soft_closing:
        notes.append("EMIs ending within 12 months were limited to what you declared in the soft form.")
        closing_12m_emi = soft_closing
    cc_pos = Decimal(str(int(flat_vals.get("cc_total_pos_inr") or 0)))
    # FIX: 5% of card dues is counted here ONCE. It used to be counted again inside calculate_loaniq_eligibility (double count).
    cc_obligation = _q0(cc_pos * Decimal("0.05"))

    net_obligations = max(Decimal("0"), base_existing_emi - closing_12m_emi) + missed_emi + cc_obligation

    rv_val = Decimal(str(int(flat_vals.get("property_rv_inr") or 0)))
    dv_val = Decimal(str(int(flat_vals.get("property_dv_inr") or 0)))
    collateral_cap = _resolve_pdf_ltv_cap(track_key, rv_val, dv_val)
    prop_vals = [v for v in (rv_val, dv_val) if v > Decimal("0")]
    prop_val = min(prop_vals) if prop_vals else None
    if prop_val is None:                                     # FIX: no property value used to mean "no LTV cap at all"
        blockers.append("Property valuation (RV or DV) is required for a secured loan.")

    desired_ten = int(flat_vals.get("desired_tenure_yrs") or 0)
    prod_for_matrix = spec["product_label"]
    emp_for_matrix = "Business" if "SELF_EMPLOYED" in track_key else "Salaried"
    ret_age_cap = 70 if "SELF_EMPLOYED" in track_key else 60

    eval_out = calculate_loaniq_eligibility(
        product=prod_for_matrix,
        employment_type=emp_for_matrix,
        age_years=age_val,
        retirement_age=ret_age_cap,
        net_monthly_income=qualifying_income,
        existing_monthly_emis=net_obligations,
        credit_card_outstanding=Decimal("0"),          # FIX: already included in net_obligations above
        requested_tenure_years=desired_ten if desired_ten > 0 else None,
        collateral_value=prop_val,                     # FIX: pass the PROPERTY VALUE. Passing the cap applied the LTV twice
        se_method="Banking" if "SELF_EMPLOYED" in track_key else "ITR",
        pdf_path=pdf_path,
    )

    bank_loan = _q0(Decimal(str(eval_out["banks"]["final_eligible_loan"])))
    nbfc_loan = _q0(Decimal(str(eval_out["nbfcs"]["final_eligible_loan"])))
    raw_hard_loan = max(bank_loan, nbfc_loan)
    if collateral_cap is not None and collateral_cap > Decimal("0"):
        raw_hard_loan = min(raw_hard_loan, collateral_cap)
    soft_loan = Decimal(str(soft_result.get("eligible_loan", 0) or 0))
    if soft_result.get("blockers"):
        blockers.append("Soft screening already flagged: " + str(soft_result["blockers"][0]))
    elif soft_loan > 0 and raw_hard_loan > soft_loan * HARD_UPLIFT_CAP_X:
        notes.append(f"Amount limited to {HARD_UPLIFT_CAP_X}x the soft estimate until documents are verified.")
        raw_hard_loan = _q0(soft_loan * HARD_UPLIFT_CAP_X)

    score_pct = int(round((earned_weight / max(1, total_weight)) * 100))
    if blockers:
        final_hard_loan = Decimal("0")
        sanction_status = "Hard Underwriting Hold (Blocker Flagged)"
    elif len(red_flags) >= 3:
        final_hard_loan = _q0(raw_hard_loan * Decimal("0.80"))
        sanction_status = "Conditional Sanction (20% Risk Haircut)"
    elif red_flags:
        final_hard_loan = _q0(raw_hard_loan * Decimal("0.90"))
        sanction_status = "Conditional Sanction (10% Risk Haircut)"
    else:
        final_hard_loan = raw_hard_loan
        sanction_status = "Hard Eligibility Approved"

    final_hard_loan = Decimal((int(final_hard_loan) // 10000) * 10000)      # no false precision
    tenure_yrs = int(eval_out["effective_tenure_years"])
    tenure_mos = int(eval_out["tenure_months"])
    avg_rate = (
        Decimal(str(eval_out["banks"]["rate_pa"])) + Decimal(str(eval_out["nbfcs"]["rate_pa"]))
    ) / Decimal("2")
    ple = compute_ple(avg_rate, max(1, tenure_yrs))
    indicative_emi = (
        _q0(emi_from_principal(final_hard_loan, avg_rate, tenure_mos))
        if (final_hard_loan > 0 and tenure_mos > 0)
        else Decimal("0")
    )

    return {
        "track_key": track_key,
        "track_title": spec["title"],
        "product": prod_for_matrix,
        "employment_type": emp_for_matrix,
        "benchmark_label": mw["benchmark_label"],
        "repo_rate_pct": mw["repo_rate_pct"],
        "score_pct": score_pct,
        "sanction_status": sanction_status,
        "qualifying_income": qualifying_income,
        "net_obligations": net_obligations,
        "collateral_cap": collateral_cap,
        "banks_loan": bank_loan,
        "nbfcs_loan": nbfc_loan,
        "approved_max_loan": final_hard_loan,
        "tenure_years": tenure_yrs,
        "tenure_months": tenure_mos,
        "rate_pa": _q2(avg_rate),
        "ple": ple,
        "indicative_emi": indicative_emi,
        "blockers": blockers,
        "red_flags": red_flags,
        "notes": notes,
        "passed_count": len(passed_items),
        "total_items": len(items),
        "checklist_responses": responses,
        "lender_rows": eval_out.get("lender_rows", []),
    }


def render_hard_eligibility_section(
    soft_completed: bool,
    soft_result: dict[str, Any] | None,
    pdf_path: str | None = None,
) -> dict[str, Any] | None:
    """
    Renders the gated Hard Eligibility checklist form in Streamlit.
    Returns the evaluated hard_result dict when submitted, otherwise None.
    """
    if not soft_completed or not soft_result:
        st.warning("Hard Eligibility is locked until Soft Eligibility is completed.")
        if st.button("← Go to Soft Eligibility First", type="primary", **stretch(st.button)):
            st.session_state["active_tab"] = "finance_iq"
            st.rerun()
        return None

    prod = soft_result.get("product") or soft_result.get("product_key") or "Home Loan"
    emp = soft_result.get("employment_type") or "Salaried"
    track_key = normalize_hard_track(prod, emp)
    spec = HARD_CHECKLIST_SPECS[track_key]
    mw = load_pdf_market_watch(pdf_path)

    st.markdown(f"### Hard Eligibility Checklist — {spec['title']}")
    st.caption("Answer every question. These are your own statements; the final result still needs document verification.")
    st.caption(
        f"Benchmark: **{mw['benchmark_label']}** (Repo: **{mw['repo_rate_pct']:.2f}%**) | "
        f"Applicant: **{soft_result.get('applicant_name', 'Borrower')}** | "
        f"Soft Estimate: **{format_inr(soft_result.get('max_loan') or soft_result.get('eligible_loan'))}**"
    )

    if "hard_checklist_state" not in st.session_state:
        st.session_state["hard_checklist_state"] = {}

    responses: dict[str, dict[str, Any]] = {}

    for item in spec["items"]:
        item_id = item["id"]
        saved_item = st.session_state["hard_checklist_state"].get(item_id, {})

        with st.container(border=True):
            st.markdown(f"**{item['question']}**")
            options = [item["opt1"], item["opt2"]]
            saved_choice = saved_item.get("choice")
            default_idx = options.index(saved_choice) if saved_choice in options else None   # FIX: nothing pre-selected

            chosen = st.radio(
                label=item["question"],
                options=options,
                index=default_idx,
                horizontal=True,
                label_visibility="collapsed",
                key=f"radio_{item_id}",
            )

            fields = item.get("fields", [])
            field_values: dict[str, Any] = {}
            if fields:
                f_cols = st.columns(len(fields))
                for idx, f_meta in enumerate(fields):
                    f_key = f_meta["key"]
                    widget_key = f"opt_{item_id}_{f_key}"
                    prev_val = saved_item.get("values", {}).get(f_key, f_meta["default"])

                    with f_cols[idx]:
                        if f_meta["type"] == "int":
                            field_values[f_key] = int(
                                st.number_input(
                                    f_meta["label"],
                                    min_value=int(f_meta["min"]),
                                    max_value=int(f_meta["max"]),
                                    value=int(prev_val),
                                    step=int(f_meta["step"]),
                                    key=widget_key,
                                )
                            )
                        elif f_meta["type"] == "float":
                            field_values[f_key] = float(
                                st.number_input(
                                    f_meta["label"],
                                    min_value=float(f_meta["min"]),
                                    max_value=float(f_meta["max"]),
                                    value=float(prev_val),
                                    step=float(f_meta["step"]),
                                    key=widget_key,
                                )
                            )
                        elif f_meta["type"] == "select":
                            opts = f_meta["options"]
                            sel_idx = opts.index(prev_val) if prev_val in opts else 0
                            field_values[f_key] = st.selectbox(
                                f_meta["label"],
                                options=opts,
                                index=sel_idx,
                                key=widget_key,
                            )
                        else:
                            field_values[f_key] = st.text_input(
                                f_meta["label"],
                                value=str(prev_val),
                                key=widget_key,
                            )

            responses[item_id] = {"choice": chosen, "values": field_values}

    st.session_state["hard_checklist_state"] = responses

    st.markdown("<br/>", unsafe_allow_html=True)
    col_back, col_submit = st.columns(2)
    with col_back:
        if st.button("← Back to Soft Eligibility Result", **stretch(st.button)):
            st.session_state["active_tab"] = "soft_dashboard"        # FIX: "soft_result" is not a page, it left a blank screen
            st.rerun()

    with col_submit:
        if st.button("Evaluate Hard Eligibility & Generate Final Score →", type="primary", **stretch(st.button)):
            missing = [it["question"] for it in spec["items"] if responses.get(it["id"], {}).get("choice") is None]
            all_vals = {k: v for r in responses.values() for k, v in r.get("values", {}).items()}
            if missing:
                st.error(f"Please answer all questions first. Missing: {len(missing)} (for example: {missing[0]})")
                return None
            if not (all_vals.get("property_rv_inr") or all_vals.get("property_dv_inr")):
                st.error("Enter the property value (RV or DV) in the property question. A secured loan cannot be assessed without it.")
                return None
            try:
                hard_eval = evaluate_hard_eligibility(track_key=track_key, responses=responses, soft_result=soft_result, pdf_path=pdf_path)
            except Exception:
                log.exception("hard eligibility failed")
                st.error("We could not complete the hard-eligibility check right now. Please try again in a few minutes.")
                return None
            st.session_state["hard_result"] = hard_eval
            st.session_state["hard_result_data"] = hard_eval
            st.session_state["hard_completed"] = True
            return hard_eval

    return None