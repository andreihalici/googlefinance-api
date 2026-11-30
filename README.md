<div align="center">

  <img src="artifacts/stocks.jpeg" alt="logo" width="300" height="auto" />
  <h1>googlefinance-api</h1>
  
  <p>
    Get realtime and historical securities information in JSON format from Google Finance using Python and the Google Sheets and Drive APIs. 
  </p>
</div>

<!-- Table of Contents -->
# Table of Contents
- [About the Project](#about-the-project)
  * [Screenshots](#screenshots)
  * [Tech Stack](#tech-stack)
  * [Features](#features)
- [Usage](#usage)
- [Out of Scope](#OutofScope)
- [Acknowledgements](#acknowledgements)

<!-- About the Project -->
## About the Project
Unfortunately the "Google Finance API (both the Portfolio API and the Finance Gadgets and Tools API)" were "<a href="https://groups.google.com/g/google-finance-apis">shut down</a> on October 20, 2012". Realtime and historical data can be retrieved though using the <a href="https://support.google.com/docs/answer/3093281?hl=en">=GOOGLEFINANCE()</a> function directly in Google Sheets.

<!-- Screenshots -->
### Screenshots

<div align="center"> 
  <img src="artifacts/googlefinance-api-screenshot.png" alt="logo" width="auto" height="auto" />
</div>

<!-- TechStack -->
### Tech Stack

<details>
  <ul>
    <li><a href="https://www.python.org/">Python 3.15</a></li>
    <li><a href="https://fastapi.tiangolo.com/">FastAPI</a></li>
    <li><a href="https://developers.google.com/sheets/api/quickstart/python">Sheets API</a></li>
    <li><a href="https://www.docker.com/">Docker</a></li>
  </ul>
</details>

<!-- Features -->
### Features

- Given a stock symbol for realtime data it retrieves: price, priceopen, high, low, volume, marketcap, tradetime, datadelay, volumeavg, pe, eps, high52, low52, change, beta, changepct, closeyest, shares, and currency information.
- Given a stock symbol for historical data it retrieves: open, close, high, low, and volume information.

<!-- Usage -->
## Usage
Requires Python 3.15 and <a href="https://docs.astral.sh/uv/">uv</a>.

1. Clone the <a href="https://github.com/andreihalici/googlefinance-api">googlefinance-api</a> repository, then create a virtual environment and install the dependencies:
   ```bash
   git clone https://github.com/andreihalici/googlefinance-api.git
   cd googlefinance-api
   uv venv --python 3.15 .venv
   source .venv/bin/activate
   uv pip install -r requirements.txt
   ```
2. Follow the <a href="https://developers.google.com/sheets/api/quickstart/python">Python quickstart</a> to enable the Google Sheets and Google Drive APIs and create OAuth credentials for a desktop app. Save the downloaded file as ```credentials.json``` in the project root.
3. Start the API locally:
   ```bash
   hypercorn app.main:app --reload
   ```
   On first start a browser window opens to sign in to Google. The resulting token is saved to ```token.json``` and reused on later starts.
4. Open ```http://127.0.0.1:8000``` to try the API from its interactive docs.
  <img src="artifacts/localhost=realtime.png" alt="logo" width="auto" height="auto" />

### Docker
Run the API locally once first so ```token.json``` exists: the container can't open a browser to sign in. Then build and run the image, which serves the API on port 80:
```bash
docker build -t googlefinance-api .
docker run -p 8080:80 googlefinance-api
```
The API is then available at ```http://localhost:8080```.

<!-- OutofScope -->
## Out of Scope
While the API works as intended, for a production ready API please consider adding:

- <a href="https://fastapi.tiangolo.com/deployment/https/">HTTPS</a> support.
- <a href="https://fastapi.tiangolo.com/tutorial/testing/">Testing</a> for existing endpoints.
- Setting up rate limiting and <a href="https://fastapi.tiangolo.com/tutorial/security"> security</a>.
- Setting up logging, monitoring or tracing (using your favorite platform/tools).

<!-- Acknowledgements -->
## Acknowledgements
https://www.youtube.com/shorts/BQU_QcxFvzA
