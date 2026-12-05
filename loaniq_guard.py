"""
loaniq_guard.py  -  input hygiene, anti-fake checks, safe lead storage and loan caps for the loaniq Streamlit app.

Drop this file next to your main app file and import what you need:
    from loaniq_guard import (clean_mobile, is_valid_mobile, is_valid_name, clean_name, parse_amount,
                              pin_matches_state, cross_field_errors, closing_emi_total, cap_loan,
                              xl_safe, LeadStore, OwnerGate, now_ist)
Pure Python, standard library only (no Streamlit import) so it can be unit-tested.
"""
from __future__ import annotations

import hmac
import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist() -> datetime:
    return datetime.now(IST)


# ----------------------------------------------------------------------------------------------
# Names
# ----------------------------------------------------------------------------------------------
DUMMY_NAME_TOKENS = {
    "test", "testing", "abc", "abcd", "xyz", "asdf", "asdfgh", "qwerty", "qwert", "zxcv", "na", "n/a",
    "none", "null", "nil", "demo", "dummy", "fake", "user", "applicant", "customer", "sample", "temp",
    "unknown", "name", "myname", "mr", "mrs", "ms", "sir", "madam", "hello", "hi", "xxx", "yyy", "zzz",
    "lorem", "ipsum", "john doe", "johndoe",
}
_KEYBOARD_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")


def clean_name(raw: str, max_len: int = 50) -> str:
    """Keep letters from ANY script (Malayalam/Tamil/Hindi vowel signs are category M*, which str.isalpha() drops),
    plus single spaces, dots, hyphens and apostrophes inside a name."""
    out = []
    for ch in raw or "":
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "M") or ch in " .'-’":
            out.append(ch)
    s = re.sub(r"\s+", " ", "".join(out)).strip(" .'-’")
    return s[:max_len]


def _keyboard_mash(word: str) -> bool:
    w = word.lower()
    if len(w) < 4 or not w.isascii():
        return False
    return any(w in row or w[::-1] in row for row in _KEYBOARD_ROWS)


def is_valid_name(raw: str) -> bool:
    name = clean_name(raw)
    if len(name) < 2:
        return False
    low = name.lower()
    if low in DUMMY_NAME_TOKENS:
        return False
    letters = [c for c in low if c.isalpha()]
    if len(letters) < 2 or len(set(letters)) <= 1:
        return False
    words = [w.strip(".'-’") for w in low.split() if w.strip(".'-’")]
    if not words:
        return False
    if all(w in DUMMY_NAME_TOKENS or _keyboard_mash(w) for w in words):
        return False
    # Latin-script words of 4+ letters with no vowel/y at all are almost always key-mashing ("bcdfg", "nthnk")
    for w in words:
        if w.isascii() and w.isalpha() and len(w) >= 4 and not re.search(r"[aeiouy]", w):
            return False
        if re.search(r"(.)\1\1\1", w):          # "aaaa", "rahulllll"
            return False
    return True


# ----------------------------------------------------------------------------------------------
# Mobile
# ----------------------------------------------------------------------------------------------
def clean_mobile(raw: str) -> str:
    """'+91 98470-12345', '098470 12345', '91 9847012345' -> '9847012345'. Never silently truncates a wrong number:
    if the result is not 10 digits the caller gets the digits as typed and validation fails visibly."""
    d = re.sub(r"\D", "", raw or "")
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    elif len(d) == 11 and d.startswith("0"):
        d = d[1:]
    elif len(d) == 13 and d.startswith("091"):
        d = d[3:]
    return d


KNOWN_FAKE_MOBILES = {"9876543210", "9123456789", "9012345678", "9999666688", "9988776655", "9876501234", "9000000000",
                      "9876543211", "9812345678", "9898989898"}   # add numbers you see in your own lead sheet


def _longest_run(d: str, step: int) -> int:
    best = cur = 1
    for a, b in zip(d, d[1:]):
        cur = cur + 1 if int(b) - int(a) == step else 1
        best = max(best, cur)
    return best


