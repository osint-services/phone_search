import hmac
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Optional, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from twilio.base.exceptions import TwilioRestException
from twilio.rest import Client
from dotenv import load_dotenv

load_dotenv()  # Load environment variables from .env file

app = FastAPI(title="Phone Call Lookup API")

origins = ["http://localhost:3000"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN")

client = (
    Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
    if TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN
    else None
)


class CallerNameResult(BaseModel):
    phone_number: str
    valid: bool
    national_format: Optional[str] = None
    country_code: Optional[str] = None
    caller_name: Optional[str] = None
    caller_type: Optional[str] = None
    error: Optional[str] = None


def authorize_lookup(request: Request) -> None:
    token = os.getenv("PHONE_SEARCH_API_TOKEN", "")
    if not token or not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
        raise HTTPException(503, "Lookup authentication is not configured.")
    headers = request.headers.getlist("authorization")
    scheme, _, supplied = headers[0].partition(" ") if len(headers) == 1 else ("", "", "")
    if scheme.lower() != "bearer" or not hmac.compare_digest(supplied.encode(), token.encode()):
        raise HTTPException(401, "Invalid lookup credentials.", headers={"WWW-Authenticate": "Bearer"})


def positive_setting(name: str, default: str = "") -> int:
    value = int(os.getenv(name, default))
    if not 0 < value <= 2**63 - 1:
        raise ValueError(name)
    return value


def reserve_lookup() -> None:
    """Reserve one provider attempt before dispatch, including attempts with uncertain outcomes."""
    try:
        rate = positive_setting("PHONE_SEARCH_REQUESTS_PER_MINUTE", "10")
        price = positive_setting("PHONE_SEARCH_LOOKUP_COST_MICRO_USD")
        budget = positive_setting("PHONE_SEARCH_DAILY_BUDGET_MICRO_USD")
        path = Path(os.getenv("PHONE_SEARCH_QUOTA_DB", "phone-search-quota.sqlite3")).absolute()
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            midnight = now - now % 86400
            db.execute("CREATE TABLE IF NOT EXISTS reservations (created REAL NOT NULL, cost INTEGER NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS reservations_time ON reservations(created)")
            db.execute("DELETE FROM reservations WHERE created < ?", (min(midnight, now - 60),))
            recent = db.execute(
                "SELECT count(*) FROM reservations WHERE created > ?", (now - 60,)
            ).fetchone()[0]
            if recent >= rate:
                raise HTTPException(429, "Lookup rate limit reached.")
            spent = db.execute(
                "SELECT coalesce(sum(cost), 0) FROM reservations WHERE created >= ?", (midnight,)
            ).fetchone()[0]
            if spent + price > budget:
                raise HTTPException(429, "Daily lookup budget reached.")
            db.execute("INSERT INTO reservations VALUES (?, ?)", (now, price))
    except (ValueError, OSError, sqlite3.Error) as exc:
        raise HTTPException(503, "Lookup quota unavailable.") from exc


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Simple liveness endpoint for container health probes."""
    return {"status": "ok"}


@app.get("/lookup/caller-name", response_model=CallerNameResult, dependencies=[Depends(authorize_lookup)])
def lookup_caller_name(
    phone_number: str = Query(..., description="Phone number in E.164 format, e.g. +18135551212"),
) -> CallerNameResult:
    """
    Look up caller name for a phone number using Twilio Lookup v2.
    """
    if client is None:
        raise HTTPException(
            status_code=503, detail="Twilio Lookup is not configured."
        )

    reserve_lookup()
    try:
        result: Any = client.lookups.v2.phone_numbers(phone_number).fetch(
            fields="caller_name"
        )

        caller_name_data = getattr(result, "caller_name", None) or {}

        return CallerNameResult(
            phone_number=getattr(result, "phone_number", phone_number),
            valid=bool(getattr(result, "valid", False)),
            national_format=getattr(result, "national_format", None),
            country_code=getattr(result, "country_code", None),
            caller_name=caller_name_data.get("caller_name"),
            caller_type=caller_name_data.get("caller_type"),
        )

    except TwilioRestException as exc:
        raise HTTPException(
            status_code=exc.status if exc.status else 400,
            detail={
                "message": "Twilio lookup failed",
                "twilio_code": getattr(exc, "code", None),
                "twilio_message": str(exc),
            },
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail={"message": "Unexpected server error", "error": str(exc)},
        )
