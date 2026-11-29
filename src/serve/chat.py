"""
SectorView Chat: a chat-style web app for comparing IT companies from their 10-K reports.

    streamlit run src/serve/chat.py

Type a question ("Which is bigger, Apple or Microsoft?"). The sidebar picks which
reports the answer may use (companies and fiscal years), or adds your own report
data: an evidence-units .jsonl file made by the SectorView pipeline.

Every answer shows its numbers and, under "Sources", the filing, page, table and
row each number came from. If ANTHROPIC_API_KEY is set, Claude writes the
explanation and the 7 checks run on it; otherwise the code-only answer is shown.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import pandas as pd
import streamlit as st

LIBRARY = ROOT / "data_ingestion_and_processing" / "data" / "evidence_units_it30" / "evidence_units.jsonl"
FALLBACK = ROOT / "data_ingestion_and_processing" / "data" / "evidence_units" / "evidence_units.jsonl"

COMPANIES = {
    "AAPL": "Apple", "MSFT": "Microsoft", "NVDA": "Nvidia", "AVGO": "Broadcom", "CSCO": "Cisco",
    "ORCL": "Oracle", "CRM": "Salesforce", "ADBE": "Adobe", "AMD": "AMD", "ACN": "Accenture",
    "IBM": "IBM", "INTU": "Intuit", "QCOM": "Qualcomm", "TXN": "Texas Instruments",
    "AMAT": "Applied Materials", "NOW": "ServiceNow", "MU": "Micron", "LRCX": "Lam Research",
    "ADI": "Analog Devices", "KLAC": "KLA", "PANW": "Palo Alto Networks", "SNPS": "Synopsys",
    "CDNS": "Cadence", "ANET": "Arista", "INTC": "Intel", "FTNT": "Fortinet",
    "MSI": "Motorola Solutions", "APH": "Amphenol", "ADSK": "Autodesk", "HPQ": "HP",
}
DEFAULT_COMPANIES = ["AAPL", "MSFT", "NVDA", "AVGO", "CSCO"]

NICE = {
    "Revenue_total": "Revenue", "GrossProfit": "Gross profit", "OperatingIncomeLoss": "Operating income",
    "NetIncomeLoss": "Net income", "Assets": "Total assets", "StockholdersEquity": "Equity",
    "EPS_diluted": "Earnings per share (diluted)", "EPS_basic": "Earnings per share (basic)",
    "GrossMargin": "Gross margin", "OperatingMargin": "Operating margin", "NetMargin": "Net margin",
    "ReturnOnAssets": "Return on assets", "ReturnOnEquity": "Return on equity",
    "R&D_expense_to_revenue": "R&D as % of sales", "SalesAndMarketing_to_revenue": "Marketing as % of sales",
    "G&A_to_revenue": "Admin as % of sales", "TotalOperatingExpense_to_revenue": "Operating costs as % of sales",
    "Capex_to_revenue": "Investment as % of sales", "FreeCashFlowMargin": "Free cash flow margin",
    "CostOfRevenue": "Cost of revenue", "ResearchAndDevelopmentExpense": "R&D spending", "EBITDA": "EBITDA", "AssetTurnover": "Sales per $1 of assets",
    "OperatingCashFlow_to_revenue": "Cash from operations as % of sales", "EBITDA_margin": "EBITDA margin",
}

EXAMPLES = [
    "Which is bigger, Apple or Microsoft?",
    "Is Nvidia more profitable than Cisco?",
    "How do Apple and Broadcom spend their money?",
    "What was Microsoft's revenue in 2025?",
    "Rank the companies by revenue growth",
]


# ----------------------------------------------------------------- data

@st.cache_data(show_spinner=False)
def load_library() -> List[Dict[str, Any]]:
    path = LIBRARY if LIBRARY.exists() else FALLBACK
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def parse_upload(raw: bytes) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    need = {"unit_id", "ticker", "fiscal_year", "metric", "value"}
    rows = []
    for i, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            u = json.loads(line)
        except json.JSONDecodeError:
            return [], f"Line {i} is not valid JSON."
        if not need <= set(u):
            return [], f"Line {i} is missing {', '.join(sorted(need - set(u)))}."
        rows.append(u)
    return rows, None if rows else "The file is empty."


SEC_UA = os.environ.get("SEC_USER_AGENT", "SectorView-COMP4651-student-project research@example.com")
SUFFIXES = r"\b(INC|CORP|CORPORATION|CO|LTD|PLC|LLC|HOLDINGS|GROUP|N\.?V|S\.?A|/DE/|/CA/|THE)\b\.?"


@st.cache_data(show_spinner=False, ttl=24 * 3600)
def sec_companies() -> Dict[str, Tuple[str, str]]:
    """Every ticker listed on SEC EDGAR -> (CIK, short company name)."""
    import requests
    data = requests.get("https://www.sec.gov/files/company_tickers.json",
                        headers={"User-Agent": SEC_UA}, timeout=30).json()
    out = {}
    for v in data.values():
        name = re.sub(SUFFIXES, "", v["title"].upper()).replace(",", " ").strip(" .&")
        name = re.sub(r"\s+", " ", name).title() or v["ticker"]
        out[v["ticker"].upper()] = (str(v["cik_str"]).zfill(10), name)
    return out


def fetch_from_sec(ticker: str, year: int) -> List[Dict[str, Any]]:
    """Download one 10-K from SEC EDGAR and turn it into evidence units with Person A's pipeline."""
    os.environ.setdefault("SEC_USER_AGENT", SEC_UA)
    sys.path.insert(0, str(ROOT / "data_ingestion_and_processing"))
    import pipeline
    cik, _ = sec_companies()[ticker]
    pipeline.CIK_MAP[ticker] = cik
    units = pipeline.build_evidence_units_for_company(ticker, fiscal_year=year)
    return [json.loads(json.dumps(u.to_dict(), default=str)) for u in units]