def is_unnatural_mobile(d: str) -> bool:
    """HARD block: clearly junk numbers only. Lucky-but-real numbers (e.g. 9895123456) must not be turned away."""
    if len(d) != 10 or not d.isdigit() or d[0] not in "6789":
        return True
    if len(set(d)) <= 3:                                   # 9898989898, 9999988888
        return True
    if any(d.count(x) >= 7 for x in set(d)):               # 7+ of one digit
        return True
    if re.search(r"(\d)\1{5,}", d):                       # 6 identical digits in a row
        return True
    if d[:2] * 5 == d or d[:5] * 2 == d:                   # 9191919191, 9847198471
        return True
    if _longest_run(d, 1) >= 8 or _longest_run(d, -1) >= 8:   # 98123456789-style sequences
        return True
    if d in KNOWN_FAKE_MOBILES:
        return True
    return False


def mobile_soft_flags(d: str) -> list[str]:
    """SOFT flags: store on the lead and force OTP; do not block."""
    flags = []
    if 5 <= max(_longest_run(d, 1), _longest_run(d, -1)) < 8:
        flags.append("sequence_in_number")
    if re.search(r"(\d)\1{4}", d):
        flags.append("repeated_digits")
    return flags


def is_valid_mobile(raw: str) -> bool:
    d = clean_mobile(raw)
    return len(d) == 10 and not is_unnatural_mobile(d)


# ----------------------------------------------------------------------------------------------
# PIN code <-> state
# ----------------------------------------------------------------------------------------------
# India Post circles: first two digits of a PIN identify the state group. 3-digit exceptions listed separately.
_PIN2 = {
    "11": {"Delhi"}, "12": {"Haryana"}, "13": {"Haryana"}, "14": {"Punjab"}, "15": {"Punjab"},
    "16": {"Punjab", "Chandigarh"}, "17": {"Himachal Pradesh"}, "18": {"Jammu & Kashmir", "Ladakh"},
    "19": {"Jammu & Kashmir", "Ladakh"},
    "20": {"Uttar Pradesh"}, "21": {"Uttar Pradesh"}, "22": {"Uttar Pradesh"}, "23": {"Uttar Pradesh"},
    "24": {"Uttar Pradesh", "Uttarakhand"}, "25": {"Uttar Pradesh"}, "26": {"Uttar Pradesh", "Uttarakhand"},
    "27": {"Uttar Pradesh"}, "28": {"Uttar Pradesh"},
    "30": {"Rajasthan"}, "31": {"Rajasthan"}, "32": {"Rajasthan"}, "33": {"Rajasthan"}, "34": {"Rajasthan"},
    "36": {"Gujarat"}, "37": {"Gujarat"}, "38": {"Gujarat"}, "39": {"Gujarat", "Dadra & Nagar Haveli and Daman & Diu"},
    "40": {"Maharashtra", "Goa"}, "41": {"Maharashtra"}, "42": {"Maharashtra"}, "43": {"Maharashtra"},
    "44": {"Maharashtra"},
    "45": {"Madhya Pradesh"}, "46": {"Madhya Pradesh"}, "47": {"Madhya Pradesh"}, "48": {"Madhya Pradesh"},
    "49": {"Chhattisgarh"},
    "50": {"Telangana", "Andhra Pradesh"}, "51": {"Andhra Pradesh", "Telangana"},
    "52": {"Andhra Pradesh", "Telangana"}, "53": {"Andhra Pradesh", "Telangana"},
    "56": {"Karnataka"}, "57": {"Karnataka"}, "58": {"Karnataka"}, "59": {"Karnataka"},
    "60": {"Tamil Nadu", "Puducherry"}, "61": {"Tamil Nadu"}, "62": {"Tamil Nadu"}, "63": {"Tamil Nadu"},
    "64": {"Tamil Nadu"},
    "67": {"Kerala", "Puducherry"}, "68": {"Kerala", "Lakshadweep"}, "69": {"Kerala"},
    "70": {"West Bengal"}, "71": {"West Bengal"}, "72": {"West Bengal"}, "73": {"West Bengal", "Sikkim"},
    "74": {"West Bengal", "Andaman & Nicobar Islands"},
    "75": {"Odisha"}, "76": {"Odisha"}, "77": {"Odisha"},
    "78": {"Assam"},
    "79": {"Arunachal Pradesh", "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Tripura", "Assam"},
    "80": {"Bihar", "Jharkhand"}, "81": {"Bihar", "Jharkhand"}, "82": {"Bihar", "Jharkhand"},
    "83": {"Jharkhand"}, "84": {"Bihar"}, "85": {"Bihar", "Jharkhand"},
}
# enclaves that sit inside another state's PIN range
_PIN3_EXTRA = {"605": {"Puducherry"}, "607": {"Puducherry"}, "609": {"Puducherry"}, "533": {"Puducherry", "Andhra Pradesh"},
               "673": {"Puducherry", "Kerala"}, "403": {"Goa"}, "396": {"Dadra & Nagar Haveli and Daman & Diu", "Gujarat"},
               "744": {"Andaman & Nicobar Islands"}, "737": {"Sikkim"}, "682": {"Lakshadweep", "Kerala"}}


