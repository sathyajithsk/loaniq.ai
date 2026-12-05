"""
loaniq_brand.py - the loaniq look, in one place (pure Python, no Streamlit import).

Design tokens use three layers (design-system skill):
    primitive  ->  raw brand values sampled from the locked logo (navy #012D5D, teal #01BAA6)
    semantic   ->  purpose names (--lq-bg, --lq-accent, --lq-text ...)
    component  ->  per-component values (--lq-card-bg, --lq-btn-bg ...)
Everything in the app that needs a colour should use the CSS variable, never a new hex.

IDENTITY LOCK: assets/loaniq-logo-master.png is the logo exactly as supplied. Its SHA-256 is pinned below, and every asset
(trimmed, 1x, 2x, favicon) is a pixel crop / resize of it - never redrawn or recoloured. tests/test_brand_lock.py enforces it.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import quote

# --- primitive tokens (sampled from the logo pixels) -----------------------------------------------------------------
NAVY = "#012D5D"        # "loan" in the logo
TEAL = "#01BAA6"        # "iq" in the logo
WHITE = "#FFFFFF"
NAVY_DEEP = "#021F42"   # darker step of the same navy, for the page background
NAVY_MID = "#03274A"    # Streamlit theme background (config.toml)
TEAL_INK = "#00695F"    # darker teal for TEXT on white (6.6:1); the brand teal is for large shapes and dark backgrounds
TEAL_SOFT = "#7FE3D6"   # light teal for small text on navy

LOGO_MASTER_SHA256 = "4071b1ec772ab11acfe4a3ca660830429b23efd24801117ee935f769de8e3cc1"
LOGO_MASTER_NAME = "loaniq-logo-master.png"


def logo_sha256(assets_dir: Path) -> str | None:
    p = Path(assets_dir) / LOGO_MASTER_NAME
    if not p.exists():
        return None
    return hashlib.sha256(p.read_bytes()).hexdigest()


def verify_logo(assets_dir: Path) -> tuple[bool, str]:
    """(ok, message). Never raises. The app logs a warning on failure; the tests fail."""
    got = logo_sha256(assets_dir)
    if got is None:
        return False, f"{LOGO_MASTER_NAME} is missing from assets/"
    if got != LOGO_MASTER_SHA256:
        return False, "assets/loaniq-logo-master.png differs from the locked logo"
    return True, "logo master matches the locked file"


# --- favicon: the "q" of the logo on its own -------------------------------------------------------------------------
def favicon_from_master(master_path, size: int = 256):
    """Browser-tab icon = the teal "q" cut straight out of the locked logo (no "i", never redrawn or recoloured),
    centred on a white rounded square so it reads on light and dark tab bars. Returns an RGBA PIL image."""
    from PIL import Image, ImageDraw
    import numpy as np
    im = Image.open(master_path).convert("RGBA")
    arr = np.array(im).astype(int)
    r, g, b, a = arr[..., 0], arr[..., 1], arr[..., 2], arr[..., 3]
    teal = (g - r > 60) & (b - r > 50) & (a > 128)          # teal letters only ("iq"); "loan" is navy and is ignored
    cols = set(np.where(teal.any(axis=0))[0].tolist())
    end = max(cols)
    k = im.width / 3840.0                                    # the pixel thresholds below were tuned on the 3840px master
    max_gap, m = max(2, round(12 * k)), max(2, round(14 * k))
    x0, x, gap = end, end, 0
    while x >= 0:                                            # walk left from the last teal column to the gap before the "q"
        if x in cols:
            x0, gap = x, 0
        else:
            gap += 1
            if gap > max_gap:
                break
        x -= 1
    rows = np.where(teal[:, x0:end + 1].any(axis=1))[0]
    crop = im.crop((x0 - m, int(rows.min()) - m, end + 1 + m, int(rows.max()) + 1 + m))
    flat = Image.new("RGBA", crop.size, (255, 255, 255, 255))
    flat.alpha_composite(crop)
    inner = int(size * 0.66)
    sc = inner / max(flat.size)
    q = flat.resize((max(1, round(flat.size[0] * sc)), max(1, round(flat.size[1] * sc))), Image.LANCZOS)
    box = Image.new("RGBA", (size, size), (255, 255, 255, 255))
    box.paste(q, ((size - q.size[0]) // 2, (size - q.size[1]) // 2))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=int(size * 0.22), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(box, (0, 0), mask)
    return out


# --- the eight features, shown everywhere as the same round pastel buttons (as in the first loaniq build) -------------
FEATURES = [  # key, icon, short name, one-line hint, pastel fill
    ("finance_iq", "\u26a1", "Finance IQ", "Loan eligibility check", "#CCFBF1"),
    ("banking_iq", "\U0001F3E6", "Banking IQ", "Bank statement analyzer", "#E0F2FE"),
    ("credit_iq", "\U0001F4CA", "Credit IQ", "CIBIL check and readiness", "#EDE9FE"),
    ("doc_iq", "\U0001F4CB", "Doc IQ", "Document checklist", "#FFEDD5"),
    ("loan_profiler", "\U0001F9ED", "Loan Profiler", "Collateral and savings fit", "#FCE7F3"),
    ("market_watch", "\U0001F4C8", "Market Watch", "Top banks and NBFCs", "#CFFAFE"),
    ("loan_calculators", "\U0001F9EE", "Calculators", "EMI, LTV, amortisation", "#FEF9C3"),
    ("help_support", "\U0001F4AC", "Help & Support", "Questions and call-back", "#E0E7FF"),
]


def feature_css() -> str:
    """Pastel fill per feature for the welcome grid (wf_), the page strip (fn_) and the active strip button (fnon_)."""
    rules = []
    for key, _ico, _name, _hint, fill in FEATURES:
        for pre in ("wf_", "fn_", "fnon_"):
            rules.append(f'.stApp .st-key-{pre}{key} .stButton button,[role="dialog"] .st-key-{pre}{key} .stButton button{{background:{fill} !important}}')
    return "\n".join(rules)


# --- signature background --------------------------------------------------------------------------------------------
# Concentric rings echo the round letterforms (o, a, Q) and a solid dot echoes the dot of the "i". Teal on navy, very quiet.
_RINGS_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="900" height="900" viewBox="0 0 900 900" fill="none">'
    '<g stroke="#01BAA6" stroke-width="2">'
    '<circle cx="450" cy="450" r="430" stroke-opacity=".10"/>'
    '<circle cx="450" cy="450" r="340" stroke-opacity=".12"/>'
    '<circle cx="450" cy="450" r="250" stroke-opacity=".15"/>'
    '<circle cx="450" cy="450" r="160" stroke-opacity=".18"/>'
    '</g>'
    '<circle cx="450" cy="450" r="64" fill="#01BAA6" fill-opacity=".10"/>'
    '<circle cx="716" cy="206" r="16" fill="#01BAA6" fill-opacity=".55"/>'
    '</svg>'
)
RINGS_DATA_URI = "data:image/svg+xml;utf8," + quote(_RINGS_SVG, safe="/:=,;()-. ")

_WATERMARK_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="640" viewBox="0 0 640 640" fill="none">'
    '<g stroke="#FFFFFF" stroke-width="2"><circle cx="320" cy="320" r="300" stroke-opacity=".05"/>'
    '<circle cx="320" cy="320" r="210" stroke-opacity=".06"/><circle cx="320" cy="320" r="120" stroke-opacity=".07"/></g>'
    '</svg>'
)
WATERMARK_DATA_URI = "data:image/svg+xml;utf8," + quote(_WATERMARK_SVG, safe="/:=,;()-. ")


def tokens_css() -> str:
    """The :root variables. Semantic names only are used by components."""
    return f"""
