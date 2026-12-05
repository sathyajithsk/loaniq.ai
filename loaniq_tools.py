"""
loaniq_tools.py - pure-Python (no Streamlit) logic for the loaniq modules that were stubs:
Loan Calculators, Credit IQ, Doc IQ and Loan Profiler.

Everything here is deterministic and unit-tested (see tests/test_tools.py). The Streamlit pages in app.py only collect
inputs and show what these functions return, so the numbers can be checked without opening a browser.

Money maths uses Decimal; results are rounded half-up to whole rupees (EMI to 2 places inside the schedule).
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from typing import Any

D = Decimal
_MAX_MONTHS = 600  # 50 years - hard stop for any schedule loop


def _d(x: Any, default: str = "0") -> Decimal:
    try:
        v = D(str(x).strip()) if x not in (None, "") else D(default)
        return v if v.is_finite() else D(default)
    except (InvalidOperation, ValueError):
        return D(default)


def q0(x: Decimal) -> Decimal:
    return _d(x).quantize(D("1"), rounding=ROUND_HALF_UP)


def q2(x: Decimal) -> Decimal:
    return _d(x).quantize(D("0.01"), rounding=ROUND_HALF_UP)


def inr(x: Any) -> str:
    """Indian digit grouping: 1234567 -> ₹12,34,567. None -> 'Data is not available'."""
    if x is None:
        return "Data is not available"
    n = int(q0(_d(x)))
    sign = "-" if n < 0 else ""
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.append(head[-2:])
            head = head[:-2]
        if head:
            parts.append(head)
        s = ",".join(reversed(parts)) + "," + tail
    return f"{sign}₹{s}"


# ======================================================================================================
# 1. LOAN CALCULATORS
# ======================================================================================================
def emi(principal: Any, rate_pa: Any, months: int) -> Decimal:
    """Standard reducing-balance EMI, 2 decimals."""
    p, n = _d(principal), int(months or 0)
    if p <= 0 or n <= 0:
        return D("0.00")
    r = _d(rate_pa) / D(1200)
    if r <= 0:
        return q2(p / D(n))
    f = (D(1) + r) ** n
    return q2(p * r * f / (f - D(1)))


def max_loan_from_emi(emi_amt: Any, rate_pa: Any, months: int) -> Decimal:
    """Largest principal whose EMI is <= emi_amt (whole rupees, rounded down)."""
    e, n = _d(emi_amt), int(months or 0)
    if e <= 0 or n <= 0:
        return D(0)
    r = _d(rate_pa) / D(1200)
    if r <= 0:
        return (e * D(n)).to_integral_value(rounding="ROUND_DOWN")
    f = (D(1) + r) ** n
    return (e * (f - D(1)) / (r * f)).to_integral_value(rounding="ROUND_DOWN")


def schedule(principal: Any, rate_pa: Any, months: int, extra_monthly: Any = 0, lump_sum: Any = 0, lump_month: int = 0) -> dict:
    """Month-by-month schedule. extra_monthly is added to every EMI; lump_sum is paid once in lump_month.
    Returns rows, emi, total_interest, total_paid, months_taken."""
    p, n = _d(principal), min(int(months or 0), _MAX_MONTHS)
    base = emi(p, rate_pa, n)
    out = {"rows": [], "emi": base, "total_interest": D(0), "total_paid": D(0), "months_taken": 0}
    if p <= 0 or n <= 0:
        return out
    r = _d(rate_pa) / D(1200)
    extra, lump = max(D(0), _d(extra_monthly)), max(D(0), _d(lump_sum))
    bal, tot_i, tot_paid = p, D(0), D(0)
    for m in range(1, n + 1):
        interest = q2(bal * r)
        princ = base - interest + extra
        if m == int(lump_month or 0) and lump > 0:
            princ += lump
        if princ >= bal or m == n:
            princ = bal
        pay = q2(interest + princ)
        bal = q2(bal - princ)
        tot_i += interest
        tot_paid += pay
        out["rows"].append({"month": m, "payment": pay, "interest": interest, "principal": q2(princ), "balance": bal})
        if bal <= 0:
            break
    out.update(total_interest=q2(tot_i), total_paid=q2(tot_paid), months_taken=len(out["rows"]))
    return out


def prepayment_effect(principal: Any, rate_pa: Any, months: int, extra_monthly: Any = 0, lump_sum: Any = 0, lump_month: int = 1) -> dict:
    base = schedule(principal, rate_pa, months)
    new = schedule(principal, rate_pa, months, extra_monthly, lump_sum, lump_month)
    return {
        "base": base, "with_prepay": new,
        "months_saved": base["months_taken"] - new["months_taken"],
        "interest_saved": q0(base["total_interest"] - new["total_interest"]),
    }


def affordable_loan(monthly_income: Any, existing_emi: Any, foir_pct: Any, rate_pa: Any, years: int) -> dict:
    inc, ex = max(D(0), _d(monthly_income)), max(D(0), _d(existing_emi))
    foir = min(max(_d(foir_pct), D(0)), D(90))
    gross = q0(inc * foir / D(100))
    room = max(D(0), gross - ex)
    months = int(years) * 12
    loan = max_loan_from_emi(room, rate_pa, months)
    return {"foir_emi": gross, "emi_room": room, "max_loan": loan, "emi_at_max": q0(emi(loan, rate_pa, months)),
            "income_left": q0(max(D(0), inc - ex - emi(loan, rate_pa, months)))}


def refinance_compare(outstanding: Any, current_rate: Any, remaining_months: int, new_rate: Any, new_months: int | None = None,
                      fee_pct: Any = 0, other_costs: Any = 0) -> dict:
    """Balance-transfer maths: is switching worth the fee? Compares the interest you would still pay."""
    p, n = _d(outstanding), int(remaining_months or 0)
    n2 = int(new_months or n)
    e_now, e_new = emi(p, current_rate, n), emi(p, new_rate, n2)
    int_now = q0(e_now * n - p) if n > 0 else D(0)
    int_new = q0(e_new * n2 - p) if n2 > 0 else D(0)
    cost = q0(p * _d(fee_pct) / D(100) + _d(other_costs))
    net = int_now - int_new - cost
    monthly_gain = e_now - e_new
    breakeven = None
    if monthly_gain > 0 and cost > 0:
        breakeven = int((cost / monthly_gain).to_integral_value(rounding="ROUND_CEILING"))
    return {"emi_now": q0(e_now), "emi_new": q0(e_new), "interest_now": int_now, "interest_new": int_new, "switch_cost": cost,
            "net_saving": q0(net), "breakeven_months": breakeven, "worth_it": net > 0 and (breakeven is None or breakeven < min(n, n2))}


def compare_tenures(principal: Any, rate_pa: Any, years_list: list[int]) -> list[dict]:
    rows = []
    for y in years_list:
        e = emi(principal, rate_pa, y * 12)
        rows.append({"years": y, "emi": q0(e), "total_interest": q0(e * y * 12 - _d(principal)), "total_paid": q0(e * y * 12)})
    return rows


# ======================================================================================================
# 2. CREDIT IQ  (self-declared bureau health check - NOT a bureau pull)
# ======================================================================================================
def utilisation_pct(outstanding: Any, limit: Any) -> int | None:
    o, l = _d(outstanding), _d(limit)
    if l <= 0:
        return None
    return int(min(D(999), (o / l * 100).to_integral_value(rounding=ROUND_HALF_UP)))


# Bands follow how major lenders label the 300-900 scale (750+ Excellent, 700-749 Good, 650-699 Fair). Lenders differ a little,
# so the app always says "bands vary by lender". Each tuple: (low, high, name, colour, what it usually means for a loan).
CIBIL_BANDS = (
    (750, 900, "Excellent", "green", "Easiest approvals and the best interest rates."),
    (700, 749, "Good", "green", "Approved by most lenders; the sharpest rate may be a notch higher."),
    (650, 699, "Fair", "amber", "Approvals are selective; expect higher rates or a smaller loan."),
    (550, 649, "Needs work", "red", "High chance of rejection or heavy pricing. Fix the record first."),
    (300, 549, "Poor", "red", "Approval is unlikely until the credit record improves."),
)


def cibil_band(score: int) -> dict:
    """Band details for a 300-900 score (values outside are clamped)."""
    sc = int(max(300, min(900, int(score))))
    for lo, hi, name, colour, meaning in CIBIL_BANDS:
        if lo <= sc <= hi:
            return {"score": sc, "name": name, "colour": colour, "meaning": meaning, "low": lo, "high": hi,
                    "label": f"{name} ({lo}\u2013{hi})" if hi < 900 else f"{name} ({lo}+)"}
    return {"score": sc, "name": "Poor", "colour": "red", "meaning": CIBIL_BANDS[-1][4], "low": 300, "high": 549, "label": "Poor (300\u2013549)"}


def score_band(score: int) -> tuple[str, str]:
    """(band label, colour) - colour is one of green / amber / red."""
    b = cibil_band(score)
    return b["label"], b["colour"]


def estimate_cibil(util_pct: int | None = None, missed_12m: int = 0, overdue_now: bool = False, enquiries_6m: int = 0,
                   oldest_acct_years: int | None = None, written_off_or_settled: bool = False,
                   unsecured_loans_active: int = 0, has_secured_loan: bool = False, has_any_credit: bool = True) -> dict:
    """INDICATIVE estimate of where a score is likely to sit, from facts the person knows. It is loaniq's own simple points model,
    NOT the bureau's formula (which is not public). Returns est_score (rounded to 10), a +/-40 range, the band and the drivers.
    It never claims to be a real score; the UI must say so."""
    if not has_any_credit:
        return {"est_score": None, "low": None, "high": None, "band": None, "drivers": [],
                "note": "No credit history yet. Most lenders then see 'no score' (NA/NH). A small secured card or a small loan repaid on time starts a record."}
    pts = 700
    drivers: list[tuple[str, int]] = []

    def add(label: str, p: int):
        nonlocal pts
        pts += p
        drivers.append((label, p))

    if overdue_now:
        add("An account is overdue today", -90)
    if written_off_or_settled:
        add("Settled or written-off account", -120)
    m = max(0, int(missed_12m or 0))
    if m:
        add(f"{m if m < 4 else '4+'} late payment(s) in 12 months", -(35, 60, 85, 110)[min(m, 4) - 1])
    if util_pct is not None:
        if util_pct <= 30:
            add("Card use at or below 30% of limit", 30)
        elif util_pct <= 50:
            add("Card use 31\u201350% of limit", 5)
        elif util_pct <= 75:
            add("Card use 51\u201375% of limit", -25)
        else:
            add("Card use above 75% of limit", -55)
    e = max(0, int(enquiries_6m or 0))
    if e >= 7:
        add("7+ loan/card applications in 6 months", -55)
    elif e >= 4:
        add("4\u20136 applications in 6 months", -35)
    elif e >= 2:
        add("2\u20133 applications in 6 months", -15)
    if oldest_acct_years is not None:
        y = int(oldest_acct_years)
        if y >= 7:
            add("Credit history 7+ years", 25)
        elif y >= 3:
            add("Credit history 3\u20136 years", 10)
        elif y >= 1:
            add("Credit history 1\u20132 years", -10)
        else:
            add("Credit history under 1 year", -30)
    u = max(0, int(unsecured_loans_active or 0))
    if u >= 5:
        add("5+ active unsecured loans", -25)
    elif u >= 3:
        add("3\u20134 active unsecured loans", -10)
    if has_secured_loan and u > 0:
        add("Healthy mix of secured and unsecured credit", 15)
    elif has_secured_loan:
        add("Has a secured loan", 5)
    est = int(max(300, min(900, round(pts / 10.0) * 10)))
    lo, hi = max(300, est - 40), min(900, est + 40)
    return {"est_score": est, "low": lo, "high": hi, "band": cibil_band(est), "drivers": drivers, "note": ""}


def credit_health(score: int, util_pct: int | None = None, missed_12m: int = 0, overdue_now: bool = False,
                  enquiries_6m: int = 0, oldest_acct_years: int | None = None, written_off_or_settled: bool = False,
                  unsecured_loans_active: int = 0, has_secured_loan: bool = False) -> dict:
    """Rule-based health check. Every rule shows its threshold, so the advice can be explained to the customer.
    Returns: band, colour, readiness ('Ready to apply' / 'Apply with care' / 'Fix first'), checks[], actions[]."""
    score = int(max(300, min(900, int(score))))
    band, colour = score_band(score)
    checks: list[dict] = []

    def add(name: str, level: str, detail: str, action: str | None = None, weight: int = 1):
        checks.append({"name": name, "level": level, "detail": detail, "action": action, "weight": weight})

    if overdue_now:
        add("Overdue right now", "bad", "An account is overdue today.", "Clear every overdue amount before applying; lenders look at the latest status first.", 5)
    else:
        add("Overdue right now", "ok", "No overdue accounts.")
    if written_off_or_settled:
        add("Written-off / settled accounts", "bad", "A settled or written-off account stays on the report for years.",
            "Ask the lender for a closure letter. Expect higher pricing or a requirement for a strong co-applicant.", 5)
    else:
        add("Written-off / settled accounts", "ok", "None reported.")
    if missed_12m <= 0:
        add("Missed payments (12 months)", "ok", "No missed EMIs or card dues.")
    elif missed_12m <= 2:
        add("Missed payments (12 months)", "warn", f"{missed_12m} late payment(s).", "Set auto-debit for every EMI and card minimum. Two clean quarters help.", 3)
    else:
        add("Missed payments (12 months)", "bad", f"{missed_12m} late payments.", "Pay on time for the next 6 months before a fresh application.", 4)
    if util_pct is None:
        add("Card utilisation", "ok", "No credit card or not entered.")
    elif util_pct <= 30:
        add("Card utilisation", "ok", f"{util_pct}% of limit used (30% or lower is healthy).")
    elif util_pct <= 60:
        add("Card utilisation", "warn", f"{util_pct}% of limit used.", "Bring card use under 30% of the limit before the statement date.", 3)
    else:
        add("Card utilisation", "bad", f"{util_pct}% of limit used.", "Pay the card down below 30% first. This is usually the fastest score gain.", 4)
    if enquiries_6m <= 2:
        add("Credit enquiries (6 months)", "ok", f"{enquiries_6m} enquiries.")
    elif enquiries_6m <= 4:
        add("Credit enquiries (6 months)", "warn", f"{enquiries_6m} enquiries.", "Stop applying at many lenders at once; each hard enquiry can lower the score.", 2)
    else:
        add("Credit enquiries (6 months)", "bad", f"{enquiries_6m} enquiries.", "Pause new applications for 3 to 6 months.", 3)
    if oldest_acct_years is not None:
        if oldest_acct_years >= 3:
            add("Credit history length", "ok", f"Oldest account {oldest_acct_years} years.")
        else:
            add("Credit history length", "warn", f"Oldest account {oldest_acct_years} year(s).", "Keep your oldest card or loan account open; history length builds slowly.", 1)
    if unsecured_loans_active >= 4:
        add("Active unsecured loans", "warn", f"{unsecured_loans_active} active.", "Closing small unsecured loans improves your FOIR and the mix.", 2)
    else:
        add("Active unsecured loans", "ok", f"{unsecured_loans_active} active.")

    bad = [c for c in checks if c["level"] == "bad"]
    warn = [c for c in checks if c["level"] == "warn"]
    if overdue_now or written_off_or_settled or score < 650 or len(bad) >= 2:
        readiness = "Fix first"
    elif score >= 750 and not bad and len(warn) <= 1:
        readiness = "Ready to apply"
    else:
        readiness = "Apply with care"
    actions = [c["action"] for c in sorted(checks, key=lambda c: -c["weight"]) if c["action"] and c["level"] in ("bad", "warn")]
    return {"score": score, "band": band, "colour": colour, "readiness": readiness, "checks": checks, "actions": actions}


# ======================================================================================================
# 2b. LTV (LOAN-TO-VALUE) CHECK
# ======================================================================================================
# Housing loans: RBI ceilings on individual housing loans - up to Rs 30 lakh: 90%; Rs 30-75 lakh: 80%; above Rs 75 lakh: 75%.
# Loan against property (LAP): no RBI ceiling; each lender sets its own. The ranges below are the commonly published bands
# (residential 60-70%, commercial about 50-60%, industrial about 40-55%). 'planning' is the cautious figure the app uses.
HOUSING_TIER1 = D(3000000)
HOUSING_TIER2 = D(7500000)

# type -> (low %, planning %, high %, note, from published lender ranges?)
LAP_PROPERTY_TYPES: dict[str, tuple[int, int, int, str, bool]] = {
    "Residential flat / house": (60, 65, 70, "Most lenders lend the highest share against self-occupied or clean residential property.", True),
    "Commercial shop / office": (50, 55, 60, "Lenders are more careful with commercial property, so the share is lower.", True),
    "Industrial building / godown": (40, 45, 55, "Industrial property is valued conservatively; many lenders lend the lowest share here.", True),
    "Residential plot (non-agricultural)": (40, 50, 55, "Open plots are lender-specific and some lenders do not accept them. Treat this as a rough guide.", False),
}
NOT_ACCEPTED_TYPES = ("Agricultural land",)


def lap_property_types() -> list[str]:
    return list(LAP_PROPERTY_TYPES) + list(NOT_ACCEPTED_TYPES)


def housing_max_loan(property_value: Any) -> dict:
    """Largest housing loan RBI's LTV ceilings allow for a property value (whole rupees, rounded down)."""
    v = _d(property_value)
    if v <= 0:
        return {"max_loan": D(0), "ltv_pct": D(0), "tier": "n/a"}
    t1 = v * D("0.90")
    cands = [(min(t1, HOUSING_TIER1), "loans up to \u20b930 lakh: 90%" if t1 <= HOUSING_TIER1 else "loans up to \u20b930 lakh (loan stops at \u20b930 lakh)")]
    t2 = v * D("0.80")
    if min(t2, HOUSING_TIER2) > HOUSING_TIER1:
        cands.append((min(t2, HOUSING_TIER2), "loans of \u20b930\u201375 lakh: 80%" if t2 <= HOUSING_TIER2 else "loans of \u20b930\u201375 lakh (loan stops at \u20b975 lakh)"))
    t3 = v * D("0.75")
    if t3 > HOUSING_TIER2:
        cands.append((t3, "loans above \u20b975 lakh: 75%"))
    best, tier = max(cands, key=lambda c: c[0])
    best = best.to_integral_value(rounding="ROUND_DOWN")
    return {"max_loan": best, "ltv_pct": (best / v * 100).quantize(D("0.1"), rounding=ROUND_HALF_UP), "tier": tier}