def is_valid_pin_format(pin: str) -> bool:
    return len(pin) == 6 and pin.isdigit() and pin[0] in "12345678" and len(set(pin)) > 1 and pin not in {"123456", "654321", "121212"}


def pin_matches_state(pin: str, state: str) -> bool:
    """True when PIN prefix is consistent with the chosen state. Unknown prefixes return True (do not block real people on gaps)."""
    if not is_valid_pin_format(pin) or not state:
        return False
    allowed = set(_PIN3_EXTRA.get(pin[:3], set())) | set(_PIN2.get(pin[:2], set()))
    return True if not allowed else state in allowed


# ----------------------------------------------------------------------------------------------
# Amounts typed by Indian users:  "1,25,000"  "₹ 50,000"  "50000/-"  "Rs.45000"
# ----------------------------------------------------------------------------------------------
def parse_amount(raw) -> int | None:
    """Return an int rupee amount, or None if the text is not a plain amount. Never truncates."""
    if raw is None:
        return None
    s = str(raw).strip().lower()
    s = s.replace("₹", "").replace("rs.", "").replace("rs", "").replace("inr", "").replace("/-", "")
    s = s.replace(",", "").replace(" ", "")
    if s == "":
        return None
    if not re.fullmatch(r"\d{1,12}(\.\d{1,2})?", s):
        return None
    return int(float(s))


# ----------------------------------------------------------------------------------------------
# Cross-field "does this story make sense" checks   (the cheapest fake detector there is)
# ----------------------------------------------------------------------------------------------
GST_MARGIN_MAX_PCT = 20          # net margin on GST turnover above this is not credible for most MSMEs (policy knob)
SALARY_MAX_MONTHLY = 1_500_000   # beyond this, route to a human (RM) instead of an instant number


def cross_field_errors(s: dict) -> list[str]:
    """s uses the same keys as the app's session state, but with numeric values already parsed (ints)."""
    errs: list[str] = []
    age = s.get("age")
    if age is not None:
        exp = s.get("work_exp_years")
        if s.get("emp_type") == "Salaried" and exp is not None and exp > max(0, age - 18):
            errs.append(f"Work experience ({exp} yrs) is not possible at age {age}. Please correct one of them.")
        vint = s.get("biz_vintage_years")
        if s.get("emp_type") == "Business" and vint is not None and vint > max(0, age - 16):
            errs.append(f"Business vintage ({vint} yrs) is not possible at age {age}. Please correct one of them.")
    sal = s.get("salary")
    if s.get("emp_type") == "Salaried" and sal is not None:
        if sal > SALARY_MAX_MONTHLY:
            errs.append("For monthly salary above ₹15,00,000 please speak to our advisor instead of using the instant calculator.")
        if s.get("emp_cat") == "Pvt / Others" and sal > 500_000 and (s.get("work_exp_years") or 0) < 5:
            errs.append("This salary looks too high for the experience entered. Please re-check.")
    gm = s.get("gst_margin_pct")
    if s.get("biz_inc_mode") == "GST" and gm is not None and gm > GST_MARGIN_MAX_PCT:
        errs.append(f"Net margin above {GST_MARGIN_MAX_PCT}% on GST turnover is not credible. Enter your actual net profit margin.")
    emi, income = s.get("existing_emi_total"), s.get("income_hint")
    if emi and income and emi > income * 1.5:
        errs.append("Existing EMIs are far higher than income. Please re-check the EMI amounts.")
    return errs


