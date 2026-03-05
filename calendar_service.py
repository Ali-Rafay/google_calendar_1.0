"""
calendar_service.py — Google Calendar integration for NYC Real Estate Finder
Handles OAuth2 / Service Account authentication, slot availability checks,
event booking and cancellation.
Does NOT touch any existing chatbot or query logic.
"""

import os
import datetime
import pickle
import re
from typing import Optional, Tuple, List

from google.oauth2 import service_account
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# ------------------------------------------------------------------ #
#  Configuration  (all values can be overridden via .env)             #
# ------------------------------------------------------------------ #

SCOPES = ["https://www.googleapis.com/auth/calendar"]

USE_SERVICE_ACCOUNT      = os.getenv("USE_SERVICE_ACCOUNT", "false").lower() == "true"
SERVICE_ACCOUNT_FILE     = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")
OAUTH_CLIENT_SECRET_FILE = os.getenv("GOOGLE_CLIENT_SECRET_FILE", "client_secret.json")
OAUTH_TOKEN_PICKLE       = os.getenv("GOOGLE_TOKEN_PICKLE", "token.pickle")
CALENDAR_ID              = os.getenv("GOOGLE_CALENDAR_ID", "primary")

# Fixed viewing time slots  (start_hour, end_hour) in 24-h format
TIME_SLOTS: List[Tuple[int, int]] = [
    (9,  11),   # 9 AM – 11 AM
    (11, 13),   # 11 AM – 1 PM
    (13, 15),   # 1 PM – 3 PM
    (15, 17),   # 3 PM – 5 PM
]

SLOT_LABELS = {
    (9,  11): "9:00 AM – 11:00 AM",
    (11, 13): "11:00 AM – 1:00 PM",
    (13, 15): "1:00 PM – 3:00 PM",
    (15, 17): "3:00 PM – 5:00 PM",
}

# NYC UTC offset (standard time). Switch to -04:00 during daylight saving if needed.
NYC_UTC_OFFSET = "+04:00"


# ------------------------------------------------------------------ #
#  Auth                                                                #
# ------------------------------------------------------------------ #

def _get_service():
    """Build and return an authenticated Google Calendar service object."""
    if USE_SERVICE_ACCOUNT:
        creds = service_account.Credentials.from_service_account_file(
            SERVICE_ACCOUNT_FILE, scopes=SCOPES
        )
        return build("calendar", "v3", credentials=creds)

    # OAuth2 flow
    creds = None
    if os.path.exists(OAUTH_TOKEN_PICKLE):
        with open(OAUTH_TOKEN_PICKLE, "rb") as f:
            creds = pickle.load(f)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                OAUTH_CLIENT_SECRET_FILE, SCOPES
            )
            creds = flow.run_local_server(port=0)
        with open(OAUTH_TOKEN_PICKLE, "wb") as f:
            pickle.dump(creds, f)

    return build("calendar", "v3", credentials=creds)


# ------------------------------------------------------------------ #
#  Internal helpers                                                    #
# ------------------------------------------------------------------ #

def _slot_to_iso(date: datetime.date, start_hour: int, end_hour: int) -> Tuple[str, str]:
    """
    Convert date + slot hours to plain ISO-8601 local datetime strings.
    The Google Calendar API uses the 'timeZone' field in the event body
    to interpret these as America/New_York times, so no UTC offset is added here.
    """
    start_dt = datetime.datetime(date.year, date.month, date.day, start_hour)
    end_dt   = datetime.datetime(date.year, date.month, date.day, end_hour)
    return start_dt.isoformat(), end_dt.isoformat()


def _is_slot_available(service, date: datetime.date,
                        start_hour: int, end_hour: int) -> bool:
    """Return True if no events overlap this slot."""
    start_iso, end_iso = _slot_to_iso(date, start_hour, end_hour)
    # freebusy requires RFC3339 with timezone — append offset here only for this query
    body = {
        "timeMin": start_iso + NYC_UTC_OFFSET,
        "timeMax": end_iso   + NYC_UTC_OFFSET,
        "timeZone": "America/New_York",
        "items": [{"id": CALENDAR_ID}],
    }
    try:
        result = service.freebusy().query(body=body).execute()
        busy = result.get("calendars", {}).get(CALENDAR_ID, {}).get("busy", [])
        return len(busy) == 0
    except HttpError:
        return False   # treat as unavailable on API error


def _parse_slot_label(slot_text: str) -> Optional[Tuple[int, int]]:
    """
    Map user text to a (start_hour, end_hour) tuple.
    Accepts: '9am', '11am', '1pm', '3pm', '9-11', '1', '3', etc.
    """
    slot_text = slot_text.lower().strip()
    direct = {
        "9": (9, 11), "9am": (9, 11), "9:00": (9, 11),
        "11": (11, 13), "11am": (11, 13), "11:00": (11, 13),
        "1": (13, 15), "1pm": (13, 15), "13": (13, 15), "13:00": (13, 15),
        "3": (15, 17), "3pm": (15, 17), "15": (15, 17), "15:00": (15, 17),
    }
    for key, slot in direct.items():
        if key in slot_text:
            return slot
    m = re.search(r'(\d{1,2})\s*(?:-|to)\s*(\d{1,2})', slot_text)
    if m:
        sh = int(m.group(1))
        if sh <= 8:
            sh += 12
        candidate = (sh, sh + 2)
        if candidate in TIME_SLOTS:
            return candidate
    return None