@st.cache_resource(show_spinner="Loading the selected reports...")
def build_engine(key: str, units_json: str, tickers: Tuple[str, ...]):
    from src.serve.engine import Engine
    tmp = Path(tempfile.gettempdir()) / f"sectorview_{key}.jsonl"
    tmp.write_text(units_json, encoding="utf-8")
    eng = Engine(units_path=tmp)
    eng.parser.sector_tickers = list(tickers)
    for t in tickers:
        eng.names.setdefault(t, COMPANIES.get(t, t))
    return eng


def low(label: str) -> str:
    """'Gross profit' -> 'gross profit', but keep 'EBITDA margin' and 'R&D spending'."""
    return label if label[:2].isupper() else label[:1].lower() + label[1:]


def company_name(t: str) -> str:
    return COMPANIES.get(t, t)


def fix_names(text: str) -> str:
    for t, n in COMPANIES.items():
        if n.isupper() or n in ("KLA",):
            text = re.sub(rf"\b{n.title()}\b", n, text)
    return text


def tickers_in(question: str) -> List[str]:
    found = []
    q = question.lower()
    for t, n in sorted(COMPANIES.items(), key=lambda kv: -len(kv[1])):
        if re.search(rf"\b{re.escape(n.lower())}\b", q) or re.search(rf"\b{t.lower()}\b", q):
            if t not in found:
                found.append(t)
    return found


def to_tickers(question: str) -> str:
    out = question
    for t, n in sorted(COMPANIES.items(), key=lambda kv: -len(kv[1])):
        out = re.sub(rf"\b{re.escape(n)}('s)?\b", t, out, flags=re.I)
    return out


# ----------------------------------------------------------------- formatting

def fmt(value: Optional[float], unit: str, metric: str = "") -> str:
    if value is None:
        return "-"
    if metric == "AssetTurnover":
        return f"${value:,.2f}"
    if unit == "USD":
        return f"${value / 1e9:,.1f}B" if abs(value) >= 1e9 else f"${value / 1e6:,.0f}M"
    if unit == "USD/share":
        return f"${value:,.2f}"
    if unit in ("ratio", "pure", "%"):
        return f"{value * 100:.1f}%"
    return f"{value:,.2f}"


def filing_link(u: Dict[str, Any]) -> str:
    acc, cik = u.get("accession_number"), u.get("cik")
    if not acc or not cik:
        return ""
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/"