:root{{
  /* primitive */
  --lq-navy:{NAVY}; --lq-navy-deep:{NAVY_DEEP}; --lq-navy-mid:{NAVY_MID}; --lq-teal:{TEAL}; --lq-white:{WHITE};
  --lq-teal-ink:{TEAL_INK}; --lq-teal-soft:{TEAL_SOFT};
  /* semantic */
  --lq-bg:var(--lq-navy-deep); --lq-surface:rgba(255,255,255,.06); --lq-surface-2:rgba(255,255,255,.10);
  --lq-line:rgba(255,255,255,.14); --lq-text:#FFFFFF; --lq-text-2:#C9DCEC; --lq-text-3:#9DB6CC;
  --lq-accent:var(--lq-teal); --lq-accent-text:var(--lq-teal-soft); --lq-ink:var(--lq-navy);
  --lq-ok:#34D399; --lq-warn:#FBBF24; --lq-bad:#F87171;
  /* component */
  --lq-radius:18px; --lq-radius-sm:12px; --lq-pad:22px; --lq-gap:1.15rem;
  --lq-card-bg:var(--lq-surface); --lq-card-line:var(--lq-line);
  --lq-focus:0 0 0 3px rgba(1,186,166,.55);
}}
"""


def background_css() -> str:
    """Signature background: deep-navy gradient, teal glow top-right, quiet ring motif, soft light bottom-left."""
    return f"""
