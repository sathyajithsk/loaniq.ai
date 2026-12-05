from pathlib import Path
from collections import defaultdict
from decimal import Decimal
from datetime import date
import re

from indian_bank_parser import parse_indian_bank_text
from balance_metrics import calculate_balance_metrics


SOURCE_FILE = Path("Pasted text.txt")
REPORT_FILE = Path("indian_bank_intelligence_report.txt")

ZERO = Decimal("0.00")

INVESTMENT_KEYWORDS = [
    "SIP", "MUTUAL FUND", "MF ", "ZERODHA", "GROWW", "KUVERA", "COIN",
    "UPSTOX", "GEOJIT", "FYERS", "CAMS", "KFINTECH", "BSE STAR", "NSE",
    "PPF", "NPS", "ICICI PRU", "HDFC MF", "SBI MF", "AXIS MF", "NIPPON",
    "KOTAK MF", "ANGEL ONE", "5PAISA", "SMALLCASE", "ETMONEY", "PAYTM MONEY",
]

SUBSCRIPTION_KEYWORDS = [
    "NETFLIX", "HOTSTAR", "JIOHOTSTAR", "ZEE5", "SONYLIV", "SPOTIFY",
    "PRIME", "AMAZON PRIME", "YOUTUBE", "PLAYSTORE", "GOOGLE PLAY",
    "APPLE.COM", "ITUNES", "ADOBE", "CANVA", "CHATGPT", "OPENAI",
    "GAANA", "WYNK", "AUDIBLE", "SUBSCRIPTION", "MEMBERSHIP", "BOOKMYSHOW",
    "MOVIES", "ENTERTAINMENT",
]

CURRENT_ACCOUNT_PURCHASE_KEYWORDS = [
    "CURRENT ACCOUNT", "CURRENT A/C", "CURRENT AC", "/CA/", "CA-",
    "MERCHANT", "PAYTMQR", "BHARATPE", "PHONEPE MERCHANT", "GPAY BUSINESS",
    "RAZORPAY", "CASHFREE", "BILLDESK", "CCAVENUE", "PAYU", "POS ",
]

MOBILE_NUMBER_PATTERN = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
UPI_HANDLE_PATTERN = re.compile(r"([A-Z0-9._-]+@[A-Z0-9._-]+)", re.IGNORECASE)


def amount(value):
    return Decimal(str(value or "0")).quantize(Decimal("0.01"))


def get_channel(narration):
    text = str(narration).upper()
    compact = re.sub(r"\s+", "", text)

    rules = [
        ("UPI", ["UPI"]),
        ("IMPS", ["IMPS"]),
        ("NEFT", ["NEFT"]),
        ("RTGS", ["RTGS"]),
        ("ATM", [
            "ATMWDL", "ATMWITHDRAWAL", "ATMCASH",
            "CASHWITHDRAWAL", "CASHWDL", "NFSCASH"
        ]),
        ("POS", ["POS", "CARDPURCHASE", "DEBITCARD"]),
        ("CHEQUE", ["CHEQUE", "CHQ"]),
        ("NACH", ["NACH", "ECS", "ACH", "AUTODEBIT", "AUTO DEBIT", "MANDATE"]),
        ("CASH", ["CASHDEPOSIT", "CASHPAID", "CASHDEP"]),
    ]

    for channel, keywords in rules:
        if any(keyword in compact for keyword in keywords):
            return channel

    return "OTHER"


def is_auto_debit_nach(narration, debit=ZERO):
    """Identifies NACH, ECS, ACH, mandate, or auto-debit transactions."""
    if amount(debit) <= ZERO:
        return False
    text = str(narration).upper()
    compact = re.sub(r"\s+", "", text)
    markers = [
        "NACH", "ECS", "ACHDR", "ACH CR", "ACH-", "AUTO DEBIT",
        "AUTODEBIT", "MANDATE", "SI-", "STANDING INSTRUCTION"
    ]
    return any(m in text or m in compact for m in markers)


def classify_auto_debit_type(narration):
    """Sub-classifies an auto-debit/NACH transaction into Investment, Subscription, Loan EMI, or Other."""
    text = str(narration).upper()
    if any(k in text for k in INVESTMENT_KEYWORDS):
        return "AUTO_DEBIT_INVESTMENT"
    if any(k in text for k in SUBSCRIPTION_KEYWORDS):
        return "AUTO_DEBIT_SUBSCRIPTION"
    if any(k in text for k in ["INSURANCE", "PREMIUM", "LIC"]):
        return "AUTO_DEBIT_INSURANCE"
    if any(k in text for k in ["EMI", "LOAN", "FINANCE", "HOUSING", "BAJAJ", "CHOLA", "MUTHOOT", "MANAPPURAM"]):
        return "AUTO_DEBIT_LOAN_EMI"
    return "AUTO_DEBIT_OTHER"


