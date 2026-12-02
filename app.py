import streamlit as st
import pandas as pd
import google.generativeai as genai
import PyPDF2
import json
import re
import io
import os
import tempfile
import time

# API Key setup
try:
    # transport="rest" rakho: default gRPC kuch networks par SSL error deta hai,
    # REST har jagah chalta hai.
    genai.configure(api_key=st.secrets["GEMINI_API_KEY"], transport="rest")
except:
    st.error("API Key not found in Secrets!")

st.set_page_config(page_title="Fin-Analyzer + AI Chat", layout="wide", page_icon="🤖")
st.title("🧠 Smart Financial Dashboard + AI Chat")

# Session State (Taaki page hilne par ya chat karne par PDF baar-baar upload na karni pade)
if "pdf_text" not in st.session_state:
    st.session_state.pdf_text = ""
if "dashboard_data" not in st.session_state:
    st.session_state.dashboard_data = None
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []
if "current_file" not in st.session_state:
    st.session_state.current_file = ""
if "dashboard_source" not in st.session_state:
    st.session_state.dashboard_source = ""
if "dashboard_unit" not in st.session_state:
    st.session_state.dashboard_unit = ""

def get_best_model():
    # Large PDFs ke liye 'flash' model sabse best aur fast hota hai.
    # gemini-2.5-flash ko pehle rakho, list ke order par bharosa mat karo.
    try:
        names = [m.name for m in genai.list_models() if 'generateContent' in m.supported_generation_methods]
    except Exception:
        return "gemini-2.5-flash"
    for preferred in ("models/gemini-2.5-flash", "gemini-2.5-flash"):
        if preferred in names:
            return preferred
    for name in names:
        if 'flash' in name:
            return name
    return "gemini-2.5-flash"

def get_dashboard_excerpts(text):
    # Dashboard ke numbers aksar report ke beech me hote hain (audited Profit and Loss),
    # pehle 100k characters me nahi. Isliye pehle asli P&L wala hissa dhoondho.
    lower = text.lower()
    excerpts = []

    def add_excerpt(start, length=8000):
        if start == -1:
            return
        snippet = text[start:start + length]
        if snippet and snippet not in excerpts:
            excerpts.append(snippet)

    def pl_candidates(pattern):
        # Heading ke har mention ko score karo. PDF text me kabhi double
        # space aata hai ("Consolidated  Statement"), isliye \s+ use karo.
        # Sirf pehla match kaafi nahi: auditor report aur notes me bhi
        # heading ke mentions hote hain, asli P&L wahi hai jiske paas
        # Revenue, Total Expenses aur Profit teeno hon.
        scored = []
        for match in re.finditer(pattern, lower):
            window = lower[match.start():match.start() + 8000]
            score = 0
            if re.search(r"revenue\s+from\s+operations", window):
                score += 2
            if re.search(r"total\s+expenses", window):
                score += 2
            if re.search(r"profit\s*(/\(loss\))?\s*for\s+the\s+(year|period)", window):
                score += 2
            if re.search(r"total\s+income", window):
                score += 1
            scored.append((score, match.start()))
        scored.sort(key=lambda x: -x[0])
        return scored

    # 1) Audited Consolidated P&L ko sabse pehle rakho
    cons = pl_candidates(r"consolidated\s+statement\s+of\s+profit\s+and\s+loss")
    if cons and cons[0][0] >= 4:
        add_excerpt(cons[0][1], 8000)

    # 2) Agar consolidated na mile to standalone P&L lo
    if not excerpts:
        stand = pl_candidates(r"standalone\s+statement\s+of\s+profit\s+and\s+loss")
        if stand and stand[0][0] >= 2:
            add_excerpt(stand[0][1], 8000)

    # 3) EBITDA aksar P&L me nahi, Directors Report / performance review me hota hai
    ebitda_part = get_ebitda_excerpts(text)
    if ebitda_part:
        excerpts.append(ebitda_part)

    if excerpts:
        return "\n\n--- EXCERPT ---\n\n".join(excerpts)

    # Fallback: koi P&L na mile to purana tareeka
    return text[:100000]

def get_ebitda_excerpts(text, max_excerpts=3):
    # Sirf pehla "ebitda" mention kaafi nahi hota: aksar wahan sirf growth %
    # hota hai, asli number report me kahin aur hota hai. Isliye har mention
    # ko score karo: jiske paas absolute number aur unit (crore/million) ho,
    # wahi excerpt sabse upar rakho. Top 3 alag-alag excerpts bhejo.
    lower = text.lower()
    candidates = []
    for match in re.finditer(r"ebitda", lower):
        start = max(0, match.start() - 800)
        end = match.start() + 1200
        near = lower[max(0, match.start() - 250):match.start() + 350]
        score = 0
        if re.search(r"\d{1,3}(,\d{2,3})+(\.\d+)?|\d+\.\d+", near):
            score += 2
        if any(u in near for u in ["crore", "million", "lakh", " mn", " cr"]):
            score += 2
        if any(p in near for p in ["ebitda is", "ebitda of", "ebitda stood", "ebitda was"]):
            score += 1
        candidates.append((score, start, end))
    if not candidates:
        return ""
    candidates.sort(key=lambda x: -x[0])
    chosen = []
    for score, start, end in candidates:
        if any(not (end < s or start > e) for s, e in chosen):
            continue
        chosen.append((start, end))
        if len(chosen) >= max_excerpts:
            break
    chosen.sort()
    return "\n\n--- EBITDA EXCERPT ---\n\n".join(text[s:e] for s, e in chosen)