.stApp,[data-testid="stAppViewContainer"]{{
  background-color:var(--lq-navy-deep) !important;
  background-image:
    url("{RINGS_DATA_URI}"),
    url("{WATERMARK_DATA_URI}"),
    radial-gradient(70vw 50vh at 100% -5%, rgba(1,186,166,.24) 0%, rgba(1,186,166,0) 70%),
    radial-gradient(55vw 45vh at -5% 105%, rgba(56,189,248,.10) 0%, rgba(56,189,248,0) 70%),
    linear-gradient(162deg,#021A38 0%,#012D5D 56%,#03274A 100%) !important;
  background-repeat:no-repeat,no-repeat,no-repeat,no-repeat,no-repeat !important;
  background-position:right -260px top 60px, left -220px bottom 30px, 0 0, 0 0, 0 0 !important;
  background-size:760px 760px, 560px 560px, auto, auto, auto !important;
  background-attachment:fixed !important;
}}
[data-testid="stHeader"]{{background:transparent !important}}
@media (max-width:768px){{
  .stApp,[data-testid="stAppViewContainer"]{{
    background-position:right -330px top 40px, left -300px bottom 10px, 0 0, 0 0, 0 0 !important;
    background-size:560px 560px, 420px 420px, auto, auto, auto !important;
  }}
}}
@media print{{ .stApp,[data-testid="stAppViewContainer"]{{background:#FFFFFF !important}} }}
"""


def layout_css() -> str:
    """Calmer rhythm: one narrow reading column, grouped sections, labels sitting on their inputs, quieter cards."""
    return """
/* ---------- layout rhythm ---------- */
.block-container{padding-top:.7rem !important;padding-bottom:3.2rem !important;max-width:1020px !important}
[data-testid="stVerticalBlock"]{gap:var(--lq-gap)}
[data-testid="stColumn"] [data-testid="stVerticalBlock"]{gap:.55rem}
h3,.stMarkdown h3{font-size:1.32rem !important;font-weight:800 !important;letter-spacing:-.01em;margin:.2rem 0 .1rem !important}
.stCaption,[data-testid="stCaptionContainer"]{color:var(--lq-text-3) !important;line-height:1.5 !important}

/* labels sit right on top of their input (the app writes the label as a separate line above each box).
   Streamlit gives markdown its own bottom margins, so they are zeroed here and a small positive gap is set instead:
   the input can then never cover its label. */
[data-testid="stElementContainer"]:has(.req-star),[data-testid="stElementContainer"]:has(.lq-lab),
.element-container:has(.req-star),.element-container:has(.lq-lab){margin-bottom:-.15rem !important;overflow:visible !important}
.stMarkdown:has(.req-star),.stMarkdown:has(.lq-lab),
[data-testid="stMarkdownContainer"]:has(.req-star),[data-testid="stMarkdownContainer"]:has(.lq-lab){margin-bottom:0 !important;padding-bottom:0 !important;overflow:visible !important}
.stApp [data-testid="stMarkdownContainer"] p,.stApp [data-testid="stCaptionContainer"]{overflow-wrap:anywhere}
.stMarkdown:has(.req-star) p,.stMarkdown:has(.lq-lab) p{font-size:.88rem !important;font-weight:600 !important;color:var(--lq-text-2) !important;
  margin:0 0 .1rem !important;padding:0 !important;line-height:1.45 !important}
[data-testid="stElementContainer"]:has(.req-star):not(:has(a,button,input,select,textarea)),[data-testid="stElementContainer"]:has(.lq-lab):not(:has(a,button,input,select,textarea)),
.element-container:has(.req-star):not(:has(a,button,input,select,textarea)),.element-container:has(.lq-lab):not(:has(a,button,input,select,textarea)){position:relative;z-index:2;pointer-events:none}
.stMarkdown:has(.req-star) .req-star,.stMarkdown:has(.lq-lab) .req-star{font-size:1.05rem !important;line-height:1 !important;margin-left:3px !important;vertical-align:baseline !important}

/* ---------- identity-lock logo card (logo is always on pure white, never recoloured) ---------- */
.lq-topbar-card.lq-slim{height:70px !important;min-height:70px !important;padding:8px 1rem !important;border-radius:16px !important;margin-bottom:.6rem !important}
.lq-topbar-card.lq-slim .lq-identity-lock{max-height:50px !important}
.lq-topbar-card.lq-slim .lq-logo-img{max-height:48px !important}
.lq-topbar-card{border-radius:20px !important;box-shadow:0 10px 30px rgba(0,0,0,.28) !important}

/* ---------- section header used inside long forms ---------- */
.lq-sec{display:flex;align-items:center;gap:12px;margin:1.9rem 0 .35rem;padding-top:1.1rem;border-top:1px solid var(--lq-line)}
.lq-sec.first{margin-top:.9rem;padding-top:0;border-top:0}
.lq-sec-n{flex:none;width:30px;height:30px;border-radius:50%;background:var(--lq-teal);color:var(--lq-navy) !important;font-weight:800;font-size:.9rem;display:flex;align-items:center;justify-content:center}
.lq-sec-t{font-weight:800;font-size:1.08rem;color:#fff !important;line-height:1.2}
.lq-sec-s{font-size:.84rem;color:var(--lq-text-3) !important;line-height:1.35;margin-top:2px}

/* ---------- welcome hero ---------- */
.lq-hero{position:relative;overflow:hidden;border-radius:24px;padding:clamp(22px,4vw,40px);margin:.2rem 0 1.1rem;
  background:linear-gradient(135deg,rgba(255,255,255,.10),rgba(255,255,255,.03));border:1px solid var(--lq-line);
  box-shadow:0 18px 50px rgba(0,0,0,.30)}
.lq-hero::after{content:"";position:absolute;right:-90px;top:-90px;width:320px;height:320px;border-radius:50%;
  border:2px solid rgba(1,186,166,.35);box-shadow:0 0 0 42px rgba(1,186,166,.06),0 0 0 84px rgba(1,186,166,.035);pointer-events:none}
.lq-eyebrow{font-size:.78rem;font-weight:800;letter-spacing:.12em;text-transform:uppercase;color:var(--lq-accent-text) !important}
.lq-h1{font-size:clamp(1.7rem,4.6vw,2.55rem);font-weight:800;line-height:1.12;letter-spacing:-.02em;margin:.55rem 0 .7rem;color:#fff !important;max-width:18ch;text-wrap:balance}
.lq-lead{font-size:clamp(.98rem,2.2vw,1.1rem);line-height:1.55;color:var(--lq-text-2) !important;max-width:52ch;margin:0 0 1rem}
.lq-chips{display:flex;flex-wrap:wrap;gap:8px}
.lq-chip{font-size:.82rem;font-weight:600;color:#E8F7F5 !important;background:rgba(1,186,166,.14);border:1px solid rgba(1,186,166,.38);border-radius:999px;padding:6px 12px;white-space:nowrap}
.lq-label-sm{font-size:.78rem;font-weight:800;letter-spacing:.12em;text-transform:uppercase;color:var(--lq-text-3) !important;margin:1.5rem 0 .15rem}

/* primary call-to-action on the welcome page */
.st-key-welcome_cta button{min-height:60px !important;font-size:1.12rem !important;font-weight:800 !important;border-radius:16px !important;
  background:var(--lq-teal) !important;border:0 !important;box-shadow:0 12px 28px rgba(1,186,166,.32) !important}
.st-key-welcome_cta button p{color:var(--lq-navy) !important;font-weight:800 !important;font-size:1.12rem !important}
.st-key-welcome_cta button:hover{filter:brightness(1.07);transform:translateY(-1px)}

/* tool cards: the whole card is one button, so there is one clear thing to tap */
.stApp [class*="st-key-tool_"] .stButton button[kind]{width:100% !important;min-height:70px !important;justify-content:flex-start !important;text-align:left !important;
  padding:12px 16px !important;border-radius:var(--lq-radius-sm) !important;background:var(--lq-surface) !important;border:1px solid var(--lq-line) !important;box-shadow:none !important}
.stApp [class*="st-key-tool_"] .stButton button[kind] p{color:#fff !important;font-weight:700 !important;font-size:1rem !important;text-align:left !important}
.stApp [class*="st-key-tool_"] .stButton button[kind]:hover{border-color:var(--lq-teal) !important;background:var(--lq-surface-2) !important}
.stApp [class*="st-key-tool_"] [data-testid="stCaptionContainer"]{margin-top:-.2rem;padding:0 .35rem}
.stApp [class*="st-key-quick_"] .stButton button[kind]{background:transparent !important;border:1px solid rgba(255,255,255,.35) !important;min-height:48px !important}
.stApp [class*="st-key-quick_"] .stButton button[kind] p{color:#fff !important;font-weight:700 !important}

/* slim header row on inner pages */
.stApp [data-testid="stPopover"]>div>button{min-height:44px !important;border-radius:12px !important;
  background:var(--lq-surface-2) !important;border:1px solid var(--lq-line) !important}
.stApp [data-testid="stPopover"]>div>button p{color:#fff !important;font-weight:700 !important}
.lq-module-title-bar{background:transparent !important;border:0 !important;padding:0 !important;font-weight:800 !important;font-size:1.02rem !important;color:#fff !important;
  display:block !important;height:auto !important;white-space:normal !important;overflow:visible !important;line-height:1.25 !important;box-shadow:none !important}
[role="alert"],.stAlert,code{overflow-wrap:anywhere}
.lq-link{color:#7FE3D6 !important;display:inline-block;padding:.8rem .1rem;min-height:44px;box-sizing:border-box;text-decoration:underline}

/* ---------- generic cards used by the new pages ---------- */
.lq-card{background:var(--lq-card-bg);border:1px solid var(--lq-card-line);border-radius:var(--lq-radius);padding:var(--lq-pad);margin:.3rem 0}
.lq-card h4{margin:0 0 .35rem;font-size:1.02rem;font-weight:800;color:#fff !important}
.lq-card p,.lq-card li{color:var(--lq-text-2) !important;font-size:.94rem;line-height:1.55}
.lq-card ul{margin:.3rem 0 0 1.1rem;padding:0}
.lq-note{border-left:4px solid var(--lq-teal);background:rgba(1,186,166,.10);border-radius:0 12px 12px 0;padding:12px 16px;color:#E8F7F5 !important;font-size:.92rem;line-height:1.5;margin:.4rem 0}
.lq-note.warn{border-left-color:var(--lq-warn);background:rgba(251,191,36,.10)}
.lq-note b{color:#fff !important}
.lq-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:.5rem 0}
.lq-kpi{background:var(--lq-surface);border:1px solid var(--lq-line);border-radius:14px;padding:14px 16px}
.lq-kpi .k{font-size:.78rem;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--lq-text-3) !important}
.lq-kpi .v{font-size:clamp(1.15rem,3.6vw,1.5rem);font-weight:800;color:#fff !important;margin-top:2px;overflow-wrap:anywhere}
.lq-kpi.hero{background:linear-gradient(135deg,rgba(1,186,166,.30),rgba(1,186,166,.10));border-color:rgba(1,186,166,.55)}

/* CIBIL band ladder and LTV bar (always have a text label as well as colour) */
.lq-ladder{position:relative;display:flex;height:16px;border-radius:999px;overflow:hidden;margin:34px 0 8px}
.lq-ladder i{display:block;height:100%}
.lq-ladder-pin{position:absolute;top:-30px;transform:translateX(-50%);font-weight:800;font-size:.8rem;color:#fff !important;text-align:center;white-space:nowrap}
.lq-ladder-pin::after{content:"";display:block;width:0;height:0;margin:2px auto 0;border-left:6px solid transparent;border-right:6px solid transparent;border-top:8px solid #fff}
.lq-ladder-lab{display:flex;justify-content:space-between;font-size:.78rem;color:var(--lq-text-3) !important;margin-bottom:.5rem}
.lq-bar{display:flex;height:34px;border-radius:12px;overflow:hidden;border:1px solid var(--lq-line);margin:.4rem 0}
.lq-bar span{display:flex;align-items:center;justify-content:center;font-size:.8rem;font-weight:800;white-space:nowrap;overflow:hidden}
.lq-bar .a{background:var(--lq-teal);color:var(--lq-navy) !important}
.lq-bar .b{background:rgba(255,255,255,.14);color:#fff !important}

/* mobile */
@media (max-width:768px){
  .block-container{padding-left:.9rem !important;padding-right:.9rem !important}
  .lq-hero{border-radius:20px}
  .lq-topbar-card.lq-slim{height:62px !important;min-height:62px !important}
  .lq-topbar-card.lq-slim .lq-logo-img{max-height:42px !important}
  .lq-chip{font-size:.78rem}
  .lq-sec{margin-top:1.5rem}
}
@media (prefers-reduced-motion:reduce){ .st-key-welcome_cta button:hover{transform:none} }
"""


def fixes_css() -> str:
    """Round feature buttons, icon-only header, pill buttons, progress row, no heading anchors. Loaded after everything else."""
    return """
/* ---------- heading anchor links (the little chain icon Streamlit adds beside every heading) ---------- */
[data-testid="stHeaderActionElements"],.stMarkdown h1 a,.stMarkdown h2 a,.stMarkdown h3 a,.stMarkdown h4 a,[data-testid="stHeading"] a{display:none !important}
[data-testid="stDecoration"]{display:none !important}

/* ---------- pill buttons: every ordinary button is fully rounded ---------- */
.stApp .stButton button,.stApp .stDownloadButton>button,.stApp [data-testid="stLinkButton"] a,.stApp [data-testid="stBaseLinkButton-secondary"],
.stApp [data-testid="stBaseLinkButton-primary"],.stApp [data-testid="stFormSubmitButton"]>button{border-radius:999px !important}
.st-key-welcome_cta button{border-radius:999px !important}
.stApp [class*="st-key-quick_"] .stButton button{border-radius:999px !important}

/* ---------- round feature buttons (welcome grid wf_, page strip fn_, active strip fnon_) ---------- */
.stApp [class*="st-key-wf_"] .stButton button,.stApp [class*="st-key-fn_"] .stButton button,.stApp [class*="st-key-fnon_"] .stButton button{
  border-radius:50% !important;padding:0 !important;display:flex !important;align-items:center !important;justify-content:center !important;
  border:2px solid #FFFFFF !important;box-shadow:0 6px 16px rgba(0,0,0,.30) !important;color:var(--lq-navy) !important;
  transition:transform .15s ease,box-shadow .15s ease}
.stApp [class*="st-key-wf_"] .stButton button{width:64px !important;min-width:64px !important;height:64px !important;min-height:64px !important;font-size:1.65rem !important}
.stApp [class*="st-key-fn_"] .stButton button,.stApp [class*="st-key-fnon_"] .stButton button{width:44px !important;min-width:44px !important;height:44px !important;min-height:44px !important;font-size:1.2rem !important}
.stApp [class*="st-key-wf_"] .stButton button p,.stApp [class*="st-key-fn_"] .stButton button p,.stApp [class*="st-key-fnon_"] .stButton button p{
  font-size:inherit !important;line-height:1 !important;margin:0 !important;color:var(--lq-navy) !important}
.stApp [class*="st-key-wf_"] .stButton button [data-testid="stMarkdownContainer"],.stApp [class*="st-key-fn_"] .stButton button [data-testid="stMarkdownContainer"],
.stApp [class*="st-key-fnon_"] .stButton button [data-testid="stMarkdownContainer"]{margin:0 !important}
@media (hover:hover){
  .stApp [class*="st-key-wf_"] .stButton button:hover,.stApp [class*="st-key-fn_"] .stButton button:hover,.stApp [class*="st-key-fnon_"] .stButton button:hover{
    transform:translateY(-2px);box-shadow:0 10px 20px rgba(0,0,0,.36) !important}
}
.stApp [class*="st-key-wf_"] .stButton button:focus-visible,.stApp [class*="st-key-fn_"] .stButton button:focus-visible,.stApp [class*="st-key-fnon_"] .stButton button:focus-visible{
  outline:3px solid var(--lq-teal) !important;outline-offset:2px}
.stApp [class*="st-key-fnon_"] .stButton button{box-shadow:0 0 0 3px var(--lq-teal),0 6px 16px rgba(0,0,0,.30) !important;transform:translateY(-2px)}
/* with help= Streamlit wraps the button in a tooltip target: keep it centred and full width so the circle stays in its column */
.stApp [class*="st-key-wf_"] [data-testid="stTooltipHoverTarget"],.stApp [class*="st-key-fn_"] [data-testid="stTooltipHoverTarget"],.stApp [class*="st-key-fnon_"] [data-testid="stTooltipHoverTarget"]{
  display:flex !important;justify-content:center !important;width:100% !important}
.lq-soon{color:var(--lq-text-3);font-style:italic}
.stApp [class*="st-key-wf_"] .stButton,.stApp [class*="st-key-fn_"] .stButton,.stApp [class*="st-key-fnon_"] .stButton{display:flex !important;justify-content:center !important;width:100% !important}
.lq-feat-lab{text-align:center;font-size:.8rem;font-weight:700;line-height:1.25;color:#FFFFFF !important;margin:.1rem 0 0}
.lq-feat-hint{text-align:center;font-size:.75rem;line-height:1.3;color:var(--lq-text-3) !important}

/* the rows of round buttons never stack on a phone: they stay one row (strip) or four across (welcome grid) */
.st-key-wfgrid [data-testid="stHorizontalBlock"],.st-key-hdr_row [data-testid="stHorizontalBlock"],
.st-key-progrow [data-testid="stHorizontalBlock"]{flex-wrap:nowrap !important;align-items:center !important}
.st-key-wfgrid [data-testid="stHorizontalBlock"]{gap:.5rem !important;align-items:flex-start !important;margin-bottom:.6rem}
.st-key-wfgrid [data-testid="stColumn"],.st-key-wfgrid [data-testid="column"]{
  min-width:0 !important;width:auto !important;flex:1 1 0 !important}
.st-key-wfgrid [data-testid="stColumn"] [data-testid="stVerticalBlock"]{align-items:center;gap:.25rem}

/* ---------- header row on inner pages: [home] [menu] then the page title ---------- */
.st-key-hdr_row [data-testid="stHorizontalBlock"]{gap:.55rem !important}
.st-key-hdr_row [data-testid="stColumn"],.st-key-hdr_row [data-testid="column"]{min-width:0 !important;width:auto !important}
.st-key-hdr_row [data-testid="stColumn"]:nth-child(-n+2),.st-key-hdr_row [data-testid="column"]:nth-child(-n+2){flex:0 0 46px !important;width:46px !important;min-width:46px !important}
.st-key-hdr_row [data-testid="stColumn"]:nth-child(3),.st-key-hdr_row [data-testid="column"]:nth-child(3){flex:1 1 0 !important}
/* home and menu: the same teal-tinted round icon buttons (one-colour Material icons) */
.stApp .st-key-hdr_home .stButton button,.stApp .st-key-hdr_menu .stButton button,.stApp .st-key-hdr_menu [data-testid="stPopover"]>div>button{
  width:44px !important;min-width:44px !important;height:44px !important;min-height:44px !important;padding:0 !important;border-radius:50% !important;
  display:flex !important;align-items:center !important;justify-content:center !important;overflow:hidden;
  background:rgba(1,186,166,.16) !important;border:1.5px solid rgba(1,186,166,.62) !important;box-shadow:none !important;color:#FFFFFF !important;font-size:1.25rem !important}
.stApp .st-key-hdr_home .stButton button:hover,.stApp .st-key-hdr_menu .stButton button:hover{border-color:#00E5B8 !important;background:rgba(1,186,166,.30) !important}
.stApp .st-key-hdr_home .stButton button [data-testid="stIconMaterial"],.stApp .st-key-hdr_menu .stButton button [data-testid="stIconMaterial"]{
  color:#FFFFFF !important;font-size:1.55rem !important;margin:0 !important}
.stApp .st-key-hdr_home .stButton button:has([data-testid="stIconMaterial"]) [data-testid="stMarkdownContainer"],
.stApp .st-key-hdr_menu .stButton button:has([data-testid="stIconMaterial"]) [data-testid="stMarkdownContainer"]{display:none !important}
.stApp .st-key-hdr_home .stButton button p,.stApp .st-key-hdr_menu .stButton button p{font-size:1.25rem !important;line-height:1 !important;margin:0 !important;color:#FFFFFF !important}
.stApp .st-key-hdr_menu [data-testid="stPopover"] [data-testid="stIconMaterial"],.stApp .st-key-hdr_menu [data-testid="stPopover"] svg{display:none !important}
.stApp .st-key-hdr_menu .stPopover,.stApp .st-key-hdr_menu [data-testid="stPopover"]{width:44px !important}

/* ---------- left menu pane: opens from the menu icon, closes by itself when a tool is chosen, or on a tap outside / Esc ---------- */
[role="dialog"][aria-modal="true"]{
  margin:0 auto 0 0 !important;height:100vh !important;max-height:100vh !important;width:min(340px,88vw) !important;max-width:88vw !important;
  border-radius:0 24px 24px 0 !important;background:linear-gradient(180deg,#0A3260 0%,#03274A 100%) !important;
  border:1px solid rgba(255,255,255,.16) !important;border-left:0 !important;box-shadow:18px 0 44px rgba(0,0,0,.45) !important;
  animation:lqPaneIn .22s ease-out both}
:has(> [role="dialog"][aria-modal="true"]){justify-content:flex-start !important;align-items:stretch !important}
@keyframes lqPaneIn{from{transform:translateX(-28px);opacity:0}to{transform:none;opacity:1}}
[role="dialog"] h2,[role="dialog"] [data-testid="stHeading"]{color:#FFFFFF !important;font-weight:800 !important;font-size:1.15rem !important;margin:0 !important}
[role="dialog"] [data-testid="stHorizontalBlock"]{flex-wrap:nowrap !important;gap:.6rem !important;align-items:center !important}
[role="dialog"] [data-testid="stColumn"],[role="dialog"] [data-testid="column"]{min-width:0 !important;width:auto !important}
[role="dialog"] [data-testid="stColumn"]:nth-child(1),[role="dialog"] [data-testid="column"]:nth-child(1){flex:0 0 52px !important;width:52px !important}
[role="dialog"] [data-testid="stColumn"]:nth-child(2),[role="dialog"] [data-testid="column"]:nth-child(2){flex:1 1 0 !important}
[role="dialog"] [class*="st-key-fn_"] .stButton button,[role="dialog"] [class*="st-key-fnon_"] .stButton button{
  width:48px !important;min-width:48px !important;height:48px !important;min-height:48px !important;padding:0 !important;border-radius:50% !important;
  display:flex !important;align-items:center !important;justify-content:center !important;border:2px solid #FFFFFF !important;
  box-shadow:0 6px 16px rgba(0,0,0,.30) !important;font-size:1.35rem !important;color:var(--lq-navy) !important}
[role="dialog"] [class*="st-key-fn_"] .stButton button p,[role="dialog"] [class*="st-key-fnon_"] .stButton button p{font-size:inherit !important;line-height:1 !important;margin:0 !important;color:var(--lq-navy) !important}
[role="dialog"] [class*="st-key-fnon_"] .stButton button{box-shadow:0 0 0 3px var(--lq-teal),0 6px 16px rgba(0,0,0,.30) !important}
[role="dialog"] [class*="st-key-fn_"] [data-testid="stTooltipHoverTarget"],[role="dialog"] [class*="st-key-fnon_"] [data-testid="stTooltipHoverTarget"],
[role="dialog"] [class*="st-key-fnname_"] [data-testid="stTooltipHoverTarget"],[role="dialog"] [class*="st-key-fnnameon_"] [data-testid="stTooltipHoverTarget"]{display:flex !important;width:100% !important}
[role="dialog"] [class*="st-key-fn_"] .stButton,[role="dialog"] [class*="st-key-fnon_"] .stButton{display:flex !important;justify-content:center !important;width:100% !important}
[role="dialog"] [class*="st-key-fnname_"] .stButton button,[role="dialog"] [class*="st-key-fnnameon_"] .stButton button{
  width:100% !important;min-height:48px !important;justify-content:flex-start !important;text-align:left !important;padding:0 10px !important;
  background:transparent !important;border:0 !important;box-shadow:none !important;border-radius:14px !important}
[role="dialog"] [class*="st-key-fnname_"] .stButton button p,[role="dialog"] [class*="st-key-fnnameon_"] .stButton button p{color:#FFFFFF !important;font-weight:700 !important;font-size:1rem !important;text-align:left !important;margin:0 !important}
[role="dialog"] [class*="st-key-fnnameon_"] .stButton button p{color:#7FE3D6 !important}
[role="dialog"] [class*="st-key-fnname_"] .stButton button:hover,[role="dialog"] [class*="st-key-fnnameon_"] .stButton button:hover{background:rgba(1,186,166,.18) !important}
[role="dialog"] [class*="st-key-menurow_"]{padding:.15rem 0}
@media (prefers-reduced-motion:reduce){[role="dialog"][aria-modal="true"]{animation:none}}

/* the menu panel: dark navy, round pill items with full names */
[data-testid="stPopoverBody"]{background:#0A2F57 !important;border:1px solid rgba(255,255,255,.20) !important;border-radius:20px !important;padding:.7rem !important;
  box-shadow:0 18px 44px rgba(0,0,0,.45) !important;min-width:min(22rem,88vw) !important}
[data-testid="stPopoverBody"] .stButton button{justify-content:flex-start !important;text-align:left !important;min-height:44px !important;padding:0 16px !important;
  background:rgba(255,255,255,.07) !important;border:1px solid rgba(255,255,255,.16) !important;border-radius:999px !important;box-shadow:none !important}
[data-testid="stPopoverBody"] .stButton button p{color:#FFFFFF !important;font-weight:700 !important;font-size:.95rem !important;text-align:left !important;margin:0 !important}
[data-testid="stPopoverBody"] .stButton button:hover{border-color:var(--lq-teal) !important;background:rgba(1,186,166,.20) !important}

/* ---------- soft-eligibility progress row: slim bar, pill percentage, round reset; pinned while scrolling until the form is submitted ---------- */
.st-key-progrow,[data-testid="stLayoutWrapper"]:has(> .st-key-progrow){position:sticky !important;top:3.4rem;z-index:90}
.st-key-progrow{margin:0 0 .6rem !important;padding:.5rem .6rem !important;border-radius:16px;background:rgba(2,28,54,.96);
  border:1px solid rgba(255,255,255,.16);box-shadow:0 10px 26px rgba(0,0,0,.42);-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px)}
[data-baseweb="tab-panel"],[data-testid="stTabPanel"],[data-testid="stTabs"]{overflow:visible !important}
.st-key-progrow [data-testid="stHorizontalBlock"]{gap:.6rem !important}
.st-key-progrow [data-testid="stColumn"],.st-key-progrow [data-testid="column"]{min-width:0 !important;width:auto !important}
.st-key-progrow [data-testid="stColumn"]:nth-child(1),.st-key-progrow [data-testid="column"]:nth-child(1){flex:1 1 auto !important}
.st-key-progrow [data-testid="stColumn"]:nth-child(2),.st-key-progrow [data-testid="column"]:nth-child(2){flex:0 0 70px !important;width:70px !important}
.st-key-progrow [data-testid="stColumn"]:nth-child(3),.st-key-progrow [data-testid="column"]:nth-child(3){flex:0 0 46px !important;width:46px !important}
.soft-sticky-bar{background:transparent !important;border:0 !important;box-shadow:none !important;padding:0 !important;height:44px !important;min-height:44px !important}
.soft-prog-track{height:12px !important}
.stApp .st-key-progress_pct_btn button{height:40px !important;min-height:40px !important;max-height:40px !important;border-radius:999px !important;
  background:rgba(255,255,255,.10) !important;border:1px solid rgba(255,255,255,.22) !important;box-shadow:none !important;padding:0 10px !important}
.stApp .st-key-progress_refresh_btn button{width:44px !important;min-width:44px !important;height:44px !important;min-height:44px !important;max-height:44px !important;
  border-radius:50% !important;padding:0 !important;background:rgba(1,186,166,.16) !important;border:1px solid rgba(1,186,166,.55) !important;box-shadow:none !important}

@media (max-width:480px){
  .stApp [class*="st-key-wf_"] .stButton button{width:58px !important;min-width:58px !important;height:58px !important;min-height:58px !important;font-size:1.5rem !important}
  .lq-feat-lab{font-size:.75rem}
}
@media (prefers-reduced-motion:reduce){
  .stApp [class*="st-key-wf_"] .stButton button,.stApp [class*="st-key-fn_"] .stButton button,.stApp [class*="st-key-fnon_"] .stButton button{transition:none}
  .stApp [class*="st-key-wf_"] .stButton button:hover,.stApp [class*="st-key-fn_"] .stButton button:hover{transform:none}
}
"""


def full_css() -> str:
    return "<style>" + tokens_css() + background_css() + layout_css() + feature_css() + fixes_css() + "</style>"


# --- small HTML builders (all text passed in is escaped by the caller with html.escape) ------------------------------
def section_header(n: int | str, title: str, sub: str = "", first: bool = False) -> str:
    from html import escape
    sub_html = f'<div class="lq-sec-s">{escape(sub)}</div>' if sub else ""
    return (f'<div class="lq-sec{" first" if first else ""}"><div class="lq-sec-n">{escape(str(n))}</div>'
            f'<div><div class="lq-sec-t">{escape(title)}</div>{sub_html}</div></div>')


def kpi_grid(items: list[tuple[str, str, bool]]) -> str:
    """items: (label, value, highlight). Values are escaped here."""
    from html import escape
    cells = "".join(
        f'<div class="lq-kpi{" hero" if hi else ""}"><div class="k">{escape(k)}</div><div class="v">{escape(v)}</div></div>'
        for k, v, hi in items
    )
    return f'<div class="lq-kpis">{cells}</div>'


def stack_bar(left_pct: float, left_text: str, right_text: str) -> str:
    from html import escape
    lp = max(4.0, min(96.0, float(left_pct)))
    return (f'<div class="lq-bar" role="img" aria-label="{escape(left_text)} and {escape(right_text)}">'
            f'<span class="a" style="width:{lp:.1f}%">{escape(left_text)}</span>'
            f'<span class="b" style="width:{100 - lp:.1f}%">{escape(right_text)}</span></div>')


def cibil_ladder(score: int | None) -> str:
    """300-900 band ladder with a pin at the score. Segment widths are proportional to the band widths."""
    segs = [(300, 549, "#EF4444"), (550, 649, "#F97316"), (650, 699, "#FBBF24"), (700, 749, "#5EEAD4"), (750, 900, "#01BAA6")]
    total = 900 - 300
    parts = "".join(f'<i style="width:{(hi - lo + (1 if hi < 900 else 0)) / total * 100:.2f}%;background:{c}"></i>' for lo, hi, c in segs)
    pin = ""
    if score is not None:
        sc = max(300, min(900, int(score)))
        left = (sc - 300) / total * 100
        pin = f'<div class="lq-ladder-pin" style="left:{left:.1f}%">{sc}</div>'
    return (f'<div class="lq-ladder" role="img" aria-label="CIBIL score scale from 300 to 900">{parts}{pin}</div>'
            '<div class="lq-ladder-lab"><span>300 Poor</span><span>550</span><span>650 Fair</span><span>700 Good</span><span>750+ Excellent</span></div>')
