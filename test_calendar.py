import sys
print("Python:", sys.version)
print("Step 1: basic imports OK")

import os, datetime, pickle, traceback

print("Step 2: stdlib imports OK")

# dotenv
try:
    from dotenv import load_dotenv
    load_dotenv()
    print("Step 3: dotenv loaded OK")
except Exception:
    print("Step 3: dotenv not installed - reading .env manually")
    if os.path.exists(".env"):
        for line in open(".env"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

# google imports
try:
    from google.auth.transport.requests import Request
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    print("Step 4: google imports OK")
except Exception as e:
    print(f"Step 4 FAILED - google libraries missing: {e}")
    print("Run: pip install google-api-python-client google-auth google-auth-oauthlib")
    sys.exit(1)

# config
TOKEN_FILE  = os.getenv("GOOGLE_TOKEN_PICKLE", "token.pickle")
SECRET_FILE = os.getenv("GOOGLE_CLIENT_SECRET_FILE", "client_secret.json")
CALENDAR_ID = os.getenv("GOOGLE_CALENDAR_ID", "primary")
SCOPES      = ["https://www.googleapis.com/auth/calendar"]

print(f"\n--- Config ---")
print(f"TOKEN_FILE   = {TOKEN_FILE}  exists={os.path.exists(TOKEN_FILE)}")
print(f"SECRET_FILE  = {SECRET_FILE}  exists={os.path.exists(SECRET_FILE)}")
print(f"CALENDAR_ID  = {CALENDAR_ID}")

# load credentials
print("\n--- Credentials ---")
creds = None

if os.path.exists(TOKEN_FILE):
    try:
        with open(TOKEN_FILE, "rb") as f:
            creds = pickle.load(f)
        print(f"token.pickle loaded")
        print(f"  valid        = {creds.valid}")
        print(f"  expired      = {creds.expired}")
        print(f"  has_refresh  = {bool(creds.refresh_token)}")
        print(f"  scopes       = {list(creds.scopes) if creds.scopes else 'NONE'}")
    except Exception as e:
        print(f"  ERROR loading token.pickle: {e}")
        creds = None
else:
    print("token.pickle NOT FOUND")

if creds and creds.expired and creds.refresh_token:
    try:
        print("  Refreshing expired token...")
        creds.refresh(Request())
        with open(TOKEN_FILE, "wb") as f:
            pickle.dump(creds, f)
        print(f"  Token refreshed. valid={creds.valid}")
    except Exception as e:
        print(f"  ERROR refreshing token: {e}")
        creds = None

if not creds or not creds.valid:
    print("\nNo valid credentials - need to re-authenticate.")
    if not os.path.exists(SECRET_FILE):
        print(f"ERROR: {SECRET_FILE} not found.")
        sys.exit(1)
    try:
        flow = InstalledAppFlow.from_client_secrets_file(SECRET_FILE, SCOPES)
        creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "wb") as f:
            pickle.dump(creds, f)
        print("Authentication complete. token.pickle saved.")
    except Exception as e:
        print(f"ERROR during OAuth: {e}")
        traceback.print_exc()
        sys.exit(1)

# build service
print("\n--- Building Calendar Service ---")
try:
    service = build("calendar", "v3", credentials=creds)
    print("Service built OK")
except Exception as e:
    print(f"ERROR building service: {e}")
    traceback.print_exc()
    sys.exit(1)

# list calendars
print("\n--- Your Calendars ---")
try:
    items = service.calendarList().list().execute().get("items", [])
    for c in items:
        print(f"  [{c.get('accessRole','?')}]  {c.get('summary','?')}")
        print(f"           id = {c.get('id','?')}")
except Exception as e:
    print(f"ERROR listing calendars: {e}")
    traceback.print_exc()

# insert test event
print(f"\n--- Inserting Test Event into '{CALENDAR_ID}' ---")

event_body = {
    "summary": "TEST - 63 Cassidy Pl Viewing (delete me)",
    "description": "Diagnostic test. Safe to delete.",
    "start": {"dateTime": "2026-03-09T09:00:00", "timeZone": "America/New_York"},
    "end":   {"dateTime": "2026-03-09T11:00:00", "timeZone": "America/New_York"},
}

try:
    created = service.events().insert(
        calendarId=CALENDAR_ID,
        body=event_body
    ).execute()
    print(f"SUCCESS!")
    print(f"  Event ID  : {created.get('id')}")
    print(f"  HTML Link : {created.get('htmlLink')}")
    print(f"\nCheck Google Calendar - event on Monday March 9, 9-11 AM.")
except HttpError as e:
    print(f"HttpError {e.resp.status}: {e.content.decode()}")
    traceback.print_exc()
except Exception as e:
    print(f"ERROR: {e}")
    traceback.print_exc()