
from decimal import Decimal
from datetime import date
from collections import Counter


def validate_statement(
    opening_balance,
    transactions,
    expected_closing_balance=None
):
    opening = Decimal(str(opening_balance))
    running_balance = opening

    issues = []
    warnings = []
    total_debit = Decimal("0")
    total_credit = Decimal("0")

    previous_date = None
    seen_transactions = Counter()

    for index, tx in enumerate(transactions, start=1):

        try:
            tx_date = date.fromisoformat(tx["date"])
            debit = Decimal(str(tx["debit"]))
            credit = Decimal(str(tx["credit"]))
            reported_balance = Decimal(str(tx["balance"]))

        except Exception as error:
            issues.append(
                f"Transaction {index}: Invalid or missing data: {error}"
            )
            continue

        if debit < 0 or credit < 0:
            issues.append(
                f"Transaction {index}: Negative debit or credit."
            )
            continue

        if debit > 0 and credit > 0:
            issues.append(
                f"Transaction {index}: Both debit and credit are populated."
            )
            continue

        if previous_date and tx_date < previous_date:
            issues.append(
                f"Transaction {index}: Date is out of chronological order."
            )

        previous_date = tx_date

        # Detect exact duplicate-looking rows.
        duplicate_key = (
            tx_date,
            tx.get("description", ""),
            debit,
            credit,
            reported_balance
        )

        seen_transactions[duplicate_key] += 1

        if seen_transactions[duplicate_key] > 1:
            warnings.append(
                f"Transaction {index}: Possible duplicate row."
            )

        total_debit += debit
        total_credit += credit

        # Calculate the expected running balance.
        calculated_balance = running_balance + credit - debit

        if abs(calculated_balance - reported_balance) > Decimal("0.01"):
            issues.append(
                f"Transaction {index}: Balance mismatch. "
                f"Expected {calculated_balance}, "
                f"statement shows {reported_balance}."
            )

        running_balance = reported_balance

    if expected_closing_balance is not None:
        expected = Decimal(str(expected_closing_balance))

        if abs(running_balance - expected) > Decimal("0.01"):
            issues.append(
                f"Closing balance mismatch. "
                f"Calculated {running_balance}, "
                f"statement shows {expected}."
            )

    return {
        "valid": len(issues) == 0,
        "opening_balance": opening,
        "closing_balance": running_balance,
        "total_debit": total_debit,
        "total_credit": total_credit,
        "transaction_count": len(transactions),
        "issues": issues,
        "warnings": warnings
    }


if __name__ == "__main__":

    # Synthetic test data only.
    sample_transactions = [
        {
            "date": "2026-11-02",
            "description": "SALARY CREDIT",
            "debit": "0",
            "credit": "5000",
            "balance": "15000"
        },
        {
            "date": "2026-11-02",
            "description": "UPI PAYMENT",
            "debit": "1000",
            "credit": "0",
            "balance": "14000"
        },
        {
            "date": "2026-11-03",
            "description": "ATM WITHDRAWAL",
            "debit": "2000",
            "credit": "0",
            "balance": "12000"
        },
        {
            "date": "2026-11-04",
            "description": "NEFT CREDIT",
            "debit": "0",
            "credit": "14000",
            "balance": "26000"
        }
    ]

    result = validate_statement(
        opening_balance="10000",
        transactions=sample_transactions,
        expected_closing_balance="26000"
    )

    print("\n===== BALANCECHECK VALIDATION =====")
    print("Status:", "PASS" if result["valid"] else "FAILED")
    print("Transactions:", result["transaction_count"])
    print("Total debit:", result["total_debit"])
    print("Total credit:", result["total_credit"])
    print("Closing balance:", result["closing_balance"])

    print("\nISSUES:")
    for issue in result["issues"]:
        print("-", issue)

    print("\nWARNINGS:")
    for warning in result["warnings"]:
        print("-", warning)
