"""
loaniq_support.py - content for the Help & Support page (pure Python, no Streamlit).

This is a DEMO page: edit the text below whenever you like, nothing else needs to change.
Contact details are read from environment variables / Streamlit secrets, so you can add them without touching code:
    LOANIQ_SUPPORT_EMAIL, LOANIQ_SUPPORT_PHONE, LOANIQ_SUPPORT_WHATSAPP, LOANIQ_SUPPORT_HOURS
Anything left empty shows "Coming soon" on the page.
"""
from __future__ import annotations

import re
from typing import Callable

PAGE_TITLE = "Help & Support"
DEMO_NOTICE = "This is a demo Help & Support page. Contact details and answers will be updated soon."

# Topics offered in the call-back form (fixed list, so nothing the user types is ever stored as a "topic").
CALLBACK_TOPICS = (
    "My eligibility result",
    "Home loan / LAP",
    "Personal or business loan",
    "Credit score / CIBIL",
    "Documents needed",
    "Something is not working",
    "Other",
)

# (question, answer). Plain text only - the page escapes it. Keep each answer short.
FAQS: tuple[tuple[str, str], ...] = (
    ("What is loaniq?",
     "loaniq helps you check your loan readiness before you apply: an instant eligibility estimate, a bank-statement summary, "
     "a credit-readiness check, calculators and a document checklist."),
    ("Is the result a loan offer?",
     "No. Everything in loaniq is an indicative estimate based on what you enter and on published lender benchmarks. "
     "The lender decides the final amount, rate and approval after verifying your documents."),
    ("What is the difference between Soft and Hard eligibility?",
     "Soft eligibility is a quick estimate from a short form. Hard eligibility asks more detailed questions and checks them "
     "against lender policy, so it is closer to what a lender would actually assess."),
    ("Does loaniq check my CIBIL score?",
     "No. loaniq does not pull your credit report. In Credit IQ you can enter the score you already know, or get an indicative "
     "band estimated from your answers. For the exact figure, download your free report from the credit bureau; CIBIL gives one free score "
     "and report per calendar year, and checking your own score does not lower it."),
    ("Why is my eligible amount lower than I expected?",
     "Common reasons: existing EMIs (lenders cap total EMIs as a share of income, called FOIR), a shorter tenure, the property's "
     "loan-to-value limit, your age at the end of the loan, or a weak credit record. Try a longer tenure or closing a small loan first."),
    ("What is LTV?",
     "Loan-to-Value is the share of a property's value that a lender will finance. For home loans the RBI sets ceilings by loan size "
     "(up to Rs 30 lakh: 90%, Rs 30-75 lakh: 80%, above Rs 75 lakh: 75%). For a loan against property each lender sets its own limit, "
     "usually lower for commercial and industrial property."),
    ("Is my bank statement saved?",
     "The PDF is read in your session to work out the figures and is not saved to our database. Do not upload a statement you are not comfortable sharing."),
    ("How is my personal data used?",
     "Only to compute your estimate and, if you give your mobile number and consent, to let an adviser contact you about your enquiry. "
     "loaniq never asks for your OTP, PIN, password, card number or Aadhaar."),
    ("How can I improve my credit score quickly?",
     "Pay every EMI and card bill on time, keep card use under about 30% of the limit, avoid applying at many lenders at once, "
     "and keep your oldest account open. Scores respond over weeks to months, not days."),
    ("Which documents will I need?",
     "It depends on your profile and product. Open Doc IQ for a checklist you can tick off; each lender may ask for more or fewer."),
    ("How do I ask for my data to be removed?",
     "Use the contact details on this page or the call-back form and say 'remove my data'. (Demo wording: confirm the exact process before launch.)"),
)

PRIVACY_POINTS = (
    "We never ask for your OTP, PIN, password, card number or Aadhaar number.",
    "Statement PDFs are read in your session and are not stored in our database.",
    "Your mobile number is stored only if you submit a form and give consent.",
)


def contact_details(get_secret: Callable[[str, str], str]) -> list[dict]:
    """[{label, value, href}] with empty values left blank so the page can say 'Coming soon'."""
    email = _clean_email(get_secret("LOANIQ_SUPPORT_EMAIL", ""))
    phone = _clean_phone(get_secret("LOANIQ_SUPPORT_PHONE", ""))
    wa = _clean_phone(get_secret("LOANIQ_SUPPORT_WHATSAPP", ""))
    hours = _clean_text(get_secret("LOANIQ_SUPPORT_HOURS", ""), 60)
    return [
        {"label": "Email", "value": email, "href": f"mailto:{email}" if email else ""},
        {"label": "Phone", "value": phone, "href": f"tel:{re.sub(r'[^0-9+]', '', phone)}" if phone else ""},
        {"label": "WhatsApp", "value": wa, "href": f"https://wa.me/{re.sub(r'[^0-9]', '', wa)}" if wa else ""},
        {"label": "Support hours", "value": hours, "href": ""},
    ]


def _clean_email(v: str) -> str:
    v = str(v or "").strip()
    return v if re.fullmatch(r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,200}\.[A-Za-z]{2,24}", v) else ""


def _clean_phone(v: str) -> str:
    v = str(v or "").strip()
    return v if re.fullmatch(r"\+?[0-9 \-]{8,18}", v) else ""


def _clean_text(v: str, n: int) -> str:
    return re.sub(r"[^A-Za-z0-9 :,.\-–/&()+]", "", str(v or "")).strip()[:n]