def ltv_check(purpose: str, property_value: Any, property_type: str = "Residential flat / house",
              existing_on_property: Any = 0, requested_loan: Any = 0) -> dict:
    """purpose: 'home' (buy a home - RBI ceilings) or 'lap' (loan against property).
    Returns a dict that always has ok (bool) and message; when ok it also has the money figures."""
    v, ex, req = _d(property_value), max(D(0), _d(existing_on_property)), max(D(0), _d(requested_loan))
    out: dict = {"ok": False, "message": "", "purpose": purpose, "property_type": property_type}
    if v < D(100000):
        out["message"] = "Enter a property value of at least \u20b91,00,000."
        return out
    if purpose == "home":
        if property_type != "Residential flat / house":
            out["message"] = "Home-loan ceilings apply to residential homes. For a shop, office, plot or industrial property choose Loan against property."
            return out
        h = housing_max_loan(v)
        lo = plan = hi = h["max_loan"]
        lo_p = plan_p = hi_p = h["ltv_pct"]
        basis = f"RBI ceiling for individual housing loans ({h['tier']}). Your lender may lend less."
        note = "Stamp duty, registration and other charges are not counted in the property value."
    else:
        if property_type in NOT_ACCEPTED_TYPES:
            out["message"] = "Agricultural land is usually not accepted as security for a loan against property. Choose a residential, commercial or industrial property."
            return out
        if property_type not in LAP_PROPERTY_TYPES:
            out["message"] = "Choose a property type from the list."
            return out
        lo_p, plan_p, hi_p, note, _verified = LAP_PROPERTY_TYPES[property_type]
        lo, plan, hi = [(v * D(x) / D(100)).to_integral_value(rounding="ROUND_DOWN") for x in (lo_p, plan_p, hi_p)]
        basis = "Typical lender range. There is no RBI ceiling for this product; each lender decides."
    net_plan = max(D(0), plan - ex)
    out.update(ok=True, value=v, low_pct=D(lo_p), plan_pct=D(plan_p), high_pct=D(hi_p), low=lo, plan=plan, high=hi,
               existing=ex, net_plan=net_plan, own_contribution=v - plan, basis=basis, note=note,
               existing_blocks=bool(ex > 0 and plan <= ex))
    if req > 0:
        pct = (req / v * 100).quantize(D("0.1"), rounding=ROUND_HALF_UP)
        out["requested"] = req
        out["requested_pct"] = pct
        out["requested_status"] = "within" if req + ex <= plan else ("stretch" if req + ex <= hi else "over")
    return out


