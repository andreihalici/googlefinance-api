import logging

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError


def create_spreadsheet(creds, title):
    """Create a new spreadsheet and return its ID (or the HttpError on failure)."""
    # pylint: disable=maybe-no-member
    try:
        service = build('sheets', 'v4', credentials=creds)
        spreadsheet = {
            'properties': {
                'title': title
            }
        }

        spreadsheet = service.spreadsheets().create(body=spreadsheet,
                                                                fields='spreadsheetId') \
            .execute()

        return spreadsheet.get('spreadsheetId')

    except HttpError as error:
        logging.info("An error occured: %s", error)
        return error

def delete_spreadsheet(creds, spreadsheetId):
    """Delete the spreadsheet with the given ID from Google Drive."""
    # pylint: disable=maybe-no-member
    try:
        service = build('drive', 'v3', credentials=creds)

        service.files().delete(fileId=spreadsheetId).execute()

    except HttpError as error:
        logging.info("An error occured: %s", error)
        return error

def update_from_csv(creds, spreadsheet_id, stock_symbol: str, CSV_TEMPLATE_FILE):
    """Paste the CSV template into the first sheet, filled in with the stock symbol."""
    try:
        service = build('sheets', 'v4', credentials=creds)

        with open(CSV_TEMPLATE_FILE) as f:
            csvContents = f.read().replace("STOCK_SYMBOL_REPLACE_ME", stock_symbol)

        batch_update_spreadsheet_request_body = {
            # A list of updates to apply to the spreadsheet.
            # Requests will be applied in the order they are specified.
            # If any request is not valid, no requests will be applied.
            'requests': [{
                'pasteData': {
                    "coordinate": {
                        "sheetId": "0",
                        "rowIndex": "0",  # adapt this if you need different positioning
                        "columnIndex": "0",  # adapt this if you need different positioning
                    },
                    "data": csvContents,
                    "type": 'PASTE_NORMAL',
                    "delimiter": ',',
                }
            }],
        }

        request = service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id,
                                                     body=batch_update_spreadsheet_request_body).execute()
        return request

    except HttpError as error:
        logging.info("An error occured: %s", error)
        return error

def get_values(creds, spreadsheet_id, range_name):
    """Return the cell values in range_name from the spreadsheet."""

    # pylint: disable=maybe-no-member
    try:
        service = build('sheets', 'v4', credentials=creds)

        result = service.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range=range_name).execute()

        return result

    except HttpError as error:
        logging.info("An error occured: %s", error)
        return error
