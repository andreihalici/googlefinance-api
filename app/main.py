import logging
from pathlib import Path

import coloredlogs
from fastapi import FastAPI, HTTPException
from fastapi import Path as PathParam
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.errors import HttpError
from starlette.responses import RedirectResponse
from google_sheets import api_functionality

# Use colorlogs
coloredlogs.install()

# If modifying these scopes, delete the file token.json.
SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets"
]

# Resolve files from the project root, not the directory the server was started in.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = PROJECT_ROOT / "artifacts"
REALTIME_TEMPLATE = ARTIFACTS_DIR / "GOOGLEFINANCE-StocksRealTime-TEMPLATE.csv"
HISTORICAL_TEMPLATE = ARTIFACTS_DIR / "GOOGLEFINANCE-HistoricalMarketData-TEMPLATE.csv"

''' Generate required credentials to interact with Google Sheets API
More information: https://cloud.google.com/docs/authentication/provide-credentials-adc
'''
TOKEN_FILE = PROJECT_ROOT / "token.json"
CREDENTIALS_FILE = PROJECT_ROOT / "credentials.json"

creds = None
# The file token.json stores the user's access and refresh tokens, and is
# created automatically when the authorization flow completes for the first
# time.
if TOKEN_FILE.exists():
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
# If there are no (valid) credentials available, let the user log in.
if not creds or not creds.valid:
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        flow = InstalledAppFlow.from_client_secrets_file(
            str(CREDENTIALS_FILE), SCOPES)
        creds = flow.run_local_server(port=0)
    # Save the credentials for the next run
    with open(TOKEN_FILE, 'w') as token:
        token.write(creds.to_json())

app = FastAPI(
    title="googlefinance-api",
    description="API which allows to pull realtime and historical data from Google Finance using Google Sheets API ",
    version="0.2",
    license_info={
        "name": "GNU GENERAL PUBLIC LICENSE Version 3",
        "url": "https://www.gnu.org/licenses/gpl-3.0.en.html",
    },
)

# Ticker symbols as Google Finance accepts them, e.g. AAPL, NASDAQ:GOOG, BRK.B, .DJI.
# The symbol is pasted into a spreadsheet, so characters like commas, quotes and
# "=" must be rejected to stop them from adding cells or formulas.
TickerSymbol = PathParam(pattern=r"^[A-Za-z0-9.:_-]{1,30}$",
                         description="Ticker symbol, optionally with an exchange prefix (e.g. NASDAQ:GOOG)")


def fetch_sheet_values(ticker_symbol: str, template: Path, range_name: str) -> dict:
    """Fill a temporary spreadsheet from the CSV template and return the values in range_name."""
    spreadsheetId = None
    try:
        spreadsheetId = api_functionality.create_spreadsheet(creds, ticker_symbol)
        logging.info("The generated spreadsheetId is: %s", spreadsheetId)

        api_functionality.update_from_csv(creds, spreadsheetId, ticker_symbol, template)

        return api_functionality.get_values(creds, spreadsheetId, range_name)

    except HttpError as error:
        logging.error("Google API request failed for %s", ticker_symbol, exc_info=True)
        raise HTTPException(status_code=502,
                            detail=f"Google API request failed: {error.reason}") from error

    finally:
        if spreadsheetId:
            try:
                api_functionality.delete_spreadsheet(creds, spreadsheetId)
                logging.info("Deleted %s successfully", spreadsheetId)
            except Exception:
                # Don't let a failed cleanup replace the response or the original error.
                logging.error("Could not delete spreadsheet %s", spreadsheetId, exc_info=True)


@app.get("/")
async def docs_redirect():
    return RedirectResponse(url='/docs')

@app.get("/stocks/realtime/{ticker_symbol}")
def get_ticker_symbol_realtime_info(ticker_symbol: str = TickerSymbol):
    sheet_data = fetch_sheet_values(ticker_symbol, REALTIME_TEMPLATE, "A4:B22")

    # Google Sheets leaves empty cells out of a row, so an attribute without
    # a value comes back as a one-element row.
    return {row[0]: row[1] if len(row) > 1 else None
            for row in sheet_data.get('values', []) if row}

@app.get("/stocks/historical/{ticker_symbol}")
def get_ticker_symbol_historical_info(ticker_symbol: str = TickerSymbol):
    sheet_data = fetch_sheet_values(ticker_symbol, HISTORICAL_TEMPLATE, "Sheet1")

    # Cleanup some unused keys
    for key in ['range', 'majorDimension']:
        sheet_data.pop(key, None)

    return sheet_data
