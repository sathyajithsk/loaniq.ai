# loaniq (December 2026 release)

Streamlit app for Indian loan seekers. Nothing from your earlier progress was removed; every module is still here and now works.

| Module | What it does |
|---|---|
| **Finance IQ** | Soft eligibility (the main feature) and Hard eligibility, with lead capture |
| **Credit IQ** | CIBIL check: enter the score you know, or get an *estimated* band (clearly labelled, never a bureau pull) |
| **Calculators** | EMI, LTV (home loans by RBI limits; loan against property by property type), Amortisation schedule with Excel / CSV download, Affordability, Part-payment, Balance transfer, Compare tenures |
| **Banking IQ** | Bank-statement PDF analyser |
| **Market Watch** | Bank and NBFC benchmark for home loan (purchase and construction), loan against property, personal loan and business loan. Every figure carries its date, source link and a confidence label. Editable (see below) |
| **Doc IQ**, **Loan Profiler** | Document checklist, collateral and savings fit |
| **Help & Support** | Demo page: contact cards, FAQs, call-back form, privacy points. Edit the words in `loaniq_support.py` |

## How the pages are laid out
- **Welcome page:** a 4 x 2 grid of round pastel icon buttons, one for each module, under the main button.
- **Every other page:** a round **home** icon and a round **menu** icon (both icon-only, top left, same teal style). The menu opens a left-hand pane with the eight round module icons; it closes by itself when you pick one or tap outside it. The open module has a teal ring.
- **Form pages:** the progress bar stays pinned at the top while the customer scrolls and fills the form.
- **Browser tab icon:** the "q" from the logo (a browser may keep the old icon cached; hard-refresh with Ctrl+F5 or close and reopen the tab).

The logo is locked: `assets/loaniq-logo-master.png` is your uploaded file, byte for byte. The app checks it at start-up and the test `tests/test_brand_lock.py` fails if it ever changes.

## The benchmark: how to update it (every quarter, or when RBI moves the repo rate)
Everything lives in **`loaniq_benchmarks.xlsx`**. Open it in Excel and edit:
- **Meta**: the as-of date, repo rate and the disclaimer text.
- **Lenders**: one row per lender and product (ROI min/max, LTV, processing fee, foreclosure, part-payment, tenure, date, source link, confidence). Leave a cell **blank** when a figure is not published; the app shows "n/a" and never invents one.
- **Product_Benchmarks**: the four numbers the calculators use. Leave the ROI cells **blank** and the app uses the median of the verified and likely lender rows; type a number to override it.
- **FOIR_Norms**: your income-slab FOIR table used by the calculators. **FOIR_Evidence** and **RBI_Rules** are shown on the Market Watch page for information.

Then, on your computer, in the project folder:
1. `python build_benchmark.py check` (lists any cell the app would ignore; it never crashes on a bad cell).
2. `python build_benchmark.py pdf` (rebuilds `loaniq_quarterly_bank_nbfc_benchmarks.pdf` from the workbook).
3. Upload both files to GitHub. The app picks them up within an hour, or press **Reload** on the Market Watch page.

If the workbook is missing or damaged, the app falls back to its built-in baseline and the owner sees a warning; visitors never see an error.
Honest limits of the shipped data: the rates were collected on 4 Dec 2026 and mostly pre-date the RBI repo hike of that day, many fee and LTV cells are blank on purpose, construction-loan rows are mostly unverified, and your own FOIR slab norms are higher than the 40-60% lenders publish. The research report lists every conflict.

## Put it online (full steps are in the deployment guide Doc)
1. Make a **private** GitHub repository and upload everything in this folder (not `.streamlit/secrets.toml`; it is in `.gitignore`).
2. Streamlit Community Cloud -> New app -> pick the repo, branch `main`, main file `app.py`, Advanced settings -> Python 3.12.
3. In the app's **Secrets** box paste the contents of `.streamlit/secrets.toml.example` and fill in `LOANIQ_OWNER_PIN` (8+ characters), `LOANIQ_GSHEET_ID` and `GOOGLE_SERVICE_ACCOUNT_JSON`.
4. Point your GoDaddy domain at the app (guide explains forwarding).

## Owner area and the private Google Sheet
- The owner vault is **hidden from visitors**. It appears only when the address ends with `?owner=1` (for example `https://your-app.streamlit.app/?owner=1`) **and** the PIN is typed correctly. Bookmark that address on your own devices. The PIN must be **8 or more characters**: a shorter PIN switches the vault off and the `?owner=1` page tells you so. Wrong tries are limited (5 per visitor session, 30 for the whole site, per 15 minutes). When you open the vault it also lists any cells in `loaniq_benchmarks.xlsx` that were ignored, so a typo in the benchmark sheet is never silent.
- Leads are written to a private Google Sheet (tabs: **Leads**, **Dashboard**, **Recent leads**, **Setup**). The Sheet belongs to your Google account and is shared with nobody. The only extra person who may have access is the **service account** (a robot login) that lets the app add rows: share the Sheet with its `client_email` as Editor and with no one else.
- Setup steps are written on the Sheet's **Setup** tab. In short: create a service account in Google Cloud, enable the Sheets and Drive APIs, download its JSON key, share the Sheet with its `client_email`, then put `LOANIQ_GSHEET_ID` and `GOOGLE_SERVICE_ACCOUNT_JSON` in the Streamlit **Secrets** box (never in GitHub).
- Inside the vault the **Google Sheet connection check** tells you what is missing and shows the address to share with. The vault also shows lead counts, a seven-day count, consent rate and breakdowns by stage, product, source and status.
- Leads hold names and mobile numbers. Share the Sheet only with people who need it, and delete a person's rows if they ask under the DPDP Act.

## Leads
Leads are always written to a local SQLite file first, then to Google Sheets if configured. On Streamlit Community Cloud the local file is wiped whenever the app restarts, so **set up Google Sheets before you advertise the app**.

## Checks (developer only; the `tests/` folder is NOT for GitHub)
Run from the project folder:
- `python app.py --test` (the app's own self-tests)
- `python tests/smoke_app.py` (every page and flow, 300 checks)
- `python tests/test_benchmark_store.py` and `python tests/test_no_workbook.py` (the benchmark workbook, damaged and missing cases)
- `python tests/e2e_500.py` (500 test applicants through the real form)
- `python tests/security_probe.py`, `python tests/fuzz_invariants.py 3000`, `python tests/test_tools.py`, `python tests/test_brand_lock.py`
- `python tests/audit_ui.py` (Chromium layout audit at 320 / 360 / 390 / 768 / 1280 px; needs `pip install playwright` and `playwright install chromium`)

## Known limits
- The tests use a stand-in for Streamlit, so Streamlit's own widgets (drop-downs, the round menu button and the left pane, sticky progress bar, download buttons) were not drawn by a real browser here. Open every page once on a phone and a laptop after you deploy.
- Credit IQ never reads your credit report. Its band is an estimate from the facts typed in. The free official report is at cibil.com/freecibilscore.
- LTV for loan against property uses typical lender ranges (lenders decide; there is no RBI ceiling). Plot values are rough guides.
- Only an SMS OTP stops fake mobile numbers. The look-alike checks catch lazy fakes only.