# ======================================================================================================
# 1b. AMORTISATION TABLE (dated, with yearly summary and file export)
# ======================================================================================================
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def amortisation_table(principal: Any, rate_pa: Any, months: int, start_year: int, start_month: int,
                       extra_monthly: Any = 0, lump_sum: Any = 0, lump_month: int = 0) -> dict:
    """Dated month-by-month table. start_year/start_month = month of the FIRST EMI. Returns rows, yearly, emi, totals.
    The last row always closes the balance at exactly 0."""
    sc = schedule(principal, rate_pa, months, extra_monthly, lump_sum, lump_month)
    y0, m0 = int(start_year), int(start_month)
    m0 = min(12, max(1, m0))
    rows: list[dict] = []
    opening = _d(principal)
    cum_i = D(0)
    for r in sc["rows"]:
        idx = m0 - 1 + (r["month"] - 1)
        yr, mo = y0 + idx // 12, idx % 12
        cum_i += r["interest"]
        rows.append({"No": r["month"], "Date": f"{_MONTHS[mo]} {yr}", "Opening balance": opening, "EMI paid": r["payment"],
                     "Interest": r["interest"], "Principal": r["principal"], "Closing balance": r["balance"],
                     "Interest so far": q2(cum_i), "Loan year": (r["month"] - 1) // 12 + 1})
        opening = r["balance"]
    yearly: dict[int, dict] = {}
    for r in rows:
        yv = yearly.setdefault(r["Loan year"], {"Loan year": r["Loan year"], "Period": r["Date"], "Paid": D(0), "Interest": D(0), "Principal": D(0), "Closing balance": D(0)})
        yv["Paid"] += r["EMI paid"]
        yv["Interest"] += r["Interest"]
        yv["Principal"] += r["Principal"]
        yv["Closing balance"] = r["Closing balance"]
        yv["Period"] = yv["Period"].split(" \u2192 ")[0] + " \u2192 " + r["Date"]
    return {"rows": rows, "yearly": list(yearly.values()), "emi": sc["emi"], "total_interest": sc["total_interest"],
            "total_paid": sc["total_paid"], "months_taken": sc["months_taken"]}


def amortisation_csv(rows: list[dict]) -> str:
    """CSV text. Only numbers and our own fixed date labels go in, so there is nothing a spreadsheet could run as a formula."""
    cols = ["No", "Date", "Opening balance", "EMI paid", "Interest", "Principal", "Closing balance"]
    lines = [",".join(cols)]
    for r in rows:
        lines.append(",".join(str(r[c]) for c in cols))
    return "\n".join(lines) + "\n"


def amortisation_xlsx(table: dict, title: str = "loaniq amortisation schedule") -> bytes:
    """Excel file with a Schedule sheet and a Yearly summary sheet (numbers stay numbers)."""
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = Workbook()
    ws = wb.active
    ws.title = "Schedule"
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=13, color="012D5D")
    ws["A2"] = f"EMI \u20b9{table['emi']}  |  Total interest \u20b9{table['total_interest']}  |  Total paid \u20b9{table['total_paid']}  |  Indicative; your lender's schedule governs."
    head = ["No", "Date", "Opening balance", "EMI paid", "Interest", "Principal", "Closing balance"]
    for j, h in enumerate(head, start=1):
        c = ws.cell(row=4, column=j, value=h)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="012D5D")
        c.alignment = Alignment(horizontal="center")
    for i, r in enumerate(table["rows"], start=5):
        ws.cell(row=i, column=1, value=r["No"])
        ws.cell(row=i, column=2, value=r["Date"])
        for j, key in enumerate(head[2:], start=3):
            c = ws.cell(row=i, column=j, value=float(r[key]))
            c.number_format = "#,##0.00"
    for col, w in zip("ABCDEFG", (6, 11, 17, 14, 14, 14, 17)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A5"
    wy = wb.create_sheet("Yearly summary")
    yh = ["Loan year", "Period", "Paid", "Interest", "Principal", "Closing balance"]
    for j, h in enumerate(yh, start=1):
        c = wy.cell(row=1, column=j, value=h)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="012D5D")
    for i, y in enumerate(table["yearly"], start=2):
        wy.cell(row=i, column=1, value=y["Loan year"])
        wy.cell(row=i, column=2, value=y["Period"])
        for j, key in enumerate(yh[2:], start=3):
            c = wy.cell(row=i, column=j, value=float(y[key]))
            c.number_format = "#,##0.00"
    for col, w in zip("ABCDEF", (10, 22, 16, 16, 16, 18)):
        wy.column_dimensions[col].width = w
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ======================================================================================================
# 3. DOC IQ
# ======================================================================================================
def doc_checklist(emp_type: str, product: str, income_basis: str | None = None, has_emi: bool = False,
                  nri: bool = False, co_applicant: bool = False) -> list[dict]:
    """Typical document list. Returns [{section, items:[{id, text, required}]}]. Lenders differ; this is a preparation aid."""
    emp = "Business" if str(emp_type).lower().startswith("b") else "Salaried"
    prod = product if product in ("Home Loan", "LAP", "Personal Loan", "Business Loan") else "Home Loan"
    sections: list[dict] = []

    def sec(title: str, items: list[tuple[str, bool]]):
        sections.append({"section": title, "items": [{"id": f"{len(sections)}_{i}", "text": t, "required": r} for i, (t, r) in enumerate(items)]})

    sec("Identity and address", [
        ("PAN card", True),
        ("Aadhaar (or passport / voter ID / driving licence) for identity and current address", True),
        ("Recent passport-size photographs", True),
        ("Mobile number linked to Aadhaar (for e-KYC), and an active email ID", False),
    ])
    if emp == "Salaried":
        sec("Income - salaried", [
            ("Latest 3 months' salary slips", True),
            ("Last 6 months' salary account bank statement", True),
            ("Form 16 or last 2 years' ITR", prod != "Personal Loan"),
            ("Employee ID card / appointment letter", False),
        ])
    else:
        basis = (income_basis or "").lower()
        items = [
            ("Last 2 to 3 years' ITR with computation of income", basis in ("itr", "")),
            ("Balance sheet and profit & loss account (CA-certified where available)", basis in ("itr", "")),
            ("Last 12 months' current and savings account bank statements", True),
            ("Business proof: GST registration / Udyam / shop licence / partnership deed / MOA-AOA", True),
            ("Business address proof", True),
        ]
        if basis == "gst":
            items.insert(0, ("Last 12 months' GST returns (GSTR-3B) and GSTR-1", True))
        if basis == "cash":
            items.insert(0, ("Last 12 months' bank statements showing regular cash deposits, plus any sales / purchase books", True))
        sec("Income - self-employed", items)
    if prod == "Home Loan":
        sec("Property - home loan", [
            ("Sale agreement or builder allotment letter", True),
            ("Title documents and approved plan", True),
            ("Payment receipts and proof of your own contribution", True),
            ("Builder NOC / society NOC (resale)", False),
        ])
    elif prod == "LAP":
        sec("Property - loan against property", [
            ("Title deeds and chain of ownership documents", True),
            ("Encumbrance certificate", True),
            ("Latest property tax receipt and utility bill", True),
            ("Approved plan / occupancy certificate", False),
        ])
    elif prod == "Business Loan":
        sec("Business loan extras", [
            ("Business vintage proof (2 or more years)", True),
            ("Statements of existing business loans / overdraft", False),
            ("Ownership proof of business premises or rent agreement", False),
        ])
    if has_emi:
        sec("Existing loans", [
            ("Loan account statements for every running EMI", True),
            ("Foreclosure or closure letters for loans that have ended", False),
        ])
    if nri:
        sec("NRI documents", [
            ("Passport with valid visa / work permit", True),
            ("Overseas employment contract and last 3 to 6 months' overseas salary slips", True),
            ("NRE / NRO account statements for 6 months", True),
            ("Power of attorney (if signing through a representative in India)", False),
        ])
    if co_applicant:
        sec("Co-applicant", [("KYC and income documents of the co-applicant (same list as above)", True)])
    return sections