def normalize_unit(unit_text):
    u = str(unit_text or "").lower()
    if "million" in u or u.strip() in ("mn", "rs mn", "inr mn"):
        return "million"
    if "lakh" in u or "lac" in u:
        return "lakh"
    if "thousand" in u:
        return "thousand"
    if "billion" in u:
        return "billion"
    if "crore" in u or u.strip() in ("cr", "crs"):
        return "crore"
    return ""

def revenue_anchor_value(text):
    # P&L excerpt se consolidated Revenue ka exact number nikalo.
    # Revenue note ka sahi (consolidated) window chunne me ye anchor
    # kaam aayega, standalone note galti se nahi chuna jayega.
    excerpts = get_dashboard_excerpts(text)
    m = re.search(r"revenue\s+from\s+operations.{0,40}?([\d,]+\.\d{2})", excerpts.lower(), re.DOTALL)
    return m.group(1) if m else ""

def get_notes_excerpts(text, anchors=None):
    # Kharch ka bifurcation P&L ke baad wale notes me hota hai: employee
    # benefits note, other expenses note (marketing yahi hota hai) aur
    # finance costs note. Har note ka sabse achha window nikalo.
    # P&L statement wale windows skip karo, note wale khaas shabdon
    # (salaries, rent, interest...) wale windows ko zyada score do.
    anchors = anchors or {}
    # Consolidated P&L ke baad wale windows ko preference do, kyunki
    # standalone notes aam taur par consolidated statements se pehle aate hain.
    pl_match = re.search(r"consolidated\s+statement\s+of\s+profit\s+and\s+loss", text.lower())
    pl_pos = pl_match.start() if pl_match else -1
    patterns = {
        "REVENUE FROM OPERATIONS NOTE": (r"revenue\s+from\s+operations", ["sale of products", "sale of services", "other operating", "marketplace", "commission", "logistics", "advertising revenue", "subscription"]),
        "OTHER INCOME NOTE": (r"other\s+income", ["interest income", "fair value", "dividend", "gain on", "rental income", "miscellaneous income"]),
        "EMPLOYEE BENEFITS EXPENSE NOTE": (r"employee\s+benefits?\s+expense", ["salaries", "provident", "gratuity", "share based", "wages", "bonus"]),
        "OTHER EXPENSES NOTE": (r"other\s+expenses", ["rent", "advertis", "marketing", "promotion", "power", "freight", "professional", "travelling", "logistics", "insurance", "repairs"]),
        "FINANCE COSTS NOTE": (r"finance\s+costs", ["interest on", "borrowings", "lease", "unwinding", "bank charges"]),
        "SEGMENT NOTE": (r"segment\s+revenue", ["marketplace", "segment", "total segment revenue", "segment results", "external customers"]),
    }
    parts = []
    lower = text.lower()
    for label, (pat, keywords) in patterns.items():
        best, best_score = "", -1
        for m in re.finditer(pat, lower):
            window = text[m.start(): m.start() + 5000]
            wlow = window.lower()
            if "revenue from operations" in wlow and "total income" in wlow:
                continue  # ye P&L statement hai, note nahi
            if "profit before" in wlow and "total expenses" in wlow:
                continue  # ye P&L ka aage wala hissa hai, note nahi
            nums = len(re.findall(r"\d[\d,]*\.\d{2}", window))
            kw_hits = sum(1 for k in keywords if k in wlow)
            # Numbers ki ginti ko cap karo, warna Schedule III jaisi badi
            # tables asli note ko hara deti hain. Note wale shabdon ko
            # sabse zyada weight do.
            score = min(nums, 25) + (5 if "total" in wlow else 0) + kw_hits * 15
            if "year ended" in wlow[:400]:
                score += 6
            if "year ended" in wlow[:150]:
                score += 15  # heading ke turant baad Year ended = note table
            # Table jaisi lines (ek line me dono saal ke numbers) note ki pehchan hai
            two_col_lines = len(re.findall(r"\d[\d,]*\.\d{2}\s+\d[\d,]*\.\d{2}", window))
            score += min(two_col_lines, 10) * 4
            if pl_pos >= 0 and m.start() > pl_pos:
                score += 20  # consolidated statements ke baad wala note
            anchor = anchors.get(label, "")
            if anchor and (anchor in window or anchor.replace(",", "") in window.replace(",", "")):
                score += 50  # window me consolidated total hai = sahi note
            if score > best_score:
                best, best_score = window, score
        if best and best_score >= 8:
            parts.append(f"--- {label} ---\n\n{best}")
    return "\n\n".join(parts)

