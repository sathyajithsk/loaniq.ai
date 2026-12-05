
from datetime import date, timedelta
from decimal import Decimal
from calendar import monthrange


def calculate_balance_metrics(
    opening_balance,
    transactions,
    period_start,
    period_end
):
    """
    Opening balance means the balance at the start of period_start,
    before transactions on that date.

    ABB = average of daily closing balances across the period.
    MAB = average of daily closing balances across a complete
          calendar month only.
    """

    opening = Decimal(str(opening_balance))
    start = date.fromisoformat(period_start)
    end = date.fromisoformat(period_end)

    if end < start:
        raise ValueError("Period end cannot be before period start.")

    running_balance = opening
    daily_closings = {}
    transaction_index = 0

    # Preserve transaction order. Do not silently sort transactions.
    transaction_dates = []

    for tx in transactions:
        tx_date = date.fromisoformat(tx["date"])

        if tx_date < start or tx_date > end:
            raise ValueError(
                f"Transaction date {tx_date} is outside the selected period."
            )

        transaction_dates.append(tx_date)

    if transaction_dates != sorted(transaction_dates):
        raise ValueError(
            "Transactions are not in chronological order."
        )

    current_day = start

    while current_day <= end:

        # Apply all transactions for this date in their original order.
        while (
            transaction_index < len(transactions)
            and date.fromisoformat(
                transactions[transaction_index]["date"]
            ) == current_day
        ):

            tx = transactions[transaction_index]

            debit = Decimal(str(tx["debit"]))
            credit = Decimal(str(tx["credit"]))
            reported_balance = Decimal(str(tx["balance"]))

            if debit < 0 or credit < 0:
                raise ValueError("Negative transaction amount found.")

            if debit > 0 and credit > 0:
                raise ValueError(
                    "A transaction cannot contain both debit and credit."
                )

            calculated_balance = running_balance + credit - debit

            if abs(calculated_balance - reported_balance) > Decimal("0.01"):
                raise ValueError(
                    f"Balance mismatch on {current_day}. "
                    f"Expected {calculated_balance}, "
                    f"statement shows {reported_balance}."
                )

            running_balance = reported_balance
            transaction_index += 1

        # Carry the closing balance forward on days without transactions.
        daily_closings[current_day.isoformat()] = running_balance

        current_day += timedelta(days=1)

    # Average daily closing balance for the entire selected period.
    total_closing_balance = sum(
        daily_closings.values(), Decimal("0")
    )

    total_days = len(daily_closings)

    abb = total_closing_balance / Decimal(total_days)

    # Calculate monthly averages.
    monthly_results = {}

    current_month = date(start.year, start.month, 1)

    while current_month <= end:

        month_key = current_month.strftime("%Y-%m")

        month_first_day = date(
            current_month.year,
            current_month.month,
            1
        )

        month_last_day = date(
            current_month.year,
            current_month.month,
            monthrange(
                current_month.year,
                current_month.month
            )[1]
        )

        month_start = max(start, month_first_day)
        month_end = min(end, month_last_day)

        month_balances = [
            balance
            for day, balance in daily_closings.items()
            if month_start <= date.fromisoformat(day) <= month_end
        ]

        month_average = (
            sum(month_balances, Decimal("0"))
            / Decimal(len(month_balances))
        )

        complete_month = (
            start <= month_first_day
            and end >= month_last_day
        )

        monthly_results[month_key] = {
            "days_included": len(month_balances),
            "calendar_days": monthrange(
                current_month.year,
                current_month.month
            )[1],
            "average_closing_balance": month_average,
            "mab": month_average if complete_month else None,
            "status": (
                "FULL_MONTH_MAB"
                if complete_month
                else "PARTIAL_MONTH_AVERAGE_ONLY"
            )
        }

        # Move to the first day of the next month.
        if current_month.month == 12:
            current_month = date(current_month.year + 1, 1, 1)
        else:
            current_month = date(
                current_month.year,
                current_month.month + 1,
                1
            )

    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "total_days": total_days,
        "opening_balance": opening,
        "closing_balance": running_balance,
        "abb": abb,
        "daily_closings": daily_closings,
        "monthly_results": monthly_results
    }


def print_balance_metrics(result):

    print("\n========== BALANCECHECK BALANCE REPORT ==========")

    print("Period:", result["period_start"], "to", result["period_end"])
    print("Number of days:", result["total_days"])
    print("Opening balance: Rs.", result["opening_balance"])
    print("Closing balance: Rs.", result["closing_balance"])

    print("\nAverage Daily Closing Balance (ABB): Rs.", result["abb"])

    print("\n---------- DAILY CLOSING BALANCES ----------")

    for day, balance in result["daily_closings"].items():
        print(day, "| Rs.", balance)

    print("\n---------- MONTHLY BALANCE SUMMARY ----------")

    for month, data in result["monthly_results"].items():

        print("\nMonth:", month)
        print("Days included:", data["days_included"])
        print("Calendar days:", data["calendar_days"])

        if data["mab"] is not None:
            print("MAB: Rs.", data["mab"])
        else:
            print(
                "MAB: Not available - statement covers only part "
                "of the calendar month."
            )

            print(
                "Partial-period average: Rs.",
                data["average_closing_balance"]
            )


if __name__ == "__main__":

    # Synthetic test data.
    sample_transactions = [
        {
            "date": "2026-11-02",
            "description": "SALARY CREDIT",
            "debit": "0",
            "credit": "5000",
            "balance": "15000"
        },
        {
            "date": "2026-11-03",
            "description": "UPI PAYMENT",
            "debit": "1000",
            "credit": "0",
            "balance": "14000"
        },
        {
            "date": "2026-11-04",
            "description": "ATM WITHDRAWAL",
            "debit": "2000",
            "credit": "0",
            "balance": "12000"
        },
        {
            "date": "2026-11-05",
            "description": "NEFT CREDIT",
            "debit": "0",
            "credit": "14000",
            "balance": "26000"
        }
    ]

    result = calculate_balance_metrics(
        opening_balance="10000",
        transactions=sample_transactions,
        period_start="2026-11-02",
        period_end="2026-11-05"
    )

    print_balance_metrics(result)