def doc_progress(sections: list[dict], ticked: set[str]) -> tuple[int, int, int]:
    """(done_required, total_required, percent)."""
    req = [it["id"] for s in sections for it in s["items"] if it["required"]]
    done = sum(1 for i in req if i in ticked)
    return done, len(req), (int(round(done / len(req) * 100)) if req else 0)


def doc_text(sections: list[dict], ticked: set[str], title: str = "loaniq document checklist") -> str:
    out = [title, "=" * len(title)]
    for s in sections:
        out.append(f"\n{s['section']}")
        for it in s["items"]:
            mark = "[x]" if it["id"] in ticked else "[ ]"
            out.append(f"  {mark} {it['text']}{'' if it['required'] else ' (if applicable)'}")
    out.append("\nThis is a typical list. Each lender may ask for more or fewer documents.")
    return "\n".join(out)


# ======================================================================================================
# 4. LOAN PROFILER
# ======================================================================================================
BUREAU_BANDS = ["750+ (Prime)", "700–749 (Standard)", "650–699 (Build-up)", "<650 (Review)"]


def bureau_tier(band_label: str) -> tuple[str, str]:
    b = str(band_label)
    if b.startswith("750"):
        return "Prime", "green"
    if b.startswith("700"):
        return "Standard", "amber"
    if b.startswith("650"):
        return "Build-up", "amber"
    return "Review", "red"