def detect_statement_unit(dashboard_text, data):
    # Dashboard hamesha Rs crore me dikhega. Pehle Gemini ka bataya Unit lo,
    # warna P&L header ke shuru wale hisse se unit dhoondho.
    unit = normalize_unit(data.get("Unit", ""))
    if unit:
        return unit
    head = dashboard_text.lower()[:4000]
    # Sirf "in million / in crores" jaisi unit line pakdo, taaki
    # "10 million litres" jaisi capacity wali line galti se unit na ban jaye.
    patterns = {
        "million": r"\bin\s*(rs\.?|inr|₹|`)?\s*million\b",
        "crore": r"\bin\s*(rs\.?|inr|₹|`)?\s*crores?\b",
        "lakh": r"\bin\s*(rs\.?|inr|₹|`)?\s*lakhs?\b",
        "thousand": r"\bin\s*(rs\.?|inr|₹|`)?\s*thousands?\b",
        "billion": r"\bin\s*(rs\.?|inr|₹|`)?\s*billions?\b",
    }
    best_unit, best_pos = "", None
    for name, pattern in patterns.items():
        m = re.search(pattern, head)
        if m and (best_pos is None or m.start() < best_pos):
            best_unit, best_pos = name, m.start()
    return best_unit

def to_crore(value, unit):
    # Rs million / 10 = Rs crore (17,485 million = 1,748.5 crore)
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    factors = {"million": 0.1, "lakh": 0.01, "thousand": 0.0001, "billion": 100.0, "crore": 1.0}
    return v * factors.get(unit, 1.0)

def format_money(value, unit):
    if unit in ("million", "lakh", "thousand", "billion", "crore"):
        v = to_crore(value, unit)
        sign = "-" if v < 0 else ""
        return f"{sign}₹{abs(v):,.2f} cr"
    return f"{value}"

