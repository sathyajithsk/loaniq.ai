
from datetime import datetime
from decimal import Decimal, InvalidOperation


DATE_FORMATS = [
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%d/%m/%y"
]


def get_value(row, possible_names):
    """Find a value using alternative column names."""

    for name in possible_names:
        if name in row and row[name] is not None:
            return row[name]

    return None


def parse_date(value):
    """Convert different bank date formats to YYYY-MM-DD."""

    if isinstance(value, datetime):
        return value.date().isoformat()

    text = str(value).strip()

    for date_format in DATE_FORMATS:
        try:
            return datetime.strptime(
                text, date_format
            ).date().isoformat()
        except ValueError:
            continue

    raise ValueError(f"Unrecognised date: {value}")


def parse_amount(value, allow_blank=False):
    """Convert Indian currency strings into Decimal."""

    if value is None or str(value).strip() == "":
        if allow_blank:
            return Decimal("0")
        raise ValueError("Missing amount")

    text = str(value).strip()
    text = text.replace(",", "")
    text = text.replace("₹", "")
    text = text.replace("Rs.", "")
    text = text.replace("Rs", "")
    text = text.strip()

    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"Invalid amount: {value}")

    if not amount.is_finite():
        raise ValueError(f"Invalid amount: {value}")

    if amount < 0:
        raise ValueError("Negative amounts are not supported")

    return amount


def normalize_transaction(row):
    """
    Convert one bank-specific transaction row
    into BalanceCheck's standard format.
    """

    date_value = get_value(
        row, ["date", "transaction_date", "txn_date", "value_date"]
    )

    description = get_value(
        row, ["description", "narration", "particulars", "details"]
    )

    balance_value = get_value(
        row, ["balance", "closing_balance", "running_balance"]
    )

    debit_value = get_value(
        row, ["debit", "debit_amount", "withdrawal", "dr"]
    )

    credit_value = get_value(
        row, ["credit", "credit_amount", "deposit", "cr"]
    )

    # Support statements with one amount column and DR/CR indicator.
    if debit_value is None and credit_value is None:

        amount_value = get_value(row, ["amount", "transaction_amount"])
        direction = get_value(
            row, ["type", "transaction_type", "dr_cr"]
        )

        if amount_value is None or direction is None:
            raise ValueError("Missing debit/credit information")

        amount = parse_amount(amount_value)
        direction = str(direction).strip().upper()

        if direction in ["DR", "DEBIT", "WITHDRAWAL"]:
            debit_value = amount
            credit_value = 0

        elif direction in ["CR", "CREDIT", "DEPOSIT"]:
            debit_value = 0
            credit_value = amount

        else:
            raise ValueError(
                f"Unknown transaction direction: {direction}"
            )

    debit = parse_amount(debit_value, allow_blank=True)
    credit = parse_amount(credit_value, allow_blank=True)

    balance = parse_amount(balance_value)

    if debit > 0 and credit > 0:
        raise ValueError("Both debit and credit contain amounts")

    if debit == 0 and credit == 0:
        raise ValueError("Transaction amount is zero")

    if not description or not str(description).strip():
        raise ValueError("Missing transaction description")

    return {
        "date": parse_date(date_value),
        "description": str(description).strip(),
        "debit": debit,
        "credit": credit,
        "balance": balance,
        "reference": get_value(
            row, ["reference", "reference_number", "ref_no"]
        ),
        "source_page": row.get("source_page"),
        "source_row": row.get("source_row")
    }


def normalize_statement(raw_rows):
    """Normalize rows and collect rejected rows for review."""

    accepted = []
    rejected = []

    for index, row in enumerate(raw_rows, start=1):

        try:
            normalized = normalize_transaction(row)
            accepted.append(normalized)

        except (ValueError, TypeError) as error:
            rejected.append({
                "row_number": index,
                "original_data": row,
                "reason": str(error)
            })

    return {
        "accepted": accepted,
        "rejected": rejected,
        "accepted_count": len(accepted),
        "rejected_count": len(rejected)
    }


if __name__ == "__main__":

    # Synthetic examples of different bank layouts.
    raw_transactions = [

        # Format 1: Date, Narration, Debit, Credit, Balance
        {
            "date": "02-11-2026",
            "narration": "SALARY CREDIT",
            "debit": "",
            "credit": "5000",
            "balance": "15000"
        },

        # Format 2: Txn Date, Particulars, Withdrawal, Deposit
        {
            "txn_date": "03/11/2026",
            "particulars": "UPI PAYMENT",
            "withdrawal": "1000",
            "deposit": "",
            "closing_balance": "14000"
        },

        # Format 3: Date, Details, Amount, DR/CR
        {
            "transaction_date": "04-Nov-2026",
            "details": "ATM WITHDRAWAL",
            "amount": "2000",
            "type": "DR",
            "balance": "12000"
        },

        # Format 4: Date, Details, Amount, DR/CR
        {
            "transaction_date": "05-Nov-2026",
            "details": "NEFT CREDIT",
            "amount": "14000",
            "type": "CR",
            "balance": "26000"
        },

        # Invalid example: missing balance
        {
            "date": "06-11-2026",
            "description": "INVALID TEST ROW",
            "debit": "100",
            "credit": "0"
        }
    ]

    result = normalize_statement(raw_transactions)

    print("\n========== BALANCECHECK NORMALISER ==========")

    print("Total input rows:", len(raw_transactions))
    print("Accepted rows:", result["accepted_count"])
    print("Rejected rows:", result["rejected_count"])

    print("\n---------- NORMALISED TRANSACTIONS ----------")

    for transaction in result["accepted"]:
        print(transaction)

    print("\n---------- REJECTED TRANSACTIONS ----------")

    for transaction in result["rejected"]:
        print(transaction["row_number"], transaction["reason"])