def _parse_date(date_text: str) -> Optional[datetime.date]:
    """
    Parse a date from free-text.
    Handles 'today', 'tomorrow', weekday names, common date formats.
    """
    date_text = date_text.lower().strip()
    today = datetime.date.today()

    if "today" in date_text:
        return today
    if "tomorrow" in date_text:
        return today + datetime.timedelta(days=1)

    weekdays = ["monday", "tuesday", "wednesday", "thursday",
                "friday", "saturday", "sunday"]
    for i, day in enumerate(weekdays):
        if day in date_text:
            days_ahead = (i - today.weekday()) % 7 or 7
            return today + datetime.timedelta(days=days_ahead)

    for fmt in ["%B %d", "%b %d", "%m/%d", "%m/%d/%Y", "%Y-%m-%d", "%d %B", "%d %b"]:
        try:
            parsed = datetime.datetime.strptime(date_text, fmt)
            if parsed.year == 1900:
                parsed = parsed.replace(year=today.year)
                if parsed.date() < today:
                    parsed = parsed.replace(year=today.year + 1)
            return parsed.date()
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------ #
#  Public API                                                          #
# ------------------------------------------------------------------ #

def check_slot_availability(date: datetime.date,
                             start_hour: int, end_hour: int) -> bool:
    """Return True if the given slot is free on the given date."""
    try:
        return _is_slot_available(_get_service(), date, start_hour, end_hour)
    except Exception:
        return False


def find_next_available_slot(start_date: Optional[datetime.date] = None,
                              max_days_ahead: int = 14
                              ) -> Optional[Tuple[datetime.date, int, int]]:
    """
    Scan forward from start_date (default: today) for the first free slot.
    Skips weekends. Skips slots whose end time has already passed today.
    Returns (date, start_hour, end_hour) or None.
    """
    try:
        service = _get_service()
        today = datetime.date.today()
        now_hour = datetime.datetime.now().hour
        if start_date is None:
            start_date = today
        for offset in range(max_days_ahead):
            candidate = start_date + datetime.timedelta(days=offset)
            if candidate.weekday() >= 5:   # skip Sat/Sun
                continue
            for sh, eh in TIME_SLOTS:
                # Skip slots that have already ended today
                if candidate == today and eh <= now_hour:
                    continue
                if _is_slot_available(service, candidate, sh, eh):
                    return candidate, sh, eh
    except Exception:
        pass
    return None


def book_appointment(property_id: int, address: str,
                     date: datetime.date, start_hour: int, end_hour: int,
                     note: str = "") -> Optional[str]:
    """
    Create a Google Calendar event for a property viewing.
    Returns google_event_id on success, None on failure.
    """
    try:
        service = _get_service()
        start_iso, end_iso = _slot_to_iso(date, start_hour, end_hour)
        slot_label = SLOT_LABELS.get((start_hour, end_hour),
                                     f"{start_hour}:00 – {end_hour}:00")
        event_body = {
            "summary": f"Property Viewing — {address}",
            "description": (
                f"NYC Real Estate Finder — Property Viewing\n"
                f"Property ID: {property_id}\n"
                f"Address: {address}\n"
                f"Slot: {slot_label}\n"
                + (f"Note: {note}" if note else "")
            ),
            "start": {"dateTime": start_iso, "timeZone": "America/New_York"},
            "end":   {"dateTime": end_iso,   "timeZone": "America/New_York"},
        }
        created = service.events().insert(
            calendarId=CALENDAR_ID, body=event_body
        ).execute()
        return created.get("id")
    except Exception as e:
        print(f"[calendar_service] book_appointment error: {e}")
        return None


def cancel_appointment(event_id: str) -> bool:
    """Delete a Google Calendar event by its ID. Returns True on success."""
    try:
        _get_service().events().delete(
            calendarId=CALENDAR_ID, eventId=event_id
        ).execute()
        return True
    except Exception as e:
        print(f"[calendar_service] cancel_appointment error: {e}")
        return False


def format_slot_menu(date: datetime.date) -> str:
    """Return a human-readable availability menu for a given date."""
    try:
        service = _get_service()
        day_str = date.strftime("%A, %B %d %Y")
        lines = [f"📅 **Available slots for {day_str}:**\n"]
        any_free = False
        for i, (sh, eh) in enumerate(TIME_SLOTS, 1):
            free   = _is_slot_available(service, date, sh, eh)
            status = "✅ Available" if free else "❌ Booked"
            lines.append(f"  {i}. {SLOT_LABELS[(sh, eh)]} — {status}")
            if free:
                any_free = True
        if not any_free:
            lines.append("\n⚠️ No slots available on this date. Try another day!")
        return "\n".join(lines)
    except Exception as e:
        return f"⚠️ Could not fetch calendar availability: {e}"