def is_individual_narration(narration):
    """
    Detects whether narration points to an individual contact/mobile number
    (e.g., 10-digit Indian phone number or personal UPI handle).
    """
    text = str(narration).upper()
    if MOBILE_NUMBER_PATTERN.search(text):
        return True

    handle_match = UPI_HANDLE_PATTERN.search(text)
    if handle_match:
        handle = handle_match.group(1)
        merchant_prefixes = (
            "PAYTM", "BHARATPE", "GPAY", "PHONEPE", "RAZORPAY",
            "CASHFREE", "BILLDESK", "AMAZON", "FLIPKART", "SWIGGY",
            "ZOMATO", "IRCTC", "UBER", "OLA", "KSEB", "AIRTEL", "JIO", "BSNL"
        )
        if not handle.startswith(merchant_prefixes):
            return True

    return False


def get_purpose(narration, debit, credit):
    text = str(narration).upper()
    channel = get_channel(text)

    # Credit-side classifications
    if credit > 0:
        if any(x in text for x in ["SALARY", "PAYROLL"]):
            return "SALARY"

        if any(x in text for x in ["INTEREST", "INT.PD", "INT CREDIT"]):
            return "INTEREST"

        if any(x in text for x in [
            "REFUND", "REVERSAL", "CASHBACK", "CASH BACK", "RVSL"
        ]):
            return "REFUND"

        if any(x in text for x in [
            "TRANSFER", "SELF TRANSFER", "OWN ACCOUNT", "ACHCR"
        ]):
            return "TRANSFER"

        if any(x in text for x in [
            "CASH DEPOSIT", "CASH DEP"
        ]):
            return "CASH_DEPOSIT"

        return "OTHER_CREDIT"

    # Auto-debit specific priority rules (Investments & Subscriptions before generic NACH/EMI)
    if is_auto_debit_nach(text, debit):
        ad_type = classify_auto_debit_type(text)
        if ad_type == "AUTO_DEBIT_INVESTMENT":
            return "INVESTMENTS"
        if ad_type == "AUTO_DEBIT_SUBSCRIPTION":
            return "SUBSCRIPTIONS_ENTERTAINMENT"
        if ad_type == "AUTO_DEBIT_INSURANCE":
            return "INSURANCE"

    # UPI transfer to current account / merchant settlement -> PURCHASES
    if channel == "UPI" and any(k in text for k in CURRENT_ACCOUNT_PURCHASE_KEYWORDS):
        return "PURCHASES"

    # Standard debit-side classifications
    rules = [
        ("INVESTMENTS", INVESTMENT_KEYWORDS),
        ("BANK_CHARGES", [
            "CHARGE", "FEE", "PENALTY", "GST", "SMS CHG",
            "SERVICE TAX", "AMC"
        ]),
        ("LOAN_EMI", [
            "EMI", "LOAN REPAYMENT", "LOAN INSTALMENT",
            "LOAN INSTALLMENT", "NACH", "ECS"
        ]),
        ("INSURANCE", [
            "INSURANCE", "PREMIUM", "LIC"
        ]),
        ("FUEL", [
            "PETROL", "DIESEL", "FUEL", "HPCL", "IOCL", "BPCL",
            "PETROLEUM", "FUELS"
        ]),
        ("GROCERIES", [
            "GROCERY", "SUPERMARKET", "SUPERMARK", "MART",
            "PROVISION", "BIGBASKET", "BLINKIT", "DMART",
            "FISH", "MEAT", "VEGETABLES", "OIL MILLS", "STORES"
        ]),
        ("FOOD", [
            "RESTAURANT", "HOTEL", "SWIGGY", "ZOMATO",
            "FOOD", "CAFE", "BAKERY", "BAKERS", "TEA SHOP", "COFFEE SHOP",
            "EGG CENTER", "CHIPS"
        ]),
        ("TRAVEL", [
            "IRCTC", "RAILWAY", "BUS", "FLIGHT",
            "UBER", "OLA", "RAPIDO", "METRO", "PAY AND PARK", "PARKING", "TOLL"
        ]),
        ("UTILITIES", [
            "ELECTRICITY", "KSEB", "WATER BILL",
            "MOBILE RECHARGE", "BROADBAND", "AIRTEL",
            "JIO", "BSNL", "GAS BILL", "RECHARGE", "UTILITY"
        ]),
        ("HEALTHCARE", [
            "HOSPITAL", "PHARMACY", "MEDICAL",
            "MEDICINE", "CLINIC", "DOCTOR", "LABS", "NURSING HOME"
        ]),
        ("EDUCATION", [
            "SCHOOL", "COLLEGE", "TUITION",
            "EDUCATION", "UNIVERSITY", "BOOK STALL", "STATIONERIES"
        ]),
        ("SUBSCRIPTIONS_ENTERTAINMENT", SUBSCRIPTION_KEYWORDS),
        ("AUTOMOTIVE_MAINTENANCE", [
            "AUTOMOBILES", "AUTO", "TYRES", "BIKE STUDIO", "POLLUTION",
            "POLUTION", "SERVICE"
        ]),
        ("PURCHASES", [
            "AMAZON", "FLIPKART", "MYNTRA",
            "SHOPPING", "RETAIL", "EKART", "SILKS", "FABRICS", "COUTURE",
            "ELECTRICALS"
        ]),
        ("CASH_WITHDRAWAL", [
            "ATM WDL", "ATM WITHDRAWAL", "ATM CASH",
            "CASH WITHDRAWAL", "CASH WDL", "NFS CASH"
        ]),
        ("TRANSFER", [
            "SELF TRANSFER", "OWN ACCOUNT",
            "FUND TRANSFER", "TRANSFER TO", "TRANSFER FROM"
        ]),
    ]

    for purpose, keywords in rules:
        if any(keyword in text for keyword in keywords):
            return purpose

    return "OTHER_EXPENSE"