def closing_emi_total(emi_items: list[dict]) -> int:
    """Only EMIs that end within a year free up room. The original code treated ONE '< 1 Year' row as if ALL EMIs closed."""
    tot = 0
    for it in emi_items or []:
        if str(it.get("tenor", "")).strip() == "< 1 Year":
            tot += parse_amount(it.get("amount")) or 0
    return tot


# Policy knobs - adjust from your Market Watch PDF. They stop a typed-in income producing a crore-level "personal loan".
LOAN_CAPS = {
    "Personal Loan": {"abs": 4_000_000, "x_monthly_income": 24},
    "Business Loan": {"abs": 5_000_000, "x_monthly_income": 30},
    "Home Loan": {"abs": 100_000_000, "x_monthly_income": 120},
    "LAP": {"abs": 50_000_000, "x_monthly_income": 100},
}


def cap_loan(product_key: str, monthly_income: int, loan: int, round_down_to: int = 10_000) -> tuple[int, str | None]:
    cap = LOAN_CAPS.get(product_key)
    note = None
    if cap and loan > 0:
        limit = min(cap["abs"], int(monthly_income * cap["x_monthly_income"]))
        if loan > limit:
            loan, note = limit, f"Indicative amount capped at ₹{limit:,} for {product_key} (policy limit)."
    if round_down_to and loan > 0:
        loan = (loan // round_down_to) * round_down_to
    return loan, note


# ----------------------------------------------------------------------------------------------
# Spreadsheet / CSV formula injection
# ----------------------------------------------------------------------------------------------
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def xl_safe(val) -> str:
    s = _ILLEGAL.sub("", str(val if val is not None else ""))
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def sanitize_utm(val: str, max_len: int = 60) -> str:
    return re.sub(r"[^A-Za-z0-9_\-.]", "", val or "")[:max_len]


# ----------------------------------------------------------------------------------------------
# Lead storage: SQLite (WAL) instead of "read whole xlsx, append one row, overwrite whole xlsx"
# ----------------------------------------------------------------------------------------------
_LEAD_COLS = ["lead_id", "created_at", "updated_at", "stage", "name", "mobile", "age", "state", "pincode", "location",
              "nri", "employment_type", "product", "purpose", "eligible_loan_inr", "tenure_years", "indicative_emi_inr",
              "status", "utm_source", "utm_medium", "utm_campaign", "consent_at", "mobile_verified", "quality_flags"]


class LeadStore:
    """Concurrent-safe lead table. One row per person (lead_id), updated as they move through stages, so a user who
    abandons halfway is still a callable lead. Duplicate mobiles inside `dedupe_hours` are merged into the first lead."""

    def __init__(self, db_path: str | Path, dedupe_hours: int = 24):
        self.path = str(db_path)
        self.dedupe_hours = dedupe_hours
        self._lock = threading.Lock()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS leads (" + ", ".join(
                f"{k} TEXT PRIMARY KEY" if k == "lead_id" else f"{k} TEXT" for k in _LEAD_COLS) + ")")
            c.execute("CREATE INDEX IF NOT EXISTS ix_leads_mobile ON leads(mobile)")

    def _conn(self):
        c = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def upsert(self, lead_id: str | None, **fields) -> str:
        fields = {k: xl_safe(v) if isinstance(v, str) else ("" if v is None else str(v)) for k, v in fields.items() if k in _LEAD_COLS}
        ts = now_ist().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._conn() as c:
            mob = fields.get("mobile", "")
            if not lead_id and mob:
                since = (now_ist() - timedelta(hours=self.dedupe_hours)).strftime("%Y-%m-%d %H:%M:%S")
                row = c.execute("SELECT lead_id FROM leads WHERE mobile=? AND created_at>=? ORDER BY created_at LIMIT 1", (mob, since)).fetchone()
                lead_id = row[0] if row else None
            if lead_id and c.execute("SELECT 1 FROM leads WHERE lead_id=?", (lead_id,)).fetchone():
                if fields:
                    sets = ", ".join(f"{k}=?" for k in fields) + ", updated_at=?"
                    c.execute(f"UPDATE leads SET {sets} WHERE lead_id=?", (*fields.values(), ts, lead_id))
                return lead_id
            lead_id = lead_id or uuid.uuid4().hex[:12]
            row = {k: "" for k in _LEAD_COLS}
            row.update(fields, lead_id=lead_id, created_at=ts, updated_at=ts)
            c.execute(f"INSERT INTO leads ({', '.join(_LEAD_COLS)}) VALUES ({', '.join('?' * len(_LEAD_COLS))})", [row[k] for k in _LEAD_COLS])
            return lead_id

    def attempts_today(self, mobile: str) -> int:
        since = now_ist().strftime("%Y-%m-%d 00:00:00")
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM leads WHERE mobile=? AND created_at>=?", (mobile, since)).fetchone()[0]

    def all_rows(self) -> list[dict]:
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            return [dict(r) for r in c.execute("SELECT * FROM leads ORDER BY created_at DESC")]


