# phone_search

A small FastAPI microservice that resolves caller name information for a phone number using Twilio Lookup v2.

## Overview
This service exposes a single endpoint to look up caller name metadata for a phone number in E.164 format.

## Requirements
- Python 3.11 or newer
- Twilio account with Lookup API access for live caller-name requests

## Environment Variables
- `TWILIO_ACCOUNT_SID`
- `TWILIO_AUTH_TOKEN`

- `PHONE_SEARCH_API_TOKEN` — a high-entropy service secret shared with the trusted platform caller. Use printable ASCII without spaces. Send it in the HTTP header `Authorization: Bearer <token>`. Keep it out of URLs and browser bundles.
- `PHONE_SEARCH_LOOKUP_COST_MICRO_USD` — required upper bound for the USD cost of one Twilio caller-name attempt, in millionths of a dollar. Set this from the applicable account pricing and update it before a price increase.
- `PHONE_SEARCH_DAILY_BUDGET_MICRO_USD` — required daily spending cap in the same units. For example, 1000000 means $1. The budget resets at midnight UTC.
- `PHONE_SEARCH_REQUESTS_PER_MINUTE` — maximum attempts in a rolling 60-second window across all callers (default 10). All three numeric settings take positive integers.
- `PHONE_SEARCH_QUOTA_DB` — filesystem path for the SQLite quota ledger (default `phone-search-quota.sqlite3` in the working directory).

For platform integration, configure the same service token on both sides and attach the header on trusted service requests. Mount a persistent writable directory for the ledger and point all workers on the host to the same file. Separate databases enforce separate limits. Deleting the ledger clears usage. The cap covers attempts through this service at the configured unit cost.

`GET /healthz` stays public. Lookups return 401 for invalid credentials, 429 when either limit is reached, or 503 when required service configuration or quota storage is unavailable. A provider attempt consumes its reservation even if the response fails.

## Tech Stack
- FastAPI
- Uvicorn
- Twilio Python SDK
- Pydantic

## Setup
1. Create a Python virtual environment:
   `python -m venv venv`
2. Activate it:
   `source venv/bin/activate`
3. Install dependencies:
   `pip install -r requirements.txt`
4. Configure the service token, lookup cost, daily budget, and your Twilio credentials as described above:
   `export TWILIO_ACCOUNT_SID=your_sid`
   `export TWILIO_AUTH_TOKEN=your_token`
5. Start the server:
   `uvicorn server:app --reload`

## Endpoint
- GET `/lookup/caller-name?phone_number={phone_number}`
  - Required header: `Authorization: Bearer <PHONE_SEARCH_API_TOKEN>`
  - Query parameter: `phone_number` in E.164 format. Encode the leading `+` as `%2B` when writing a URL by hand.
  - Returns caller name metadata for the requested phone number.

## Example Response
```json
{
  "phone_number": "+18135551212",
  "valid": true,
  "national_format": "+1 813-555-1212",
  "country_code": "US",
  "caller_name": "SCAM ALERT",
  "caller_type": "business",
  "error": null
}
```

## Notes
- The current implementation uses `twilio.rest.Client` and Twilio Lookup v2.
- Errors from Twilio are returned as HTTP errors with a JSON detail payload.

Run the HTTP regression suite with `python -m unittest -v` after installing the requirements. Tests use a mocked Twilio client and temporary quota storage.