def _extract_counterparty_key(narration):
    """Extracts a clean counterparty/account identifier from Indian bank narrations."""
    text = re.sub(r"\s+", " ", str(narration or "")).strip()
    upper = text.upper()

    upi_handle = UPI_HANDLE_PATTERN.search(upper)
    if upi_handle:
        return upi_handle.group(1)

    mobile_match = MOBILE_NUMBER_PATTERN.search(upper)
    if mobile_match:
        digits = re.sub(r"\D", "", mobile_match.group(0))[-10:]
        return f"MOBILE:{digits}"

    acct_match = re.search(r"TRANSFER\s+(?:TO|FROM)\s+(\d{6,})", upper)
    if acct_match:
        return f"ACCT:{acct_match.group(1)}"

    parts = [p.strip() for p in upper.split("/") if p.strip()]
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"[:50]
    return upper[:50] if upper else "UNKNOWN"


def _extract_pattern_key(narration):
    """Normalizes narration into a comparable recurring pattern key."""
    text = re.sub(r"\s+", " ", str(narration or "")).strip().upper()
    cleaned = re.sub(r"/\d{8,}", "", text)
    cleaned = re.sub(r"/BRANCH\s*:.*$", "", cleaned).strip()
    return cleaned[:60] if cleaned else "UNKNOWN"