class OwnerGate:
    """Constant-time PIN check with lock-out (5 wrong tries -> 15 minutes). Keep one instance per process."""

    def __init__(self, pin: str, max_tries: int = 5, lock_minutes: int = 15):
        self.pin, self.max_tries, self.lock = (pin or ""), max_tries, lock_minutes * 60
        self._fails: dict[str, list[float]] = {}

    def check(self, attempt: str, who: str = "global") -> tuple[bool, str]:
        if not self.pin:
            return False, "Owner PIN is not configured."
        now = time.time()
        fails = [t for t in self._fails.get(who, []) if now - t < self.lock]
        if len(fails) >= self.max_tries:
            return False, "Too many wrong attempts. Try again later."
        if hmac.compare_digest(attempt.encode(), self.pin.encode()):
            self._fails.pop(who, None)
            return True, ""
        fails.append(now)
        self._fails[who] = fails
        return False, "Invalid owner PIN."


# ----------------------------------------------------------------------------------------------
# One-call validation of everything the applicant typed.  `raw` holds the strings exactly as typed.
# ----------------------------------------------------------------------------------------------
def _exp_years(txt) -> int | None:
    m = re.search(r"\d+", str(txt or ""))
    return int(m.group(0)) if m else None


def validate_application(raw: dict) -> list[str]:
    e: list[str] = []
    emp, prod = raw.get("emp_type", ""), raw.get("product", "")
    age = raw.get("age")
    state, pin = raw.get("state", ""), re.sub(r"\D", "", raw.get("pin", "") or "")

    if not is_valid_name(raw.get("name", "")):
        e.append("Enter your real full name (at least 2 letters, no test/dummy names).")
    if not is_valid_mobile(raw.get("mobile", "")):
        e.append("Enter a valid 10-digit mobile number starting with 6, 7, 8 or 9.")
    if age is None or not (18 <= int(age) <= 80):
        e.append("Age must be between 18 and 80.")
    if not state:
        e.append("Select your state.")
    if not is_valid_pin_format(pin):
        e.append("Enter a valid 6-digit PIN code.")
    elif state and not pin_matches_state(pin, state):
        e.append(f"PIN code {pin} does not belong to {state}. Please check the state or the PIN.")
    if emp not in ("Salaried", "Business"):
        e.append("Select employment type.")
    if not prod:
        e.append("Select a product.")
    purpose = raw.get("purpose", "")
    other = (raw.get("other_purpose", "") or "").strip()
    other_ok = bool(re.fullmatch(r"[A-Za-z0-9 ,.'’&()/-]{3,60}", other)) and other.lower() not in DUMMY_NAME_TOKENS \
        and len(re.findall(r"[A-Za-z]", other)) >= 3
    if not purpose or (purpose == "Others" and not other_ok):
        e.append("Select the purpose of the loan (describe it in a few plain words if you chose Others).")
    if prod in ("Home Loan", "LAP"):
        col = parse_amount(raw.get("collateral"))
        if col is None or not (100_000 <= col <= 1_000_000_000):
            e.append("Property value is required for Home Loan / LAP (₹1,00,000 to ₹100 crore).")

    ctx: dict = {"age": int(age) if age is not None else None, "emp_type": emp, "emp_cat": raw.get("emp_cat", "")}
    income_hint = None
    if emp == "Salaried":
        sal = parse_amount(raw.get("sal_net"))
        if sal is None or sal < 5_000:
            e.append("Enter your monthly take-home salary (minimum ₹5,000), numbers only.")
        else:
            ctx["salary"], income_hint = sal, sal
        if raw.get("sal_mode") not in ("Bank", "Cash"):
            e.append("Select how your salary is paid.")
        if raw.get("emp_cat") not in ("MNC / Govt", "Pvt / Others"):
            e.append("Select employer category.")
        exp = _exp_years(raw.get("work_exp"))
        if exp is None or not (1 <= exp <= 50):
            e.append("Select your work experience.")
        else:
            ctx["work_exp_years"] = exp
    elif emp == "Business":
        v = parse_amount(raw.get("biz_vintage"))
        if v is None or not (1 <= v <= 80):
            e.append("Enter business vintage in years (1 to 80).")
        else:
            ctx["biz_vintage_years"] = int(v)
        mode = raw.get("inc_mode", "")
        ctx["biz_inc_mode"] = mode
        if mode == "ITR":
            y1, y2 = parse_amount(raw.get("itr_y1")), parse_amount(raw.get("itr_y2"))
            if None in (y1, y2) or y1 < 12_000 or y2 < 12_000:
                e.append("Enter profit after tax for both years (at least ₹12,000 each).")
            else:
                income_hint = (y1 + y2) / 24
        elif mode == "GST":
            q1, q2, gm = parse_amount(raw.get("gst_q1")), parse_amount(raw.get("gst_q2")), parse_amount(raw.get("gst_margin"))
            if None in (q1, q2) or q1 < 10_000 or q2 < 10_000 or gm is None or not (1 <= gm <= 95):
                e.append("Enter both quarterly turnovers (at least ₹10,000) and your net margin %.")
            else:
                ctx["gst_margin_pct"] = gm
                income_hint = (q1 + q2) / 6 * min(gm, GST_MARGIN_MAX_PCT) / 100
        elif mode == "Bank income":
            bc = parse_amount(raw.get("bank_credits"))
            if bc is None or bc < 120_000:
                e.append("Enter annual bank credits (at least ₹1,20,000).")
            else:
                income_hint = bc / 12 * 0.2
        elif mode == "Cash":
            mi, dp, dd = parse_amount(raw.get("cash_inc")), parse_amount(raw.get("cash_daily")), parse_amount(raw.get("cash_days"))
            if None in (mi, dp, dd) or mi < 3_000 or dp < 100 or not (1 <= dd <= 31) or raw.get("cash_verified") not in ("Yes", "No"):
                e.append("Fill monthly income, daily profit, working days (1-31) and whether profit is verified.")
            elif dp * dd > mi * 1.5:
                e.append("Daily profit × working days is much more than the monthly income you entered.")
            else:
                income_hint = mi
        else:
            e.append("Select how your business income is shown.")
    if not raw.get("desired_tenure"):
        e.append("Select the tenure you want.")

    has_emi = raw.get("has_emi", "")
    if has_emi not in ("Yes", "No"):
        e.append("Tell us whether you have existing EMIs.")
    elif has_emi == "Yes":
        rows = raw.get("emi_items") or []
        total = 0
        if not rows or len(rows) > 10:
            e.append("Add between 1 and 10 EMI rows.")
        for it in rows:
            a = parse_amount(it.get("amount"))
            if a is None or a < 100 or it.get("tenor") not in ("1 Year +", "< 1 Year"):
                e.append("Every EMI row needs an amount (≥ ₹100) and the remaining tenure.")
                break
            total += a
        ctx["existing_emi_total"], ctx["income_hint"] = total, income_hint
    e += cross_field_errors(ctx)
    return e