def source_rows(engine, unit_ids: List[Tuple[str, str, str]]) -> pd.DataFrame:
    rows, seen = [], set()
    for ticker, item, uid in unit_ids:
        u = engine.by_id.get(uid)
        if not u or uid in seen:
            continue
        seen.add(uid)
        rows.append({
            "Company": company_name(ticker), "Item": NICE.get(item, item.replace("_", " ")),
            "Number": fmt(u.get("value"), u.get("unit", ""), item),
            "Fiscal year": u.get("fiscal_year"), "Page": u.get("source_page") or "-",
            "Row in the report": u.get("row_label") or "-", "Filed": u.get("filing_date") or "-",
            "Filing": filing_link(u),
        })
    return pd.DataFrame(rows)


def show_sources(df: pd.DataFrame) -> None:
    if df.empty:
        return
    with st.expander(f"Sources ({len(df)} number{'' if len(df) == 1 else 's'})"):
        st.dataframe(df, hide_index=True, width="stretch",
                     column_config={"Filing": st.column_config.LinkColumn("Filing", display_text="Open on SEC")})


CHECKS = {
    "numbers_in_packet": "Every number in the answer is in the fact sheet",
    "leaders_match_code": "Who leads each measure matches the code",
    "tradeoffs_complete": "Every measure the loser wins is mentioned",
    "verdict_fits_pareto": "The verdict fits the comparison rule",
    "stability_disclosed": "How stable the verdict is, is stated",
    "coverage_disclosed": "Missing data is stated",
    "claims_cite_both": "Each claim cites a source for every company",
}

STATUS = {
    "ai_verified": "Explanation written by Claude and passed all 7 checks.",
    "code_only_no_llm": "Answer from the code's rule (no AI key set).",
    "code_only_fallback": "The AI explanation failed the checks twice, so the code's answer is shown.",
    "ai_unchecked": "Explanation written by Claude, checks switched off.",
}


# ----------------------------------------------------------------- answers

def render_category(r: Dict[str, Any], engine) -> None:
    v, p = r["verdict"], r["packet"]
    comps = p["companies"]
    head = {"dominant": "Clear winner", "winner": "Winner", "tradeoff": "No single winner",
            "profile": "Different spending profiles", "insufficient": "Not enough data"}.get(v["verdict_type"], "")
    metrics = p.get("scored_members") or p.get("common_metrics") or []
    profile = v["verdict_type"] == "profile"
    st.markdown(f"**{head}.** {headline(v, p, metrics, r['status'])}")

    rows, src = [], []
    for m in metrics:
        mv = p["metrics"].get(m, {})
        vals = mv.get("values", {})
        row = {"": NICE.get(m, m.replace("_", " "))}
        for t in comps:
            x = vals.get(t)
            row[company_name(t)] = fmt(x["value"], x.get("unit", ""), m) if x else "-"
            for uid in (x or {}).get("unit_ids", []):
                src.append((t, m, uid))
        lead = mv.get("leader") or (higher(vals) if profile else None)
        row["Higher" if profile else "Leader"] = company_name(lead) if lead else "-"
        rows.append(row)
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

    for t in (v.get("tradeoffs", []) if r["status"].startswith("ai_") else [])[:6]:
        st.markdown(f"- {fix_names(t['text'])}")
    years = ", ".join(f"{company_name(t)} FY{y}" for t, y in p.get("fiscal_year_used", {}).items())
    gaps = {}
    for g in p.get("missing", []):
        if g.get("metric") in metrics:
            gaps.setdefault(company_name(g["ticker"]), []).append(low(NICE.get(g["metric"], g["metric"].replace("_", " "))))
    gap_text = " ".join(f"{c} does not report {', '.join(ms)}." for c, ms in gaps.items())
    st.caption(f"Reports used: {years}. {gap_text}")
    show_sources(source_rows(engine, src))
    with st.expander("How this answer was checked"):
        st.write(STATUS.get(r["status"], r["status"]))
        stab = (p.get("stability") or {})
        if stab.get("label"):
            st.write({"stable": "The overall pick stays the same however much weight you give each measure.",
                      "mixed": "The overall pick can change depending on which measures matter most to you.",
                      "fragile": "The overall pick changes easily depending on which measures matter most to you.",
                      }.get(stab["label"], stab["label"]))
        gate = r.get("gate") or {}
        if gate.get("checks"):
            st.dataframe(pd.DataFrame([{"Check": CHECKS.get(c["check"], c["check"]), "Passed": "Yes" if c.get("passed") else "No"}
                                       for c in gate["checks"]]), hide_index=True)