def analyze_statement(transactions):
    purposes = defaultdict(
        lambda: {
            "count": 0,
            "debit": ZERO,
            "credit": ZERO
        }
    )

    channels = defaultdict(
        lambda: {
            "count": 0,
            "debit": ZERO,
            "credit": ZERO
        }
    )

    monthly = defaultdict(
        lambda: {
            "debit_count": 0,
            "credit_count": 0,
            "debit": ZERO,
            "credit": ZERO
        }
    )

    other_expense_breakdown = {
        "INDIVIDUALS": {"count": 0, "debit": ZERO},
        "UNCLASSIFIED_OTHER": {"count": 0, "debit": ZERO},
    }

    auto_debit_breakdown = defaultdict(
        lambda: {"count": 0, "debit": ZERO}
    )

    total_debit = ZERO
    total_credit = ZERO
    debit_count = 0
    credit_count = 0

    auto_debit_txns = []
    month_pattern_counts = defaultdict(list)
    counterparty_stats = defaultdict(
        lambda: {
            "count": 0,
            "debit_count": 0,
            "credit_count": 0,
            "debit": ZERO,
            "credit": ZERO,
            "months": set(),
            "sample_narration": "",
        }
    )

    for tx in transactions:
        tx_date = date.fromisoformat(tx["date"])
        narration = tx.get("narration") or tx.get("description", "")

        debit = amount(tx.get("debit"))
        credit = amount(tx.get("credit"))

        if debit < 0 or credit < 0:
            raise ValueError("Negative transaction amount found.")

        if (debit > 0 and credit > 0) or (debit == 0 and credit == 0):
            raise ValueError(
                f"Invalid debit/credit combination on {tx['date']}"
            )

        purpose = get_purpose(narration, debit, credit)
        channel = get_channel(narration)
        month = tx_date.strftime("%Y-%m")

        for summary in (purposes[purpose], channels[channel]):
            summary["count"] += 1
            summary["debit"] += debit
            summary["credit"] += credit

        if purpose == "OTHER_EXPENSE" and debit > 0:
            sub_bucket = (
                "INDIVIDUALS"
                if is_individual_narration(narration)
                else "UNCLASSIFIED_OTHER"
            )
            other_expense_breakdown[sub_bucket]["count"] += 1
            other_expense_breakdown[sub_bucket]["debit"] += debit

        if is_auto_debit_nach(narration, debit):
            ad_category = classify_auto_debit_type(narration)
            auto_debit_breakdown[ad_category]["count"] += 1
            auto_debit_breakdown[ad_category]["debit"] += debit
            auto_debit_txns.append({
                "date": tx["date"],
                "month": month,
                "channel": channel,
                "auto_debit_type": ad_category,
                "purpose": purpose,
                "amount": debit,
                "narration": narration,
            })

        pattern_key = _extract_pattern_key(narration)
        month_pattern_counts[(month, pattern_key)].append({
            "date": tx["date"],
            "debit": debit,
            "credit": credit,
            "narration": narration,
        })

        cp_key = _extract_counterparty_key(narration)
        cp = counterparty_stats[cp_key]
        cp["count"] += 1
        cp["debit"] += debit
        cp["credit"] += credit
        cp["months"].add(month)
        if not cp["sample_narration"]:
            cp["sample_narration"] = narration

        if debit > 0:
            total_debit += debit
            debit_count += 1
            monthly[month]["debit_count"] += 1
            monthly[month]["debit"] += debit
            cp["debit_count"] += 1
        else:
            total_credit += credit
            credit_count += 1
            monthly[month]["credit_count"] += 1
            monthly[month]["credit"] += credit
            cp["credit_count"] += 1

    repeated_monthly = []
    for (month_key, pat), items in sorted(month_pattern_counts.items()):
        if len(items) >= 2:
            repeated_monthly.append({
                "month": month_key,
                "pattern": pat,
                "count": len(items),
                "total_debit": sum((i["debit"] for i in items), ZERO),
                "total_credit": sum((i["credit"] for i in items), ZERO),
            })
    repeated_monthly.sort(key=lambda r: (-r["count"], r["month"], r["pattern"]))

    repeated_accounts = []
    for cp_key, data in counterparty_stats.items():
        if data["count"] >= 2:
            repeated_accounts.append({
                "counterparty": cp_key,
                "count": data["count"],
                "months_active": len(data["months"]),
                "debit_count": data["debit_count"],
                "credit_count": data["credit_count"],
                "total_debit": data["debit"],
                "total_credit": data["credit"],
            })
    repeated_accounts.sort(key=lambda r: (-r["count"], -(r["total_debit"] + r["total_credit"])))

    auto_debit_total = sum((item["amount"] for item in auto_debit_txns), ZERO)

    return {
        "transaction_count": len(transactions),
        "debit_count": debit_count,
        "credit_count": credit_count,
        "total_debit": total_debit,
        "total_credit": total_credit,
        "net_cash_flow": total_credit - total_debit,
        "purposes": dict(purposes),
        "channels": dict(channels),
        "monthly": dict(monthly),
        "other_expense_breakdown": other_expense_breakdown,
        "auto_debit_count": len(auto_debit_txns),
        "auto_debit_total": auto_debit_total,
        "auto_debit_breakdown": dict(auto_debit_breakdown),
        "auto_debit_transactions": auto_debit_txns,
        "repeated_monthly": repeated_monthly,
        "repeated_accounts": repeated_accounts,
    }


