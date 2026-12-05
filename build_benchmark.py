"""
build_benchmark.py - owner tool for the editable benchmark. Run it on your own computer (needs pandas, openpyxl, reportlab).

  python build_benchmark.py check                     list every cell in loaniq_benchmarks.xlsx the app would ignore
  python build_benchmark.py pdf                       rebuild loaniq_quarterly_bank_nbfc_benchmarks.pdf from the workbook
  python build_benchmark.py seed <research_folder>    (first-time only) create the workbook from the researched CSV files

Typical quarter:  edit loaniq_benchmarks.xlsx  ->  check  ->  pdf  ->  upload both files to GitHub.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

import pandas as pd

import loaniq_benchmark_store as bs

HERE = Path(__file__).resolve().parent

# ------------------------------------------------------------------ seed data

FOIR_NORMS_SEED = [   # the slab norms in the 28 Nov 2026 benchmark PDF (owner's own norms): category, slab, product, bank %, NBFC %
    ("Salaried", "20k-40k", "HL", 45, 50), ("Salaried", "20k-40k", "LAP", 45, 50), ("Salaried", "20k-40k", "PL", 43, 50),
    ("Salaried", "40k-75k", "HL", 53, 58), ("Salaried", "40k-75k", "LAP", 53, 58), ("Salaried", "40k-75k", "PL", 48, 55),
    ("Salaried", "75k-1L", "HL", 58, 63), ("Salaried", "75k-1L", "LAP", 58, 63), ("Salaried", "75k-1L", "PL", 53, 58),
    ("Salaried", "1L+", "HL", 65, 70), ("Salaried", "1L+", "LAP", 65, 70), ("Salaried", "1L+", "PL", 58, 63),
    ("Self-Employed", "ITR", "HL_LAP", 55, 60), ("Self-Employed", "ITR", "UBL", 50, 55),
    ("Self-Employed", "GST", "HL_LAP", 50, 55), ("Self-Employed", "GST", "UBL", 45, 50),
    ("Self-Employed", "Banking", "HL_LAP", 50, 55), ("Self-Employed", "Banking", "UBL", 45, 50),
    ("Self-Employed", "Cash", "HL_LAP", 45, 50),
]
FOIR_NORM_NOTE = ("Owner norm carried over from the 28 Nov 2026 benchmark. Edit freely: the calculators use these percentages. "
                  "Published evidence (FOIR_Evidence sheet) is mostly 40-60%, so the higher slabs are the owner's own view.")

PRODUCT_SEED = [
    ("Home Loan", None, None, 65, 80, 30, "ROI blank = median of the HL_PURCHASE rows. FOIR cap, LTV and tenure are the app's long-standing conservative values; edit if your policy differs. RBI LTV: 90% up to Rs 30 lakh, 80% Rs 30-75 lakh, 75% above."),
    ("LAP", None, None, 60, 65, 20, "ROI blank = median of the LAP rows. Lenders publish LTV of about 60-75%; 65 is kept as the conservative figure."),
    ("Personal Loan", None, None, 55, 0, 5, "ROI blank = median of the PL rows. Many lenders allow 6-7 years; 5 is kept so eligibility is not over-stated."),
    ("Business Loan", None, None, 55, 0, 5, "ROI blank = median of the UBL rows. Most unsecured business loans run 3-5 years."),
]

META_SEED = {
    "benchmark_title": "loaniq Quarterly Bank and NBFC Lending Benchmark",
    "as_of_date": "2026-12-04",
    "repo_rate_pct": "6.00",
    "repo_rate_note": ("RBI raised the repo rate by 50 bps to 6.00% on 4 Dec 2026 (from 5.50%, itself raised on 7 Oct 2026). Source: Business Standard "
                       "report of 4 Dec 2026, also carried by Upstox, Sentinel Assam and ETV Bharat; RBI's own press release was not read. Verify on rbi.org.in."),
    "rate_timing_note": ("Lender rates were read from lender and comparison pages between Oct and 4 Dec 2026. Most predate the December "
                         "repo hike, so floating rates tied to the repo rate may be about 0.50% higher after the next reset."),
    "disclaimer": ("Indicative figures from published or advertised sources, for comparison only. The rate, fee and loan amount a customer gets "
                   "depend on credit score, income, loan size and lender policy. Confirm with the lender before relying on any figure."),
    "prepared_by": "loaniq owner (research compiled 4-5 Dec 2026)",
    "next_review_due": "2027-03-01",
}


def _read_csv(path: Path, cols: list[str]) -> pd.DataFrame:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return pd.DataFrame([{c: r.get(c, "") for c in cols} for r in rows], columns=cols)


def seed(research_dir: Path, out: Path) -> None:
    lend = pd.concat([_read_csv(research_dir / n, bs.LENDER_COLS) for n in
                      ("home_loans.csv", "loan_against_property.csv", "personal_loans.csv", "business_loans.csv")], ignore_index=True)
    products = pd.DataFrame(PRODUCT_SEED, columns=bs.PRODUCT_BENCH_COLS)
    foir_norms = pd.DataFrame([(c, s, p, b, n, FOIR_NORM_NOTE) for c, s, p, b, n in FOIR_NORMS_SEED], columns=bs.FOIR_NORM_COLS)
    ev = _read_csv(research_dir / "foir_income_norms.csv", bs.FOIR_EVIDENCE_COLS)
    rules = _read_csv(research_dir / "macro_rules.csv", bs.RULE_COLS)
    # the 4 Dec vote is reported two ways; show it as a conflict instead of picking one
    m = rules["key"] == "last_mpc_vote"
    rules.loc[m, "value"] = "Reported as unanimous by Business Standard; 5-1 by Upstox and Sentinel Assam (conflict, confirm in the RBI minutes)"
    rules.loc[m, "confidence"] = "unverified"
    bs.write_workbook(out, meta=META_SEED, lenders=lend, products=products, foir_norms=foir_norms, foir_evidence=ev, rules=rules)
    print(f"wrote {out} ({len(lend)} lender rows, {len(foir_norms)} FOIR norms, {len(ev)} evidence rows, {len(rules)} rules)")


# ------------------------------------------------------------------ PDF

def pdf_text(s) -> str:
    """Helvetica has no rupee sign or fancy dashes: swap them for plain text so nothing prints as a box."""
    t = str(s or "")
    for a, b in (("₹", "Rs "), ("–", "-"), ("—", "-"), ("‘", "'"), ("’", "'"), ("“", '"'),
                 ("”", '"'), ("≥", ">="), ("≤", "<="), (" ", " "), ("→", "->")):
        t = t.replace(a, b)
    return t.encode("latin-1", "ignore").decode("latin-1")


def _p(text, style):
    from reportlab.platypus import Paragraph
    return Paragraph(escape(pdf_text(text)), style)


def build_pdf(bm: bs.Benchmarks, out: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import BaseDocTemplate, Frame, PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle

    navy, teal = colors.HexColor("#012D5D"), colors.HexColor("#01BAA6")
    conf_col = {"verified": colors.HexColor("#0B7A3B"), "likely": colors.HexColor("#8A5A00"), "unverified": colors.HexColor("#B3261E")}
    base = ParagraphStyle("b", fontName="Helvetica", fontSize=8.5, leading=11, alignment=TA_LEFT)
    cell = ParagraphStyle("c", parent=base, fontSize=6.8, leading=8.2)
    cellb = ParagraphStyle("cb", parent=cell, fontName="Helvetica-Bold")
    head = ParagraphStyle("h", parent=cell, fontName="Helvetica-Bold", textColor=colors.white)
    h1 = ParagraphStyle("h1", parent=base, fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=navy)
    h2 = ParagraphStyle("h2", parent=base, fontName="Helvetica-Bold", fontSize=13, leading=16, textColor=navy, spaceBefore=4, spaceAfter=4)
    small = ParagraphStyle("s", parent=base, fontSize=7.5, leading=9.5, textColor=colors.HexColor("#444444"))

    d = bm.as_of
    as_of_txt = f"{d.day} {d:%b %Y}" if d else "date not set"
    pb = bs.product_benchmarks(bm)
    page_w, page_h = landscape(A4)
    margin = 26

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#555555"))
        canvas.drawString(margin, 14, pdf_text(f"loaniq benchmark | as of {as_of_txt} | indicative: verify with the lender before relying on any figure"))
        canvas.drawRightString(page_w - margin, 14, f"Page {doc.page}")
        canvas.setFillColor(teal)
        canvas.rect(margin, page_h - 18, page_w - 2 * margin, 2.2, stroke=0, fill=1)
        canvas.restoreState()

    doc = BaseDocTemplate(str(out), pagesize=landscape(A4), leftMargin=margin, rightMargin=margin, topMargin=26, bottomMargin=26,
                          title="loaniq Quarterly Bank and NBFC Lending Benchmark", author="loaniq")
    doc.addPageTemplates([PageTemplate(id="p", frames=[Frame(margin, 24, page_w - 2 * margin, page_h - 52, id="f")], onPage=footer)])
    usable = page_w - 2 * margin
    story = []

    # ---- page 1: summary
    story += [Paragraph(escape(pdf_text(bm.meta.get("benchmark_title", "loaniq Lending Benchmark"))), h1),
              _p(f"Benchmark as of {as_of_txt}", h2),
              _p(f"RBI repo rate: {bm.repo_rate_pct:.2f}%. {bm.meta.get('repo_rate_note', '')}", base),
              Spacer(1, 4), _p(bm.meta.get("rate_timing_note", ""), base), Spacer(1, 4),
              _p(bm.meta.get("disclaimer", ""), small), Spacer(1, 8)]
    rows = [[_p(t, head) for t in ("Product", "Typical ROI (median of trusted lenders)", "FOIR cap used", "LTV used", "Max tenure used", "Lenders counted", "Source of ROI")]]
    for app_name, label in (("Home Loan", "Home loan (purchase)"), ("LAP", "Loan against property"), ("Personal Loan", "Personal loan"), ("Business Loan", "Business loan (unsecured)")):
        r = pb[app_name]
        rows.append([_p(label, cellb), _p(f"{r['roi_min_benchmark_pct']:.2f}% - {r['roi_max_benchmark_pct']:.2f}% p.a.", cell), _p(f"{r['foir_benchmark_pct']}%", cell),
                     _p(f"{r['ltv_benchmark_pct']}%" if r["ltv_benchmark_pct"] else "n/a (unsecured)", cell), _p(f"{r['max_tenure_benchmark_yrs']} yrs", cell),
                     _p(str(r["lenders_counted"]), cell), _p(r["basis"]["roi_min_benchmark_pct"], cell)])
    t = Table(rows, colWidths=[usable * x for x in (0.17, 0.22, 0.09, 0.10, 0.10, 0.10, 0.22)], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), navy), ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#B8C2CC")),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F7FA")])]))
    story += [t, Spacer(1, 10)]
    cnt = Counter(bm.lenders["confidence"])
    stale = int(bm.lenders["stale"].sum())
    story += [_p("How to read this report", h2),
              _p(f"verified = read on the lender's own official page ({cnt.get('verified', 0)} rows). likely = comparison site or an older official page ({cnt.get('likely', 0)} rows). "
                 f"unverified = conflicting or missing sources ({cnt.get('unverified', 0)} rows). An asterisk after a date means the source is more than {bs.STALE_AFTER_DAYS} days older than the benchmark date ({stale} rows). "
                 "n/a means the lender does not publish the figure or the sources conflict; nothing has been estimated to fill a gap.", base),
              Spacer(1, 4),
              _p("Rates shown are advertised starting rates and ranges; a customer's rate depends on credit score, income, loan size and lender policy. "
                 "RBI's prepayment directions give nil foreclosure charges on floating-rate loans to individuals sanctioned or renewed from 1 Jan 2026; fixed-rate loans and loans to companies follow each lender's own policy.", base),
              PageBreak()]

    # ---- product pages
    widths = [usable * x for x in (0.13, 0.05, 0.08, 0.05, 0.16, 0.17, 0.17, 0.06, 0.07, 0.06)]
    for prod in bs.PRODUCTS:
        sub = bm.lenders[bm.lenders["product"] == prod]
        if sub.empty:
            continue
        story.append(_p(f"{bs.PRODUCT_LABEL[prod]} - banks and NBFC / HFCs (as of {as_of_txt})", h2))
        rows = [[_p(t_, head) for t_ in ("Lender", "Type", "ROI % p.a.", "LTV %", "Processing fee", "Foreclosure (floating, individual)", "Part-payment", "Max tenure", "As of", "Conf.")]]
        for _, r in sub.iterrows():
            conf = r["confidence"]
            conf_style = ParagraphStyle("cc", parent=cellb, textColor=conf_col.get(conf, colors.black))
            ltv = "n/a" if pd.isna(r["ltv_max_pct"]) else f"{r['ltv_max_pct']:g}"
            ten = "n/a" if pd.isna(r["max_tenure_yrs"]) else f"{r['max_tenure_yrs']:g} yrs"
            pf = bs.short(r["pf_note"], 95) or bs.fmt_range(r["pf_min"], r["pf_max"])
            rows.append([_p(r["lender"], cellb), _p(r["lender_type"], cell), _p(bs.fmt_range(r["roi_min_pct"], r["roi_max_pct"], ""), cell), _p(ltv, cell),
                         _p(pf, cell), _p(bs.compact_rule(r["foreclosure_floating_individual"], 95) or "n/a", cell), _p(bs.compact_rule(r["part_payment_rule"], 100) or "n/a", cell),
                         _p(ten, cell), _p((r["as_of_date"] or "n/a") + ("*" if r["stale"] else ""), cell), _p(conf, conf_style)])
        t = Table(rows, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), navy), ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#B8C2CC")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                               ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F7FA")])]))
        story += [t, PageBreak()]

    # ---- FOIR page
    story.append(_p("FOIR norms used by loaniq calculators (percent of monthly income)", h2))
    rows = [[_p(x, head) for x in ("Borrower", "Income slab / method", "Product", "Banks", "NBFC / HFC")]]
    for _, r in bm.foir_norms.iterrows():
        rows.append([_p(r["borrower_category"], cell), _p(r["slab"], cell), _p(r["product"], cell), _p(f"{r['bank_foir_pct']:g}%", cell), _p(f"{r['nbfc_foir_pct']:g}%", cell)])
    t = Table(rows, colWidths=[usable * x for x in (0.22, 0.22, 0.2, 0.18, 0.18)], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), navy), ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#B8C2CC")),
                           ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F7FA")])]))
    story += [t, Spacer(1, 6),
              _p("These are the owner's underwriting norms. Lenders that publish a FOIR mostly quote 40-60% of income; no lender found publishes FOIR by income slab. "
                 "The published figures and their sources are in the FOIR_Evidence sheet of loaniq_benchmarks.xlsx.", small), PageBreak()]

    # ---- RBI rules page(s)
    story.append(_p("RBI rules and rate environment", h2))
    for title, sub in bs.rules_grouped(bm):
        story.append(_p(title, ParagraphStyle("g", parent=cellb, fontSize=8.5, leading=10, textColor=teal, spaceBefore=4)))
        rows = [[_p(x, head) for x in ("Item", "Value", "As of", "Confidence")]]
        for _, r in sub.iterrows():
            rows.append([_p(str(r["key"]).replace("_", " "), cell), _p(bs.short(r["value"], 230) or "n/a", cell), _p(r["as_of_date"], cell), _p(r["confidence"], cell)])
        t = Table(rows, colWidths=[usable * x for x in (0.28, 0.52, 0.10, 0.10)], repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), navy), ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#B8C2CC")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F7FA")])]))
        story += [t, Spacer(1, 4)]
    story.append(PageBreak())

    # ---- sources
    story.append(_p("Sources and limits", h2))
    doms = Counter(re.sub(r"^https?://(www\.)?", "", u).split("/")[0] for u in bm.lenders["source_url"] if u)
    story.append(_p("Pages used (number of lender rows that cite each site): " + "; ".join(f"{k} ({v})" for k, v in doms.most_common(40)), base))
    story += [Spacer(1, 6), _p("Known limits: many lender sites block automated reading, so several rows rest on comparison sites; construction-loan terms are rarely published separately; "
                               "processing fees are quoted as percentages or rupee slabs and are not always comparable; part-payment minimums are seldom published. "
                               "Update the workbook each quarter and rebuild this report with: python build_benchmark.py pdf.", base)]
    doc.build(story)
    print(f"wrote {out}")


# ------------------------------------------------------------------ cli

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="loaniq benchmark tools")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s1 = sub.add_parser("seed"); s1.add_argument("research_dir"); s1.add_argument("--out", default=str(HERE / bs.WORKBOOK_NAME))
    s2 = sub.add_parser("pdf"); s2.add_argument("--xlsx", default=str(HERE / bs.WORKBOOK_NAME)); s2.add_argument("--out", default=str(HERE / bs.PDF_NAME))
    s3 = sub.add_parser("check"); s3.add_argument("--xlsx", default=str(HERE / bs.WORKBOOK_NAME))
    a = ap.parse_args(argv)
    if a.cmd == "seed":
        seed(Path(a.research_dir), Path(a.out)); return 0
    try:
        bm = bs.read_workbook(a.xlsx)
    except bs.BenchmarkError as exc:
        print(f"PROBLEM: {exc}"); return 2
    if a.cmd == "check":
        print(f"{bm.label}; repo {bm.repo_rate_pct:.2f}%; {len(bm.lenders)} lender rows; {len(bm.foir_norms)} FOIR norms; {len(bm.rules)} rules")
        for w in bm.warnings:
            print("  -", w)
        print("OK: nothing the app would ignore." if not bm.warnings else f"{len(bm.warnings)} item(s) to fix (the app skips them).")
        return 0 if not bm.warnings else 1
    build_pdf(bm, Path(a.out)); return 0


if __name__ == "__main__":
    sys.exit(main())
