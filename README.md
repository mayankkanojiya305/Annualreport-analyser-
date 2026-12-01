# Annual Report Analyser

A simple web app that reads a company annual report and explains its money numbers in simple words.

## What it does

1. You upload an annual report PDF.
2. The app reads the text from the PDF.
3. It shows a dashboard with:
   - Total Revenue
   - Total Expenses
   - EBITDA
   - Net Profit / Loss
4. You can chat with the report and ask questions about it.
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
- PyPDF2, to read PDF text
- Google Gemini, to find the numbers and answer questions
- pandas and plotly

## Note

Google has retired the `gemini-1.5-flash` model. This app now uses `gemini-2.5-flash`, which works with the current Gemini API.