def higher(vals: Dict[str, Any]) -> Optional[str]:
    """Company with the larger value (only when at least two companies have one)."""
    have = {t: x["value"] for t, x in vals.items() if x and x.get("value") is not None}
    return max(have, key=have.get) if len(have) >= 2 else None


def headline(v: Dict[str, Any], p: Dict[str, Any], metrics: List[str], status: str) -> str:
    """One plain sentence. Claude's summary when it wrote one, else built from who leads each row."""
    if status.startswith("ai_") and v.get("summary"):
        return fix_names(v["summary"])
    leads: Dict[str, List[str]] = {}
    profile = v.get("verdict_type") == "profile"
    for m in metrics:
        lead = p["metrics"].get(m, {}).get("leader")
        if profile:
            lead = higher(p["metrics"].get(m, {}).get("values", {}))
        if lead:
            leads.setdefault(lead, []).append(low(NICE.get(m, m.replace("_", " "))))
    if not leads:
        return fix_names(v.get("summary", ""))
    if profile:
        return ("Neither is better overall; it depends what you value. "
                + "; ".join(f"{company_name(t)} is higher on {', '.join(ms)}" for t, ms in leads.items()) + ".")
    n = sum(len(x) for x in leads.values())
    order = sorted(leads.items(), key=lambda kv: -len(kv[1]))
    if len(order) == 1:
        return f"{company_name(order[0][0])} leads on every measure we compared."
    top, rest = order[0], order[1:]
    others = "; ".join(f"{company_name(t)} leads on {', '.join(ms)}" for t, ms in rest)
    return f"{company_name(top[0])} leads on {len(top[1])} of {n} measures, but {others}."


def render_lookup(r: Dict[str, Any], engine) -> None:
    ev = [e for e in r.get("evidence", []) if e.get("role", "cited") == "cited"]
    if ev:
        u = engine.by_id.get(ev[0]["unit_id"], ev[0])
        item = NICE.get(u.get("metric", ""), u.get("metric", "").replace("_", " "))
        where = f", page {u['source_page']}" if u.get("source_page") else ""
        row = f' (row "{u["row_label"]}"{where})' if u.get("row_label") else ""
        st.markdown(f"**{company_name(u.get('ticker'))}'s {low(item)} in fiscal year {u.get('fiscal_year')} "
                    f"was {fmt(u.get('value'), u.get('unit', ''))}**{row}.")
    else:
        st.markdown(fix_names(r.get("conclusion") or "I couldn't find that number in the selected reports."))
    src = [(e.get("ticker"), e.get("metric", ""), e["unit_id"]) for e in ev]
    show_sources(source_rows(engine, src))


def render_growth(res: Dict[str, Any], engine) -> None:
    ranked = res["ranked"]
    if not ranked:
        st.markdown("I need reports from two different years to measure growth. Select more years in the sidebar.")
        return
    top = ranked[0]
    st.markdown(f"**{company_name(top['ticker'])} grew revenue the most**, by {top['growth'] * 100:,.0f}% "
                f"from FY{res['fy_from']} to FY{res['fy_to']}.")
    st.dataframe(pd.DataFrame([{
        "Rank": x["rank"], "Company": company_name(x["ticker"]),
        f"Revenue FY{res['fy_from']}": fmt(x["start"]["value"], "USD"),
        f"Revenue FY{res['fy_to']}": fmt(x["end"]["value"], "USD"),
        "Growth": f"{x['growth'] * 100:+,.0f}%"} for x in ranked]), hide_index=True, width="stretch")
    if res.get("missing"):
        st.caption("Left out (missing a report): " + ", ".join(company_name(m["ticker"]) for m in res["missing"]))
    src = [(x["ticker"], "Revenue_total", x[k]["unit_id"]) for x in ranked for k in ("start", "end")]
    show_sources(source_rows(engine, src))


