import streamlit as st
import pandas as pd
import google.generativeai as genai
import PyPDF2
import json
import re
import io
import os
import tempfile

# API Key setup
try:
    genai.configure(api_key=st.secrets["GEMINI_API_KEY"])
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

def get_best_model():
    # Large PDFs ke liye 'flash' model sabse best aur fast hota hai
    for m in genai.list_models():
        if 'generateContent' in m.supported_generation_methods and 'flash' in m.name:
            return m.name
    return "gemini-2.5-flash"

def get_dashboard_excerpts(text):
    # Dashboard ke numbers aksar report ke beech me hote hain (audited Profit and Loss),
    # pehle 100k characters me nahi. Isliye pehle asli P&L wala hissa dhoondho.
    lower = text.lower()
    excerpts = []

    def add_excerpt(start, length=6000):
        if start == -1:
            return
        snippet = text[start:start + length]
        if snippet and snippet not in excerpts:
            excerpts.append(snippet)

    # 1) Audited Consolidated P&L ko sabse pehle rakho
    for match in re.finditer(r"consolidated statement of profit and loss", lower):
        window = lower[match.start():match.start() + 6000]
        if "revenue from operations" in window and "profit for the year" in window:
            add_excerpt(match.start(), 6000)
            break

    # 2) Agar consolidated na mile to standalone P&L lo
    if not excerpts:
        for match in re.finditer(r"standalone statement of profit and loss", lower):
            window = lower[match.start():match.start() + 6000]
            if "revenue from operations" in window:
                add_excerpt(match.start(), 6000)
                break

    # 3) EBITDA aksar P&L me nahi, Directors Report / performance review me hota hai
    for match in re.finditer(r"ebitda is", lower):
        add_excerpt(max(0, match.start() - 1500), 3500)
        break
    if not any("ebitda" in e.lower() for e in excerpts):
        idx = lower.find("ebitda")
        add_excerpt(max(0, idx - 1000), 3500)

    if excerpts:
        return "\n\n--- EXCERPT ---\n\n".join(excerpts)

    # Fallback: koi P&L na mile to purana tareeka
    return text[:100000]

def get_ebitda_excerpt(text):
    lower = text.lower()
    for match in re.finditer(r"ebitda is", lower):
        return text[max(0, match.start() - 1500):match.start() + 2000]
    idx = lower.find("ebitda")
    if idx != -1:
        return text[max(0, idx - 1000):idx + 2500]
    return ""

def find_pl_page(pdf_reader):
    # Audited P&L kis PDF page par hai? Docling ko sirf wahi pages denge,
    # puri 500-page report convert karna bahut slow hoga.
    standalone_page = None
    for i, page in enumerate(pdf_reader.pages):
        t = (page.extract_text() or "").lower()
        if "consolidated statement of profit and loss" in t and "revenue from operations" in t and "profit for the year" in t:
            return i + 1
        if standalone_page is None and "standalone statement of profit and loss" in t and "revenue from operations" in t:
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

def docling_pl_markdown(pdf_bytes, pl_page):
    if not pl_page:
        return ""
    converter = get_docling_converter()
    if converter is None:
        return ""
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp.write(pdf_bytes)
            tmp_path = tmp.name
        result = converter.convert(tmp_path, page_range=(pl_page, pl_page + 1))
        return result.document.export_to_markdown()
    except Exception:
        return ""
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)

def get_dashboard_text(text, pdf_bytes, pl_page):
    # Pehle Docling se asli P&L table (markdown) nikalo. EBITDA P&L me nahi
    # hota, isliye uska excerpt PyPDF2 text se jodo. Docling fail ho jaye
    # to purana PyPDF2 excerpt tareeka chalega, app rukega nahi.
    md = docling_pl_markdown(pdf_bytes, pl_page)
    if md and "revenue from operations" in md.lower() and "profit for the year" in md.lower():
        ebitda_part = get_ebitda_excerpt(text)
        st.session_state.dashboard_source = "Docling table (P&L pages) + EBITDA excerpt"
        if ebitda_part:
            return md + "\n\n--- EBITDA EXCERPT ---\n\n" + ebitda_part
        return md
    st.session_state.dashboard_source = "PyPDF2 text excerpt (Docling fallback)"
    return get_dashboard_excerpts(text)

uploaded_file = st.file_uploader("Upload Annual Report (PDF)", type=['pdf'])

if uploaded_file is not None:
    # Nayi file aayi hai toh sirf ek baar process karo
    if st.session_state.current_file != uploaded_file.name:
        st.session_state.current_file = uploaded_file.name
        st.session_state.chat_history = [] # Nayi report daalne par purani chat clear ho jayegi
        
        with st.spinner("AI puri report padh raha hai... Docling se P&L table nikalne me 1-2 minute lag sakte hain ⏳"):
            try:
                # Text nikalna (chat ke liye pura text, dashboard ke liye Docling table)
                pdf_bytes = uploaded_file.getvalue()
                pdf_reader = PyPDF2.PdfReader(io.BytesIO(pdf_bytes))
                text = ""
                for page in range(len(pdf_reader.pages)):
                    text += (pdf_reader.pages[page].extract_text() or "") + "\n"
                st.session_state.pdf_text = text
                pl_page = find_pl_page(pdf_reader)

                # Upar ke dashboard ke liye basic summary nikalna.
                # Docling asli P&L pages ko markdown table me deta hai, isliye
                # latest year ke numbers purane saal se mix nahi hote.
                model = genai.GenerativeModel(get_best_model())
                dashboard_text = get_dashboard_text(text, pdf_bytes, pl_page)
                prompt = f"""
                Extract basic financial metrics from this annual report. Return ONLY a valid JSON.
                Use the AUDITED CONSOLIDATED figures for the latest financial year if they are present.
                Prefer the Consolidated Statement of Profit and Loss over proforma highlights.
                The Profit and Loss may be given as a markdown table with separate year columns. Use the latest financial year column only.
                Total Revenue means Revenue from operations. Total Expenses means Total expenses in that statement.
                EBITDA means the audited consolidated EBITDA stated in the report. Do not use EBITDA (Pre-IndAS 116) as EBITDA.
                Net Profit/Loss means Profit for the year.
                Return numbers only, without commas or currency symbols, in the same unit as the statement.
                If a figure is not in the text, use 0. Do not invent numbers.
                Format: {{"Total Revenue": 0, "Total Expenses": 0, "EBITDA": 0, "Net Profit/Loss": 0}}
                Text: {dashboard_text}
                """
                response = model.generate_content(prompt)
                match = re.search(r'\{.*\}', response.text, re.DOTALL)
                if match:
                    st.session_state.dashboard_data = json.loads(match.group(0))
            except Exception as e:
                st.error(f"Error reading file: {e}")

    # --- PART 1: Top Dashboard ---
    if st.session_state.dashboard_data:
        st.write("### 📊 Quick Overview")
        d = st.session_state.dashboard_data
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Total Revenue", f"{d.get('Total Revenue', 0)}")
        col2.metric("Total Expenses", f"{d.get('Total Expenses', 0)}")
        col3.metric("EBITDA", f"{d.get('EBITDA', 0)}")
        col4.metric("Net Profit/Loss", f"{d.get('Net Profit/Loss', 0)}")
        if st.session_state.dashboard_source:
            st.caption(f"Numbers kahan se aaye: {st.session_state.dashboard_source}")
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
                    
