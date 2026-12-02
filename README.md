# Annual Report Analyser

A simple web app that reads a company annual report and explains its money numbers in simple words.

## What it does

1. You upload an annual report PDF.
2. The app reads the text from the PDF.
3. It finds the audited Profit and Loss pages and reads that table with Docling, so the latest year numbers do not mix with last year numbers.
4. It shows a dashboard with:
   - Total Revenue
   - Total Expenses
   - EBITDA
   - Net Profit / Loss

   Dashboard values are always shown in ₹ crore. If the report uses ₹ million, the app divides by 10 (for example, ₹17,485 million becomes ₹1,748.5 crore). ₹ lakh values are divided by 100.
5. You can chat with the report and ask questions about it.
   The app answers in Hinglish (Hindi mixed with English, written in Roman script).
   If a number is not in the report, it says so instead of making up a number.

Example questions you can ask:
- Blinkit ka AOV kya tha?
- Total kitne dark stores open hue?
- CM1 margins batao

## How to run

Install the needed packages:

```bash
pip install -r requirements.txt
```

Run the app:

```bash
streamlit run app.py
```

Then open the link Streamlit shows in your browser.

The first upload can take 1 to 2 minutes, because Docling loads its table-reading models the first time. After that it is faster. If Docling cannot read a table, the app falls back to plain PDF text, so the dashboard still works.

For EBITDA, the app first looks for a consolidated EBITDA value stated in the report. If the report does not state one (or states only a standalone company figure), the app calculates consolidated EBITDA from the Profit and Loss table and says so under the dashboard.

The app also cross-checks its own numbers before showing them: Revenue must equal Total Income minus Other Income, and a calculated EBITDA is rebuilt from the Profit and Loss components in code. If the AI misreads a digit, the dashboard corrects it and notes the correction under the numbers.

## Setup: Gemini API key

This app uses Google Gemini AI. You need a free Gemini API key.

1. Go to Google AI Studio: https://aistudio.google.com/apikey
2. Sign in with your Google account.
3. Click **Create API key** and copy the key.
4. Add the key as a Streamlit secret named `GEMINI_API_KEY`.

For a local run, create a file `.streamlit/secrets.toml` in this folder:

```toml
GEMINI_API_KEY = "paste-your-key-here"
```

For Streamlit Cloud, add the same secret in the app settings.

Do not share your API key in public code or in chat.

## Tech used

- Python
- Streamlit
- Docling, to read the Profit and Loss table with its rows and columns
- PyPDF2, to read PDF text for chat and as a fallback
- Google Gemini, to find the numbers and answer questions
- pandas and plotly

## Note

Google has retired the `gemini-1.5-flash` model. This app now uses `gemini-2.5-flash`, which works with the current Gemini API.