def loan_profile(product: str, property_value: Any, monthly_savings: Any, bureau_band: str, ltv_pct: Any,
                 indicative_emi: Any = 0, existing_emi: Any = 0, eligible_loan: Any = 0, monthly_income: Any = 0) -> dict:
    """Rule-based borrower profile. Four chips (collateral, savings, bureau, repayment room) and next steps."""
    prod = product or "Home Loan"
    secured = prod in ("Home Loan", "LAP")
    val, sav = max(D(0), _d(property_value)), max(D(0), _d(monthly_savings))
    ltv, emi_new, emi_old = max(D(0), _d(ltv_pct)), max(D(0), _d(indicative_emi)), max(D(0), _d(existing_emi))
    inc, elig = max(D(0), _d(monthly_income)), max(D(0), _d(eligible_loan))
    chips: list[dict] = []
    steps: list[str] = []

    # Collateral
    if secured:
        if val <= 0:
            chips.append({"name": "Collateral", "level": "bad", "text": "Property value not entered."})
            steps.append("Enter an honest market value of the property. Without it a secured loan amount cannot be capped.")
            max_fund = None
            own = None
        else:
            max_fund = q0(val * ltv / D(100)) if ltv > 0 else None
            own = q0(val - max_fund) if (max_fund is not None and prod == "Home Loan") else None
            txt = f"Lenders fund up to {int(ltv)}% of value: about {inr(max_fund)}." if max_fund is not None else "LTV benchmark not available."
            chips.append({"name": "Collateral", "level": "ok" if max_fund else "warn", "text": txt})
            if own is not None and own > 0:
                steps.append(f"Keep about {inr(own)} ready as your own contribution (property value less the maximum loan).")
            if max_fund is not None and elig > 0 and elig > max_fund:
                steps.append("Your income supports more than the property value allows; the property value is the limiting factor.")
    else:
        max_fund = None
        own = None
        chips.append({"name": "Collateral", "level": "ok", "text": "Not needed for this unsecured product."})

    # Savings buffer: 6 months of all EMIs is the usual emergency-fund yardstick
    emi_total = emi_old + emi_new
    need = q0(emi_total * 6)
    if emi_total <= 0:
        chips.append({"name": "Savings", "level": "ok" if sav > 0 else "warn", "text": f"Saving {inr(sav)} a month." if sav > 0 else "No monthly saving entered."})
        cover = None
    else:
        cover = (sav * 6)  # six months of saving vs six months of EMI
        ratio = (sav / emi_total) if emi_total > 0 else D(0)
        if ratio >= D("0.5"):
            chips.append({"name": "Savings", "level": "ok", "text": f"Monthly saving covers {int(ratio * 100)}% of total EMIs."})
        elif ratio >= D("0.2"):
            chips.append({"name": "Savings", "level": "warn", "text": f"Monthly saving covers {int(ratio * 100)}% of total EMIs."})
            steps.append(f"Build an emergency fund of about {inr(need)} (6 months of EMIs) before or soon after taking the loan.")
        else:
            chips.append({"name": "Savings", "level": "bad", "text": "Savings are thin compared with the EMI."})
            steps.append(f"Aim for an emergency fund of about {inr(need)} (6 months of EMIs).")

    tier, colour = bureau_tier(bureau_band)
    chips.append({"name": "Bureau", "level": {"green": "ok", "amber": "warn", "red": "bad"}[colour], "text": f"{tier} band ({bureau_band})."})
    if colour != "green":
        steps.append("Use Credit IQ to see what to fix: card utilisation, missed payments and enquiries move the score most.")

    # Repayment room
    if inc > 0:
        load = (emi_old + emi_new) / inc * 100
        lvl = "ok" if load <= 45 else ("warn" if load <= 60 else "bad")
        chips.append({"name": "Repayment room", "level": lvl, "text": f"All EMIs would take {int(load)}% of monthly income."})
        if lvl != "ok":
            steps.append("Consider a smaller amount or a longer tenure to keep total EMIs under about 45% of income.")
    else:
        chips.append({"name": "Repayment room", "level": "warn", "text": "Complete soft eligibility to see this."})
    levels = [c["level"] for c in chips]
    overall = "Strong profile" if levels.count("bad") == 0 and levels.count("warn") <= 1 else ("Needs attention" if levels.count("bad") >= 2 else "Workable profile")
    return {"overall": overall, "chips": chips, "steps": steps, "max_funding": max_fund, "own_contribution": own, "emergency_fund": need if emi_total > 0 else None}