def build_report(transactions, result, balance_result):
    lines = []

    def add(value=""):
        lines.append(str(value))

    add("=" * 58)
    add("        BALANCECHECK - TRANSACTION INTELLIGENCE")
    add("=" * 58)

    add("\n1. TRANSACTION OVERVIEW")
    add("-" * 45)
    add(f"Total transactions : {result['transaction_count']}")
    add(f"Debit transactions : {result['debit_count']}")
    add(f"Credit transactions: {result['credit_count']}")
    add(f"Total debit        : INR {result['total_debit']}")
    add(f"Total credit       : INR {result['total_credit']}")
    add(f"Net cash flow      : INR {result['net_cash_flow']}")
    add(
        f"Auto-debit/NACH    : {result.get('auto_debit_count', 0)} txns "
        f"(INR {result.get('auto_debit_total', ZERO)})"
    )

    add("\n2. PURPOSE-WISE ANALYSIS")
    add("-" * 45)

    for name, data in sorted(result["purposes"].items()):
        add(
            f"{name}: Count={data['count']} | "
            f"Debit=INR {data['debit']} | "
            f"Credit=INR {data['credit']}"
        )

    other_bd = result.get("other_expense_breakdown", {})
    if other_bd:
        add("\n2B. OTHER_EXPENSE SUB-BREAKDOWN")
        add("-" * 45)
        for sub_name, sub_data in other_bd.items():
            add(f"{sub_name}: Count={sub_data['count']} | Debit=INR {sub_data['debit']}")

    add("\n3. AUTO-DEBIT / NACH BREAKDOWN")
    add("-" * 45)
    for ad_name, ad_data in sorted(result.get("auto_debit_breakdown", {}).items()):
        add(f"{ad_name}: Count={ad_data['count']} | Debit=INR {ad_data['debit']}")

    add("\n4. PAYMENT CHANNEL ANALYSIS")
    add("-" * 45)

    for name, data in sorted(result["channels"].items()):
        add(
            f"{name}: Count={data['count']} | "
            f"Debit=INR {data['debit']} | "
            f"Credit=INR {data['credit']}"
        )

    add("\n5. MONTHLY CASH FLOW")
    add("-" * 45)

    for month, data in sorted(result["monthly"].items()):
        net = data["credit"] - data["debit"]

        add(
            f"{month} | "
            f"Debit=INR {data['debit']} | "
            f"Credit=INR {data['credit']} | "
            f"Net=INR {net}"
        )

    add("\n6. BALANCE METRICS")
    add("-" * 45)
    add(f"Period: {balance_result['period_start']} to "
        f"{balance_result['period_end']}")
    add(f"Average daily closing balance (ABB): INR "
        f"{balance_result['abb']}")

    for month, data in balance_result["monthly_results"].items():
        if data["mab"] is not None:
            add(f"{month} full-month MAB: INR {data['mab']}")
        else:
            add(
                f"{month} partial-period average: "
                f"INR {data['average_closing_balance']}"
            )

    add("\n7. CLASSIFICATION REVIEW")
    add("-" * 45)

    for category in ("OTHER_CREDIT", "OTHER_EXPENSE"):
        data = result["purposes"].get(category)

        if data:
            add(
                f"{category}: {data['count']} transactions "
                f"require further classification."
            )
        else:
            add(f"{category}: None")

    add("\nNOTE:")
    add("Purpose categories are inferred from narration keywords.")
    add("Unknown credits are not automatically treated as income.")
    add("Merchant classifications require confirmation.")
    add("This report is analytical, not a fraud determination.")

    add("\n" + "=" * 58)
    add("          TRANSACTION INTELLIGENCE COMPLETED")
    add("=" * 58)

    return "\n".join(lines)


def main():
    if not SOURCE_FILE.exists():
        raise FileNotFoundError("Pasted text.txt not found.")

    print("Reading statement...")

    text = SOURCE_FILE.read_text(encoding="utf-8-sig")
    parsed = parse_indian_bank_text(text)
    transactions = parsed["transactions"]

    if not transactions:
        raise ValueError("No transactions found.")

    if parsed["rejected"]:
        raise ValueError(
            f"{len(parsed['rejected'])} rejected transactions. "
            "Resolve parser issues before analysis."
        )

    dates = [date.fromisoformat(tx["date"]) for tx in transactions]

    if dates != sorted(dates):
        raise ValueError("Transactions are not chronologically ordered.")

    first = transactions[0]

    opening_balance = (
        amount(first["balance"])
        - amount(first["credit"])
        + amount(first["debit"])
    )

    balance_result = calculate_balance_metrics(
        opening_balance=opening_balance,
        transactions=transactions,
        period_start=dates[0].isoformat(),
        period_end=dates[-1].isoformat()
    )

    result = analyze_statement(transactions)

    report = build_report(
        transactions,
        result,
        balance_result
    )

    REPORT_FILE.write_text(report, encoding="utf-8")

    print("\n" + report)
    print(f"\nReport saved: {REPORT_FILE.resolve()}")


if __name__ == "__main__":
    main()