def answer(question: str, engine, tickers: List[str], years: List[int], all_years=None) -> Dict[str, Any]:
    named = tickers_in(question)
    outside = [t for t in named if t not in tickers]
    if outside:
        names = [company_name(t) for t in outside]
        names = ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]
        return {"kind": "message", "text": f"{names} "
                f"{'is' if len(outside) == 1 else 'are'} not in the selected reports. "
                "Tick them under **Reports** in the sidebar (or get them under **Add a report**) and ask again."}
    q = to_tickers(question)
    if re.search(r"\bgrowth\b|\bgrew\b|\bgrow\b", question, re.I):
        from src.analysis.sector_rank import rank_growth
        eng = all_years() if all_years and len(years) == 1 else engine
        lo, hi = min(years), max(years)
        if lo == hi:
            lo = min(int(u["fiscal_year"]) for u in eng.units)
        res = rank_growth(eng, "Revenue_total", lo, hi, tickers=named or tickers)
        return {"kind": "growth", "res": res, "engine": eng}
    if re.search(r"\b(spend|spends|spending|costs?|expenses?|efficient)\b", q, re.I) and "efficiency" not in q.lower():
        q = f"{q} (operating efficiency)"   # plain words for the efficiency category
    if not re.search(r"20\d\d", q) and len(years) == 1:
        q = f"{q} in fiscal year {years[0]}"
    from src.analysis import category as cat
    from src.analysis.synthesize import default_llm
    r = cat.answer(q, engine=engine, llm=default_llm(), use_gate=True)
    if "verdict" in r and "packet" in r:
        return {"kind": "category", "r": r}
    if r.get("claims"):
        return {"kind": "lookup", "r": r}
    return {"kind": "message", "text": "I can compare companies on **scale**, **profitability** and "
            "**spending**, look up a number, or rank revenue growth. Try one of the example questions."}


def render(a: Dict[str, Any], engine) -> None:
    if a["kind"] == "category":
        render_category(a["r"], engine)
    elif a["kind"] == "lookup":
        render_lookup(a["r"], engine)
    elif a["kind"] == "growth":
        render_growth(a["res"], engine)
    else:
        st.markdown(a["text"])


# ----------------------------------------------------------------- page

st.set_page_config(page_title="SectorView Chat", page_icon="📊", layout="centered")
st.markdown("""<style>
.block-container {max-width: 860px; padding-top: 2rem;}
.sv-hero {text-align:center; margin: 3rem 0 1.5rem;}
.sv-hero h1 {font-size: 2.2rem; margin-bottom: .2rem;}
.sv-hero p {color: #6b7280;}
[data-testid="stMultiSelect"] div:has(> [data-testid="stMultiSelectTagsContainer"]) {max-height: none !important;}
[data-testid="stToolbar"], [data-testid="stAppDeployButton"], #MainMenu {display: none;}
</style>""", unsafe_allow_html=True)

library = load_library()
if "uploaded" not in st.session_state:
    st.session_state.uploaded = []
    st.session_state.extra_names = {}
COMPANIES.update(st.session_state.extra_names)


def add_units(new: List[Dict[str, Any]]) -> None:
    """Add report data and tick its companies and years in the sidebar."""
    known = {u["unit_id"] for u in library + st.session_state.uploaded}
    st.session_state.uploaded.extend(u for u in new if u["unit_id"] not in known)
    # widgets can't be changed after they are drawn, so tick them on the next run
    st.session_state.tick = ({u["ticker"] for u in new}, {int(u["fiscal_year"]) for u in new})
if "messages" not in st.session_state:
    st.session_state.messages = []

