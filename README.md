# Forex Signal Tracker

A Python Flask API for forex market data and technical signal analysis.

## Features
- EURUSD market analysis
- EMA, RSI, and ATR indicators
- MetaApi market-data integration
- Flask API with a health endpoint
- Risk calculations and signal tracking

## Trading Safety
- Automatic trading is disabled by default.
- Order submission is disabled by default.
- Demo-account verification is required.
- Manual confirmation is required.

## Installation

Activate your virtual environment:

    source .venv/bin/activate

Install dependencies:

    pip install -r requirements.txt

## Environment Variables

Configure these variables locally in your .env file:

    METAAPI_TOKEN=your_metaapi_token
    METAAPI_ACCOUNT_ID=your_metaapi_account_id

Never commit your actual credentials.

## Run Locally

    python -m backend.api

The local API normally listens on http://127.0.0.1:8080.

## API Endpoints

- GET / — Service information
- GET /health — Health check
- GET/POST /login — Password-based dashboard sign-in
- GET /dashboard — Protected read-only dashboard
- POST /dashboard/paper-trade/start — Start a virtual paper trade
- POST /dashboard/monitor-control — Pause or resume monitoring
- POST /logout — Sign out of the dashboard
- GET /api/signal — Generate a market signal
- POST /api/demo/execute — Safety-gated demo execution

Market-data errors or stale candles may result in HTTP 503.

## Tests

Run:

    python -m unittest discover -s tests -v

## Render Deployment

The render.yaml file configures Gunicorn.

Set METAAPI_TOKEN and METAAPI_ACCOUNT_ID in Render's environment settings.
Do not put real credentials in render.yaml.

After deployment, test /health and /api/signal separately.
A healthy API does not guarantee that market data is fresh.

## Frontend Integration

Configure the frontend's API base URL to point to the deployed backend.
For Vite projects, VITE_API_BASE_URL is a common convention.

## Limitations

Passing tests does not guarantee current market data or profitable trades.
Keep automatic trading and order submission disabled during deployment and testing.

## REA Static MQL5 Analyzer

REA performs heuristic, read-only analysis of MQL5 `.mq5` source files. It identifies potential indicator calls, event handlers, trade calls, risk-related terms, simple conditions, and selected indicator-buffer flows.

Run an analysis:

    .venv/bin/python -m backend.rea.cli rea_demo/sample.mq5

Save a JSON report:

    .venv/bin/python -m backend.rea.cli rea_demo/sample.mq5 --output /tmp/rea-sample-report.json

REA does not execute or compile EA source, connect to MetaTrader, or submit orders. Findings are heuristic and may be incomplete or inaccurate; they do not prove runtime behavior, profitability, or execution safety. Review important findings independently. REA does not change the project's trading-safety settings.