def parse_dashboard_json(response_text):
    # Gemini kabhi code fence ya extra text bhej deta hai. Pehla pura
    # JSON object dhoondho jisme dashboard ke numbers hon, greedy
    # regex par bharosa mat karo.
    cleaned = response_text.replace("```json", " ").replace("```", " ")
    for start in [m.start() for m in re.finditer(r"\{", cleaned)]:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(cleaned)):
            ch = cleaned[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            data = json.loads(cleaned[start:i + 1])
                        except Exception:
                            break
                        if isinstance(data, dict) and "Total Revenue" in data:
                            return data
                        break
    return None

def validate_dashboard_data(data):
    # Gemini kabhi ek digit galat padh deta hai (8051.91 ki jagah 7851.91).
    # P&L ke apne numbers se cross-check karo: Revenue = Total Income -
    # Other Income, aur calculated EBITDA components se code me banao,
    # taaki arithmetic Gemini ke bharose na rahe.
    notes = []

    def num(key):
        try:
            return float(str(data.get(key, 0)).replace(",", ""))
        except (TypeError, ValueError):
            return 0.0

    total_income = num("Total Income")
    other_income = num("Other Income")
    revenue = num("Total Revenue")
    if total_income > 0 and revenue > 0:
        implied = total_income - other_income
        if implied > 0 and abs(implied - revenue) > max(1.0, total_income * 0.001):
            data["Total Revenue"] = round(implied, 2)
            notes.append("Revenue Total Income minus Other Income se verify karke correct kiya")

    if str(data.get("EBITDA_basis", "")).lower() == "calculated":
        pbt_before_exceptional = num("Profit Before Exceptional Items and Tax")
        finance_costs = num("Finance Costs")
        depreciation = num("Depreciation and Amortisation")
        if pbt_before_exceptional != 0 and (finance_costs != 0 or depreciation != 0):
            data["EBITDA"] = round(pbt_before_exceptional + finance_costs + depreciation - other_income, 2)
            notes.append("EBITDA P&L components se code me calculate kiya")

    # Notes ke total P&L ki line se match hone chahiye. Mismatch ho to
    # caption me bata do, taaki user numbers dhyan se dekhe.
    def line_value(lines, keyword):
        for ln in lines or []:
            if keyword in str(ln.get("label", "")).lower():
                try:
                    return float(str(ln.get("current", 0)).replace(",", ""))
                except (TypeError, ValueError):
                    return 0.0
        return 0.0

    def note_total(lines):
        total = line_value(lines, "total")
        if total:
            return total
        values = []
        for ln in lines or []:
            try:
                values.append(float(str(ln.get("current", 0)).replace(",", "")))
            except (TypeError, ValueError):
                pass
        # Total line bina label ke ho sakti hai: agar koi line baaki
        # lines ke jod ke barabar hai, wahi total hai.
        for v in values:
            if v and abs(v - (sum(values) - v)) <= max(1.0, abs(v) * 0.01):
                return v
        return sum(values)

    pl_lines = data.get("PL_Lines") or []
    checks = [
        ("Revenue note", note_total(data.get("Revenue_Breakup")), revenue),
        ("Segment revenue", note_total(data.get("Segment_Revenue")), revenue),
        ("Other income note", note_total(data.get("Other_Income_Breakup")), other_income),
        ("Employee note", note_total(data.get("Employee_Cost")), line_value(pl_lines, "employee")),
        ("Other expenses note", note_total(data.get("Other_Expenses")), line_value(pl_lines, "other expenses")),
        ("Finance costs note", note_total(data.get("Finance_Costs")), num("Finance Costs")),
    ]
    for name, note_val, pl_val in checks:
        if note_val and pl_val and abs(note_val - pl_val) > max(1.0, abs(pl_val) * 0.01):
            notes.append(f"{name} ka total P&L se match nahi hua, bifurcation dhyan se dekho")

    return data, notes

def extract_dashboard(model, dashboard_text):
    # Dashboard prompt ek jagah rakho taaki Docling table adhoora nikle
    # to fallback text se dobara try ho sake.
    prompt = f"""
    Extract basic financial metrics from this annual report. Return ONLY a valid JSON.
    Use the AUDITED CONSOLIDATED figures for the latest financial year if they are present.
    Prefer the Consolidated Statement of Profit and Loss over proforma highlights.
    The Profit and Loss may be given as a markdown table with separate year columns. Use the latest financial year column only.
    Total Revenue means Revenue from operations. Total Expenses means Total expenses in that statement.
    EBITDA: decide the EBITDA_basis first. A stated EBITDA counts as consolidated-basis only if the text around it says consolidated, or the revenue figure near it matches the consolidated Revenue from operations in the P&L table. Do not use EBITDA (Pre-IndAS 116) as EBITDA, and do not use a percentage.
    If a consolidated-basis EBITDA value is stated, set EBITDA_basis to "stated-consolidated" and use that value.
    If no consolidated-basis EBITDA is stated, or the only stated EBITDA is standalone/company-only (the revenue near it differs from the consolidated Revenue from operations), set EBITDA_basis to "calculated" and calculate consolidated EBITDA from the P&L table: Profit before exceptional items and tax + Finance costs + Depreciation and amortisation expense - Other income. If the statement has no "before exceptional items" line, use Profit before tax and add back exceptional losses or subtract exceptional gains shown in the statement.
    Do not return 0 for EBITDA if the P&L table contains the components needed for this calculation.
    Net Profit/Loss means Profit for the year.
    Also return these Profit and Loss components in the same unit, using 0 only if truly absent: Total Income, Other Income, Profit Before Exceptional Items and Tax, Finance Costs, Depreciation and Amortisation. If the statement has no "before exceptional items" line, compute Profit Before Exceptional Items and Tax as Profit Before Tax minus Exceptional Items, treating an exceptional gain as positive and an exceptional loss as negative.
    Also extract the FULL Profit and Loss statement and the expense note bifurcations:
    - "PL_Lines": every line of the Consolidated Statement of Profit and Loss in order, each as {{"label": "exact label from statement", "current": latest year value, "previous": previous year value}}. Include revenue breakup lines, other income, total income, every expense line, total expenses, profit before exceptional items and tax, exceptional items, profit before tax, tax lines, profit for the year, other comprehensive income and total comprehensive income if present. Use negative numbers for losses or amounts shown in brackets. Do not skip any line that has a value.
    - "Revenue_Breakup": every line of the Revenue from operations note (sale of products, sale of services, other operating revenue, marketplace/logistics/commission lines etc.) including its Total line, in the same label/current/previous format. If the note gives a breakup by segment, geography or product category, include those lines too. If a total row has no label in the note, label it "Total".
    - "Other_Income_Breakup": every line of the Other income note (interest income, fair value gains, dividend etc.) including its Total line, in the same format.
    - "Employee_Cost": every line of the Employee benefits expense note (salaries and wages, provident fund, gratuity, share based payment etc.) including its Total line, in the same label/current/previous format.
    - "Other_Expenses": every line of the Other expenses note (advertising, marketing, rent, power and fuel, freight, professional fees etc.) including its Total line, in the same format.
    - "Finance_Costs": every line of the Finance costs note including its Total line, in the same format.
    - "Segment_Revenue": from the Segment note, every segment's revenue line (for example Marketplace, New Initiatives, India, International) including the Total segment revenue line, in the same label/current/previous format. Use external customer revenue if the note separates it.
    - "Segment_Result": from the Segment note, every segment's profit or loss line (segment results) including the total, in the same format. Use negative numbers for losses.
    - "EPS_Basic" and "EPS_Diluted": earnings per share for the latest year in rupees (do not convert these).
    If a note is not in the text, return an empty list for it. Do not invent lines or numbers.
    Unit means the money unit stated in the Profit and Loss statement header, for example million, crore or lakh.
    Return the money numbers only, without commas or currency symbols, in that same statement unit. The app converts them to crore for display.
    If a figure is not in the text, use 0. Do not invent numbers.
    Format: {{"EBITDA_basis": "stated-consolidated or calculated", "Unit": "million or crore or lakh", "Total Revenue": 0, "Total Expenses": 0, "EBITDA": 0, "Net Profit/Loss": 0, "Total Income": 0, "Other Income": 0, "Profit Before Exceptional Items and Tax": 0, "Finance Costs": 0, "Depreciation and Amortisation": 0, "EPS_Basic": 0, "EPS_Diluted": 0, "PL_Lines": [], "Revenue_Breakup": [], "Other_Income_Breakup": [], "Segment_Revenue": [], "Segment_Result": [], "Employee_Cost": [], "Other_Expenses": [], "Finance_Costs": []}}
    Text: {dashboard_text}
    """
    response = model.generate_content(prompt)
    return parse_dashboard_json(response.text)

def find_pl_page(pdf_reader):
    # Audited P&L kis PDF page par hai? Docling ko sirf wahi pages denge,
    # puri 500-page report convert karna bahut slow hoga.
    # Heading is page par ho, Revenue isi ya agle page par ho sakta hai
    # (kuch reports me P&L do pages me banta hota hai). Double space
    # wale heading ke liye \s+ use karo.
    pages_text = [(page.extract_text() or "").lower() for page in pdf_reader.pages]
    standalone_page = None
    for i, t in enumerate(pages_text):
        nxt = pages_text[i + 1] if i + 1 < len(pages_text) else ""
        both = t + "\n" + nxt
        has_revenue = re.search(r"revenue\s+from\s+operations", both)
        has_totals = re.search(r"total\s+(income|expenses)", both)
        if not (has_revenue and has_totals):
            continue
        if re.search(r"consolidated\s+statement\s+of\s+profit\s+and\s+loss", t):
            return i + 1
        if standalone_page is None and re.search(r"standalone\s+statement\s+of\s+profit\s+and\s+loss", t):
            standalone_page = i + 1
    return standalone_page

@st.cache_resource(show_spinner=False)
def get_docling_converter():
    # Docling table ki structure (rows/columns) bachakar markdown table deta hai,
    # isliye saal wale columns mix nahi hote. OCR off hai kyunki annual reports
    # me text pehle se hota hai, isse speed bhi badhti hai.
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode, TableStructureOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
        opts = PdfPipelineOptions()
        opts.do_ocr = False
        opts.table_structure_options = TableStructureOptions(mode=TableFormerMode.FAST)
        return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
    except Exception:
        return None

def docling_gate_ok(md):
    # Loss-making companies ke P&L me "Loss for the year" likha hota hai,
    # "Profit for the year" nahi. Dono wording accept karo.
    md_lower = (md or "").lower()
    return bool(
        re.search(r"revenue\s+from\s+operations", md_lower)
        and re.search(r"(profit|loss)\s*(/\(loss\))?\s*for\s+the\s+(year|period)", md_lower)
        and re.search(r"total\s+expenses", md_lower)
    )

def docling_pl_markdown(pdf_bytes, pl_page):
    if not pl_page:
        return ""
    converter = get_docling_converter()
    if converter is None:
        return ""
    tmp_path = None
    try:
        # Poori 500-page PDF Docling ko mat do. Sirf P&L wale pages ki chhoti
        # PDF banao, conversion bahut fast ho jata hai.
        reader = PyPDF2.PdfReader(io.BytesIO(pdf_bytes))
        total_pages = len(reader.pages)
        def convert_pages(page_numbers):
            writer = PyPDF2.PdfWriter()
            for p in page_numbers:
                if 1 <= p <= total_pages:
                    writer.add_page(reader.pages[p - 1])
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                writer.write(tmp)
                path = tmp.name
            try:
                result = converter.convert(path)
                return result.document.export_to_markdown()
            finally:
                if os.path.exists(path):
                    os.remove(path)
        # Pehle sirf P&L page try karo (zyadaatar P&L ek page par hota hai).
        md = convert_pages([pl_page])
        if not docling_gate_ok(md):
            md = convert_pages([pl_page, pl_page + 1])
        return md
    except Exception:
        return ""

def get_dashboard_text(text, pdf_bytes, pl_page):
    # Pehle Docling se asli P&L table (markdown) nikalo. EBITDA P&L me nahi
    # hota, isliye uska excerpt PyPDF2 text se jodo. Docling fail ho jaye
    # to purana PyPDF2 excerpt tareeka chalega, app rukega nahi.
    md = docling_pl_markdown(pdf_bytes, pl_page)
    notes_part = get_notes_excerpts(text, {"REVENUE FROM OPERATIONS NOTE": revenue_anchor_value(text), "SEGMENT NOTE": revenue_anchor_value(text)})
    if md and docling_gate_ok(md):
        ebitda_part = get_ebitda_excerpts(text)
        st.session_state.dashboard_source = "Docling table (P&L pages) + EBITDA excerpts"
        result = md
        if ebitda_part:
            result += "\n\n--- EBITDA EXCERPTS ---\n\n" + ebitda_part
        if notes_part:
            result += "\n\n" + notes_part
        return result
    st.session_state.dashboard_source = "PyPDF2 text excerpt (Docling fallback)"
    result = get_dashboard_excerpts(text)
    if notes_part:
        result += "\n\n" + notes_part
    return result

def build_source_caption(base_source, data, validation_notes, dashboard_text):
    # Caption me source, EBITDA basis, validation notes aur unit note jodo.
    caption = base_source
    basis = str((data or {}).get("EBITDA_basis", "")).lower()
    if basis == "calculated" and not any("EBITDA" in note for note in validation_notes):
        caption += " | EBITDA P&L se calculate kiya gaya"
    elif basis == "stated-consolidated":
        caption += " | EBITDA report me stated (consolidated)"
    for note in validation_notes:
        caption += " | " + note
    unit = detect_statement_unit(dashboard_text, data)
    unit_notes = {
        "million": " | PDF unit ₹ million tha, ₹ crore me convert karke dikhaya hai (÷10)",
        "lakh": " | PDF unit ₹ lakh tha, ₹ crore me convert karke dikhaya hai (÷100)",
        "thousand": " | PDF unit ₹ thousand tha, ₹ crore me convert karke dikhaya hai",
        "billion": " | PDF unit ₹ billion tha, ₹ crore me convert karke dikhaya hai",
        "crore": " | PDF unit ₹ crore hai",
    }
    caption += unit_notes.get(unit, " | PDF unit clear nahi, numbers statement unit me hain")
    return caption, unit

def finalize_dashboard(data, dashboard_text, base_source):
    # Numbers cross-check karke session me save karo, caption ke saath.
    data, validation_notes = validate_dashboard_data(data)
    caption, unit = build_source_caption(base_source, data, validation_notes, dashboard_text)
    st.session_state.dashboard_data = data
    st.session_state.dashboard_source = caption
    st.session_state.dashboard_unit = unit
    return data

def render_metrics(container, data, unit, heading):
    with container.container():
        st.write(heading)
        row1_col1, row1_col2 = st.columns(2)
        row1_col1.metric("Total Revenue", format_money(data.get('Total Revenue', 0), unit))
        row1_col2.metric("Total Expenses", format_money(data.get('Total Expenses', 0), unit))
        row2_col1, row2_col2 = st.columns(2)
        row2_col1.metric("EBITDA", format_money(data.get('EBITDA', 0), unit))
        row2_col2.metric("Net Profit/Loss", format_money(data.get('Net Profit/Loss', 0), unit))

def lines_dataframe(lines, unit):
    # P&L / note lines ko table banao: current year, previous year, change %.
    rows = []
    for ln in lines or []:
        label = str(ln.get("label", "")).strip()
        if not label:
            continue
        cur = _num(ln, "current")
        prev = _num(ln, "previous")
        change = round((cur - prev) / abs(prev) * 100, 1) if prev else None
        rows.append({
            "Item": label,
            "Current Year (₹ cr)": round(to_crore(cur, unit), 2),
            "Previous Year (₹ cr)": round(to_crore(prev, unit), 2),
            "Change %": change,
        })
    return pd.DataFrame(rows)

def find_line(lines, keywords):
    # Label me keyword wali pehli line ka current value do.
    for ln in lines or []:
        label = str(ln.get("label", "")).lower()
        if any(k in label for k in keywords):
            return _num(ln, "current")
    return 0.0

def note_total_value(lines):
    total = find_line(lines, ["total"])
    if total:
        return total
    return sum(_num(ln, "current") for ln in lines or [])

def render_detail_sections(data, unit):
    # 4 metrics ke baad poori detail: ratios, poora P&L, kharch ka
    # bifurcation aur kharch ka chart.
    revenue = _num(data, "Total Revenue")
    ebitda = _num(data, "EBITDA")
    pat = _num(data, "Net Profit/Loss")
    pl_lines = data.get("PL_Lines") or []
    revenue_lines = data.get("Revenue_Breakup") or []
    other_income_lines = data.get("Other_Income_Breakup") or []
    employee_lines = data.get("Employee_Cost") or []
    other_lines = data.get("Other_Expenses") or []
    finance_lines = data.get("Finance_Costs") or []

    st.write("### 📈 Important Ratios")
    rev_prev = 0.0
    for ln in pl_lines:
        if "revenue from operations" in str(ln.get("label", "")).lower():
            rev_prev = _num(ln, "previous")
            break
    rev_growth = round((revenue - rev_prev) / abs(rev_prev) * 100, 1) if rev_prev else None
    emp_total = note_total_value(employee_lines) or find_line(pl_lines, ["employee"])
    r1c1, r1c2 = st.columns(2)
    r1c1.metric("EBITDA Margin", f"{ebitda / revenue * 100:.1f}%" if revenue else "—")
    r1c2.metric("Net Profit Margin", f"{pat / revenue * 100:.1f}%" if revenue else "—")
    r2c1, r2c2 = st.columns(2)
    r2c1.metric("Revenue Growth (YoY)", f"{rev_growth:+.1f}%" if rev_growth is not None else "—")
    r2c2.metric("Employee Cost (Revenue ka %)", f"{emp_total / revenue * 100:.1f}%" if revenue and emp_total else "—")
    marketing = sum(
        _num(ln, "current") for ln in other_lines
        if any(k in str(ln.get("label", "")).lower() for k in ["advertis", "marketing", "promotion", "brand"])
    )
    if marketing:
        st.info(f"📣 Marketing/Advertising kharch: {format_money(marketing, unit)} (Revenue ka {marketing / revenue * 100:.1f}%)" if revenue else f"📣 Marketing/Advertising kharch: {format_money(marketing, unit)}")
    eps_b = _num(data, "EPS_Basic")
    eps_d = _num(data, "EPS_Diluted")
    if eps_b or eps_d:
        st.caption(f"EPS: Basic ₹{eps_b:.2f} | Diluted ₹{eps_d:.2f} (per share)")

    if revenue_lines:
        st.write("### 💰 Revenue ka Bifurcation")
        st.caption("Total Revenue kahan kahan se aaya, har hisse ke saath.")
        st.dataframe(lines_dataframe(revenue_lines, unit), hide_index=True, use_container_width=True)
        rev_rows = []
        for ln in revenue_lines:
            label = str(ln.get("label", "")).strip()
            if label and "total" not in label.lower():
                val = to_crore(_num(ln, "current"), unit)
                if val:
                    rev_rows.append({"Revenue Source": label, "₹ crore": round(val, 2)})
        if rev_rows:
            st.write("### 📊 Revenue kahan se aaya (₹ crore)")
            st.bar_chart(pd.DataFrame(rev_rows).set_index("Revenue Source"))
    if other_income_lines:
        st.write("### 💵 Other Income ka Bifurcation")
        st.dataframe(lines_dataframe(other_income_lines, unit), hide_index=True, use_container_width=True)
    segment_rev_lines = data.get("Segment_Revenue") or []
    segment_res_lines = data.get("Segment_Result") or []
    if segment_rev_lines:
        st.write("### 🧩 Segment-wise Revenue")
        st.caption("Company ke har business hisse (segment) se kitna revenue aaya.")
        st.dataframe(lines_dataframe(segment_rev_lines, unit), hide_index=True, use_container_width=True)
    if segment_res_lines:
        st.write("### 🧩 Segment-wise Profit/Loss")
        st.caption("Har segment ne kitna profit ya loss kiya.")
        st.dataframe(lines_dataframe(segment_res_lines, unit), hide_index=True, use_container_width=True)
    if pl_lines:
        st.write("### 🧾 Poora P&L Statement")
        st.dataframe(lines_dataframe(pl_lines, unit), hide_index=True, use_container_width=True)
    if employee_lines:
        st.write("### 👥 Employee Kharch ka Bifurcation")
        st.dataframe(lines_dataframe(employee_lines, unit), hide_index=True, use_container_width=True)
    if other_lines:
        st.write("### 🛒 Other Expenses ka Bifurcation")
        st.caption("Marketing/Advertising ka kharch isi table me hota hai.")
        st.dataframe(lines_dataframe(other_lines, unit), hide_index=True, use_container_width=True)
    if finance_lines:
        st.write("### 🏦 Finance Costs ka Bifurcation")
        st.dataframe(lines_dataframe(finance_lines, unit), hide_index=True, use_container_width=True)

    # Kharch kahan gaya: P&L ki expense lines (Total Income ke baad se
    # Total Expenses tak) ka bar chart.
    expense_rows = []
    in_expenses = False
    for ln in pl_lines:
        label = str(ln.get("label", "")).strip()
        low = label.lower()
        if "total income" in low:
            in_expenses = True
            continue
        if "total expenses" in low:
            break
        if in_expenses and label:
            val = to_crore(_num(ln, "current"), unit)
            if val:
                expense_rows.append({"Kharch": label, "₹ crore": round(val, 2)})
    if expense_rows:
        st.write("### 📊 Kharch kahan gaya (₹ crore)")
        chart_df = pd.DataFrame(expense_rows).set_index("Kharch")
        st.bar_chart(chart_df)

def _num(d, key):
    try:
        return float(str((d or {}).get(key, 0)).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0

uploaded_file = st.file_uploader("Upload Annual Report (PDF)", type=['pdf'])

# Docling ke models load hone me time lagta hai. App khulte hi load shuru
# kar do, taaki user ke PDF chunne tak engine taiyaar ho jaye.
if not st.session_state.get("docling_warmed"):
    st.session_state.docling_warmed = True
    with st.spinner("Table engine taiyaar ho raha hai (sirf pehli baar, thoda time lagega)..."):
        get_docling_converter()

if uploaded_file is not None:
    # Nayi file aayi hai toh sirf ek baar process karo.
    # Naam ke saath size bhi rakho, taaki same naam wali dusri PDF bhi chal jaye.
    file_key = f"{uploaded_file.name}:{uploaded_file.size}"
    if st.session_state.current_file != file_key:
        st.session_state.current_file = file_key
        st.session_state.chat_history = [] # Nayi report daalne par purani chat clear ho jayegi
        # Purani report ka dashboard nayi report par na dikhe, isliye sab reset karo
        st.session_state.dashboard_data = None
        st.session_state.dashboard_source = ""
        st.session_state.dashboard_unit = ""
        st.session_state.pdf_text = ""
        
        start_time = time.time()
        fast_slot = st.empty()
        with st.status("PDF process ho raha hai...", expanded=True) as status:
            try:
                # Step 1: PDF ka text nikalo (chat ke liye pura text chahiye)
                status.write("1/3 PDF padh raha hu...")
                pdf_bytes = uploaded_file.getvalue()
                pdf_reader = PyPDF2.PdfReader(io.BytesIO(pdf_bytes))
                text = ""
                for page in range(len(pdf_reader.pages)):
                    text += (pdf_reader.pages[page].extract_text() or "") + "\n"
                st.session_state.pdf_text = text
                pl_page = find_pl_page(pdf_reader)
                model = genai.GenerativeModel(get_best_model())

                # Step 2: Fast result. PyPDF2 text se turant numbers nikalo
                # aur dashboard dikha do, taaki user ko 3-4 minute na rukna pade.
                status.write("2/3 Fast numbers nikal raha hu...")
                fast_text = get_dashboard_excerpts(text)
                notes_part = get_notes_excerpts(text, {"REVENUE FROM OPERATIONS NOTE": revenue_anchor_value(text), "SEGMENT NOTE": revenue_anchor_value(text)})
                if notes_part:
                    fast_text += "\n\n" + notes_part
                fast_data = extract_dashboard(model, fast_text)
                have_fast = False
                if fast_data is not None and _num(fast_data, "Total Revenue") != 0:
                    fast_data = finalize_dashboard(fast_data, fast_text, "Fast result (PyPDF2 text) | Docling verification chal raha hai")
                    render_metrics(fast_slot, fast_data, st.session_state.dashboard_unit, "### 📊 Quick Overview (fast result, verification chal raha hai...)")
                    have_fast = True
                    status.write(f"Fast dashboard taiyaar hai ({int(time.time() - start_time)} second me). Ab table se verify kar raha hu...")

                # Step 3: Docling se asli P&L table nikal kar verify karo.
                # Docling result sahi ho to dashboard usse update ho jayega.
                status.write("3/3 P&L table se verify kar raha hu (pehli baar slow hota hai)...")
                fast_caption = st.session_state.dashboard_source
                fast_unit = st.session_state.dashboard_unit
                docling_text = get_dashboard_text(text, pdf_bytes, pl_page)
                docling_ok = st.session_state.dashboard_source.startswith("Docling")
                if docling_ok:
                    doc_data = extract_dashboard(model, docling_text)
                    # Docling table kabhi adhoora nikalta hai (Total Expenses 0).
                    # Aisa ho to fast result hi final rakho.
                    if doc_data is not None and _num(doc_data, "Total Expenses") != 0 and _num(doc_data, "Total Revenue") != 0:
                        finalize_dashboard(doc_data, docling_text, "Docling table (P&L pages) + EBITDA excerpts")
                        status.write("Verification ho gaya. Dashboard final hai.")
                    elif have_fast:
                        st.session_state.dashboard_source = fast_caption.replace(" | Docling verification chal raha hai", " | Docling table adhoora tha, fast result final hai")
                        st.session_state.dashboard_unit = fast_unit
                        status.write("Docling table adhoora nikla, fast result hi final hai.")
                elif have_fast:
                    st.session_state.dashboard_source = fast_caption.replace(" | Docling verification chal raha hai", " | Docling se table nahi mila, fast result final hai")
                    st.session_state.dashboard_unit = fast_unit
                    status.write("Docling se table nahi mila, fast result hi final hai.")

                fast_slot.empty()
                if st.session_state.dashboard_data:
                    status.update(label=f"Dashboard taiyaar hai (kul {int(time.time() - start_time)} second lage)", state="complete")
                else:
                    # Fail hone par current_file reset karo taaki dobara try ho sake
                    st.session_state.current_file = ""
                    status.update(label="Dashboard numbers nahi mile", state="error")
                    st.error("Dashboard numbers nahi mile. PDF dobara upload karke try karo.")
            except Exception as e:
                fast_slot.empty()
                st.session_state.current_file = ""
                status.update(label="Error aa gaya", state="error")
                st.error(f"Error reading file: {e}")

    # --- PART 1: Top Dashboard ---
    if st.session_state.dashboard_data:
        st.write("### 📊 Quick Overview")
        d = st.session_state.dashboard_data
        unit = st.session_state.dashboard_unit
        # Phone par 4 columns me numbers kat jate hain, isliye 2x2 grid rakho
        row1_col1, row1_col2 = st.columns(2)
        row1_col1.metric("Total Revenue", format_money(d.get('Total Revenue', 0), unit))
        row1_col2.metric("Total Expenses", format_money(d.get('Total Expenses', 0), unit))
        row2_col1, row2_col2 = st.columns(2)
        row2_col1.metric("EBITDA", format_money(d.get('EBITDA', 0), unit))
        row2_col2.metric("Net Profit/Loss", format_money(d.get('Net Profit/Loss', 0), unit))
        if st.session_state.dashboard_source:
            st.caption(f"Numbers kahan se aaye: {st.session_state.dashboard_source}")
        render_detail_sections(d, unit)
        st.divider()

        # --- PART 2: AI Chat Interface ---
    st.write("### 💬 Chat with the Report")
    st.caption("Pucho report ki deep details: 'Blinkit ka AOV kya tha?', 'Total kitne dark stores open huye?', ya 'CM1 margins batao'")

    for msg in st.session_state.chat_history:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    if user_q := st.chat_input("Ask any deep detail from the report..."):
        st.session_state.chat_history.append({"role": "user", "content": user_q})
        with st.chat_message("user"):
            st.markdown(user_q)
        
        with st.chat_message("assistant"):
            with st.spinner("Report ke saare pages mein dhoondh raha hu..."):
                try:
                    # Yahan hum explicitly 'flash' model use kar rahe hain taaki 384 pages aaram se process ho sakein
                    chat_model = genai.GenerativeModel('gemini-2.5-flash')
                    
                    full_prompt = f"""
                    You are a highly skilled financial analyst. Use the provided annual report text to answer the user's question accurately. 
                    
                    STRICT LANGUAGE RULE: You MUST ALWAYS reply in Hinglish (a mix of Hindi and English, written entirely in the English alphabet/Roman script). 
                    DO NOT use pure Hindi script (Devanagari) under any circumstances. Keep the tone helpful and professional.
                    
                    MONEY UNIT RULE: Always present money values in ₹ crore. If the report statement unit is ₹ million, divide by 10 (example: ₹17,485 million = ₹1,748.5 crore). If it is ₹ lakh, divide by 100. If it is ₹ crore, keep it as is. Mention the original statement value in brackets only if it helps verification.
                    
                    If the exact numbers or information are not in the text, clearly state that you cannot find them in the report. Do not hallucinate or make up numbers.
                    
                    Report Text: {st.session_state.pdf_text}
                    
                    User Question: {user_q}
                    """
                    
                    ans = chat_model.generate_content(full_prompt)
                    st.markdown(ans.text)
                    st.session_state.chat_history.append({"role": "assistant", "content": ans.text})
                except Exception as e:
                    error_msg = f"Bhai, data process karne mein error aa gaya. Shayad PDF ka text limit se zyada bada hai. Error: {e}"
                    st.error(error_msg)
                    