with st.sidebar:
    st.markdown("### SectorView Chat")
    if st.button("New chat", width="stretch"):
        st.session_state.messages = []
    st.markdown("#### Reports")
    all_units = library + st.session_state.uploaded
    have = sorted({u["ticker"] for u in all_units}, key=lambda t: company_name(t))
    all_years = sorted({int(u["fiscal_year"]) for u in all_units}, reverse=True)
    st.session_state.setdefault("picked", [t for t in DEFAULT_COMPANIES if t in have])
    st.session_state.setdefault("years", all_years[:1])
    if "tick" in st.session_state:
        add_t, add_y = st.session_state.pop("tick")
        st.session_state.picked = st.session_state.picked + sorted(add_t - set(st.session_state.picked))
        st.session_state.years = st.session_state.years + sorted(add_y - set(st.session_state.years))
    picked = st.multiselect("Companies", have, key="picked", format_func=lambda t: f"{company_name(t)} ({t})")
    years = st.multiselect("Fiscal years", all_years, key="years")
    st.caption(f"{len({(u['ticker'], u['fiscal_year']) for u in all_units})} annual reports (10-K) "
               f"from SEC EDGAR, {len(have)} companies.")

    st.markdown("#### Add a report")
    sec_tab, file_tab = st.tabs(["From SEC", "Upload file"])
    with sec_tab:
        with st.form("sec", clear_on_submit=False, border=False):
            c1, c2 = st.columns([3, 2])
            tk = c1.text_input("Ticker", placeholder="e.g. DELL").strip().upper()
            fy = c2.selectbox("Year", list(range(2025, 2017, -1)))
            go = st.form_submit_button("Get report", width="stretch")
        if go and tk:
            try:
                known = sec_companies()
            except Exception:
                known = None
                st.error("Could not reach SEC EDGAR. Check the internet connection.")
            if known is not None and tk not in known:
                st.error(f"{tk} is not a ticker listed on SEC EDGAR.")
            elif known is not None:
                with st.spinner(f"Downloading and reading {tk}'s FY{fy} 10-K..."):
                    try:
                        new = fetch_from_sec(tk, fy)
                    except Exception as exc:
                        new = []
                        st.error(f"Could not build {tk} FY{fy}: {str(exc)[:150]}")
                if new:
                    st.session_state.extra_names.setdefault(tk, known[tk][1])
                    add_units(new)
                    st.session_state.flash = f"Added {known[tk][1]} FY{fy} ({len(new)} numbers)."
                    st.rerun()
    with file_tab:
        up = st.file_uploader("Report data (.jsonl made by the SectorView pipeline)", type=["jsonl", "json"])
        if up is not None and st.session_state.get("last_upload") != up.file_id:
            rows, err = parse_upload(up.getvalue())
            if err:
                st.error(err)
            else:
                st.session_state.last_upload = up.file_id
                add_units(rows)
                st.session_state.flash = f"Added {len({(u['ticker'], u['fiscal_year']) for u in rows})} report(s)."
                st.rerun()
    if st.session_state.get("flash"):
        st.success(st.session_state.pop("flash"))

if not picked or not years:
    st.info("Select at least one company and one year under **Reports** in the sidebar.")
    st.stop()

def engine_for(units: List[Dict[str, Any]]):
    js = "\n".join(json.dumps(u) for u in units)
    return build_engine(hashlib.md5(js.encode()).hexdigest()[:12], js, tuple(picked))


pool = library + st.session_state.uploaded
engine = engine_for([u for u in pool if u["ticker"] in picked and int(u["fiscal_year"]) in years])
all_years_engine = lambda: engine_for([u for u in pool if u["ticker"] in picked])

question = st.chat_input("Ask about a company, e.g. Which is bigger, Apple or Microsoft?")
question = question or st.session_state.pop("pending", None)

if not st.session_state.messages and not question:
    st.markdown('<div class="sv-hero"><h1>SectorView Chat</h1>'
                '<p>Ask about IT companies. Every number comes with its page in the annual report.</p></div>',
                unsafe_allow_html=True)
    cols = st.columns(2)
    for i, ex in enumerate(EXAMPLES[:4]):
        if cols[i % 2].button(ex, width="stretch", key=f"ex{i}"):
            st.session_state.pending = ex
            st.rerun()

for m in st.session_state.messages:
    with st.chat_message(m["role"]):
        if m["role"] == "user":
            st.markdown(m["content"])
        else:
            render(m["answer"], m.get("engine") or engine)

if question:
    st.session_state.messages.append({"role": "user", "content": question})
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        with st.spinner("Checking the reports..."):
            a = answer(question, engine, picked, years, all_years_engine)
        render(a, a.get("engine") or engine)
    st.session_state.messages.append({"role": "assistant", "answer": a, "engine": a.get("engine") or engine})
