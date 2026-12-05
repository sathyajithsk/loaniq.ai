
import re
from datetime import datetime


DATE_PATTERN = re.compile(
    r"^\d{1,2}\s+[A-Za-z]{3}\s+\d{4}$"
)

AMOUNT_PATTERN = re.compile(
    r"^(?:INR\s*)?([\d,]+\.\d{2})$",
    re.IGNORECASE
)


def parse_amount_line(line):
    """Return an amount or zero for a dash."""
    line = line.strip()

    if line == "-":
        return "0.00"

    match = AMOUNT_PATTERN.fullmatch(line)

    if match:
        return match.group(1).replace(",", "")

    return None


def parse_indian_bank_text(text):
    transactions = []
    rejected = []

    current = None
    amount_values = []

    def finish_transaction():
        nonlocal current, amount_values

        if current is None:
            return

        if len(amount_values) == 3:
            debit, credit, balance = amount_values

            transactions.append({
                "date": current["date"],
                "narration": " ".join(current["description"]).strip(),
                "debit": debit,
                "credit": credit,
                "balance": balance
            })
        else:
            rejected.append({
                "date": current["date"],
                "reason": "Incomplete debit, credit or balance columns"
            })

        current = None
        amount_values = []

    for raw_line in text.splitlines():
        line = raw_line.strip()

        if not line:
            continue

        # Ignore repeated page headings and statement labels.
        if line.upper() in {
            "DATE",
            "TRANSACTION DETAILS",
            "DEBITS",
            "CREDITS",
            "BALANCE",
            "ACCOUNT ACTIVITY"
        }:
            continue

        # A new transaction starts with a date.
        if DATE_PATTERN.fullmatch(line):
            finish_transaction()

            parsed_date = datetime.strptime(
                line, "%d %b %Y"
            ).date()

            current = {
                "date": parsed_date.isoformat(),
                "description": []
            }
            continue

        # Ignore page labels and text before the first transaction.
        if line.upper().startswith("PAGE "):
            continue

        if current is None:
            continue

        # Identify debit, credit and balance amount columns.
        amount = parse_amount_line(line)

        if amount is not None:
            amount_values.append(amount)

            if len(amount_values) == 3:
                finish_transaction()

            continue

        # Keep multi-line transaction descriptions together.
        if len(amount_values) == 0:
            current["description"].append(line)

    # Process the final transaction.
    finish_transaction()

    return {
        "transactions": transactions,
        "rejected": rejected,
        "accepted_count": len(transactions),
        "rejected_count": len(rejected)
    }


if __name__ == "__main__":
    sample_text = """
    PAGE 1
    Date
    Transaction Details
    Debits
    Credits
    Balance

    27 Jun 2026
    UPI PAYMENT TEST
    /UPI/123456789
    INR 100.00
    -
    INR 9900.00

    28 Jun 2026
    CREDIT INTEREST
    -
    INR 50.00
    INR 9950.00
    """

    result = parse_indian_bank_text(sample_text)

    print("INDIAN BANK PARSER TEST")
    print("-----------------------")
    print("Accepted:", result["accepted_count"])
    print("Rejected:", result["rejected_count"])

    for transaction in result["transactions"]:
        print(transaction)

    for item in result["rejected"]:
        print("REVIEW REQUIRED:", item)
