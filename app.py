"""
Flask Web Application - NYC Real Estate Finder
"""

import os
import uuid
from flask import Flask, render_template, request, jsonify, session
from query_helper import RealEstateQueryHelper
from chatbot_handler import RealEstateChatbot
from dotenv import load_dotenv
import logger
import calendar_service

load_dotenv()

app = Flask(__name__)
app.config["DATABASE"] = os.getenv("DB_PATH", "database/real_estate.db")
app.config["COMPANY_POLICY"] = "company_policy.json"
app.secret_key = os.getenv("FLASK_SECRET_KEY", "nyc-real-estate-secret-2026")

# In-memory session store  {session_id: RealEstateChatbot}
chatbot_sessions: dict[str, RealEstateChatbot] = {}


def get_or_create_chatbot(session_id: str) -> RealEstateChatbot:
    if session_id not in chatbot_sessions:
        chatbot_sessions[session_id] = RealEstateChatbot(
            db_path=app.config["DATABASE"],
            company_policy_path=app.config["COMPANY_POLICY"]
        )
    return chatbot_sessions[session_id]


# ------------------------------------------------------------------ #
#  Routes — all original routes completely unchanged                   #
# ------------------------------------------------------------------ #

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/chat", methods=["POST"])
def chat():
    try:
        data = request.json or {}
        user_message = data.get("message", "").strip()
        session_id = data.get("session_id") or str(uuid.uuid4())

        if not user_message:
            return jsonify({"error": "Message is required"}), 400

        chatbot = get_or_create_chatbot(session_id)
        # Pass Flask session so chatbot can read/write google_event_id
        response = chatbot.chat(user_message, flask_session=session)

        return jsonify({"response": response, "session_id": session_id})

    except Exception as e:
        print(f"Chat error: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/chat/reset", methods=["POST"])
def reset_chat():
    try:
        data = request.json or {}
        session_id = data.get("session_id", "default")
        if session_id in chatbot_sessions:
            history = chatbot_sessions[session_id].conversation_history
            logger.save_conversation(session_id, history)
            chatbot_sessions[session_id].reset_conversation()
        return jsonify({"message": "Conversation reset"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/chat/close", methods=["POST"])
def close_chat():
    """Called when the user closes the chat widget — saves the conversation log."""
    try:
        data = request.json or {}
        session_id = data.get("session_id", "default")
        if session_id in chatbot_sessions:
            history = chatbot_sessions[session_id].conversation_history
            logger.save_conversation(session_id, history)
        return jsonify({"message": "Conversation saved"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/search")
def search():
    helper = RealEstateQueryHelper(app.config["DATABASE"])
    criteria: dict = {}

    for key in ("min_price", "max_price", "beds"):
        val = request.args.get(key)
        if val:
            criteria[key] = int(val)
    if request.args.get("borough"):
        criteria["borough"] = request.args.get("borough")
    criteria["limit"] = int(request.args.get("limit", 50))

    properties = helper.search_properties(**criteria)
    helper.close()

    rows = ""
    for prop in properties:
        sqft = prop.get("sqft") or 0
        rows += f"""
        <div class="property-card">
            <div class="price">${prop['price']:,}</div>
            <div class="address">{prop.get('address','N/A')}</div>
            <div class="specs">
                {prop.get('beds','?')} beds &bull;
                {prop.get('baths','?')} baths &bull;
                {sqft:,} sqft
            </div>
            <a href="/property/{prop['property_id']}" class="btn-detail">View Details</a>
        </div>"""

    if not rows:
        rows = '<div class="property-card"><p>No properties found. Try adjusting your filters.</p></div>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Search Results</title>
  <link rel="stylesheet" href="/static/css/style.css">
</head>
<body>
  <div class="container">
    <a href="/" class="back-link">← Back to Home</a>
    <h1>Found {len(properties)} Properties</h1>
    {rows}
  </div>
</body>
</html>"""


@app.route("/property/<int:property_id>")
def property_detail(property_id):
    helper = RealEstateQueryHelper(app.config["DATABASE"])
    analysis = helper.get_property_price_analysis(property_id)
    helper.close()

    if "error" in analysis:
        return "<h1>Property not found</h1><a href='/'>← Back</a>"

    prop = analysis["property"]
    amenities = analysis.get("nearby_amenities", {})
    sqft = prop.get("sqft") or 0

    schools_html = ""
    if amenities.get("schools"):
        items = "".join(
            f"<li>{s.get('name','N/A')} — {s.get('distance_km','?')} km</li>"
            for s in amenities["schools"][:10]
        )
        schools_html = f"<div class='section'><h2>🏫 Nearby Schools</h2><ul>{items}</ul></div>"

    hospitals_html = ""
    if amenities.get("hospitals"):
        items = "".join(
            f"<li>{h.get('name','N/A')} — {h.get('distance_km','?')} km</li>"
            for h in amenities["hospitals"][:10]
        )
        hospitals_html = f"<div class='section'><h2>🏥 Nearby Hospitals</h2><ul>{items}</ul></div>"

    transit_html = ""
    if amenities.get("transit_stations"):
        items = "".join(
            f"<li>{t.get('name','N/A')} — {t.get('distance_km','?')} km</li>"
            for t in amenities["transit_stations"][:10]
        )
        transit_html = f"<div class='section'><h2>🚇 Nearby Transit</h2><ul>{items}</ul></div>"

    crime_html = ""
    if amenities.get("crime_stats"):
        ct = amenities["crime_stats"].get("total_crimes", 0)
        level = "🟢 Low" if ct < 10 else "🟡 Moderate" if ct < 30 else "🔴 High"
        crime_html = f"<div class='section'><h2>🛡️ Safety</h2><p>{level} crime area ({ct} incidents within 1 km)</p></div>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Property {property_id}</title>
  <link rel="stylesheet" href="/static/css/style.css">
</head>
<body>
  <div class="container">
    <a href="javascript:history.back()" class="back-link">← Back</a>
    <div class="main-card">
      <div class="price">${prop['price']:,}</div>
      <div class="address">{prop.get('address','N/A')}</div>
      <p>{prop.get('beds','?')} beds &bull; {prop.get('baths','?')} baths &bull; {sqft:,} sqft</p>
      <p>Price/sqft: ${prop['price']/sqft:.0f}</p>
    </div>
    {schools_html}
    {hospitals_html}
    {transit_html}
    {crime_html}
  </div>
</body>
</html>"""


# ------------------------------------------------------------------ #
#  Calendar routes — new additions only                                #
# ------------------------------------------------------------------ #

@app.route("/api/calendar/book", methods=["POST"])
def calendar_book():
    """
    Book a Google Calendar appointment for a property viewing.
    Body JSON: { property_id, address, date, start_hour, end_hour, note? }
    Stores google_event_id in Flask session after successful booking.
    """
    try:
        data = request.json or {}
        property_id = data.get("property_id")
        address     = data.get("address", "Unknown property")
        date_str    = data.get("date", "today")
        start_hour  = int(data.get("start_hour", 9))
        end_hour    = int(data.get("end_hour", 11))
        note        = data.get("note", "")

        date_obj = calendar_service._parse_date(date_str) or \
                   __import__("datetime").date.today()

        # Check availability first
        if not calendar_service.check_slot_availability(date_obj, start_hour, end_hour):
            next_slot = calendar_service.find_next_available_slot(date_obj)
            if next_slot:
                nd, ns, ne = next_slot
                label = calendar_service.SLOT_LABELS.get((ns, ne),
                                                          f"{ns}:00–{ne}:00")
                return jsonify({
                    "success": False,
                    "message": (
                        f"That slot is already booked. "
                        f"Next available: **{nd.strftime('%A, %B %d')}** — {label}"
                    ),
                    "next_available": {
                        "date": nd.isoformat(),
                        "start_hour": ns,
                        "end_hour": ne,
                        "label": label,
                    }
                })
            return jsonify({
                "success": False,
                "message": "No slots available in the next 14 days. Please call (212) 555-0123."
            })

        event_id = calendar_service.book_appointment(
            property_id=property_id,
            address=address,
            date=date_obj,
            start_hour=start_hour,
            end_hour=end_hour,
            note=note,
        )

        if event_id:
            session["google_event_id"]    = event_id
            session["booked_property_id"] = property_id
            session["booked_address"]     = address
            slot_label = calendar_service.SLOT_LABELS.get(
                (start_hour, end_hour), f"{start_hour}:00–{end_hour}:00"
            )
            return jsonify({
                "success": True,
                "message": (
                    f"✅ **Appointment Confirmed!**\n\n"
                    f"📍 {address}\n"
                    f"📅 {date_obj.strftime('%A, %B %d %Y')} — {slot_label}\n\n"
                    f"To cancel, just say *'cancel my appointment'* in the chat."
                ),
                "event_id": event_id,
            })

        return jsonify({
            "success": False,
            "message": "Failed to create calendar event. Please try again."
        })

    except Exception as e:
        print(f"[/api/calendar/book] error: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/calendar/cancel", methods=["POST"])
def calendar_cancel():
    """
    Cancel the appointment stored in the current Flask session.
    Cancellation only works if google_event_id exists in session.
    """
    try:
        event_id = session.get("google_event_id")
        if not event_id:
            return jsonify({
                "success": False,
                "message": (
                    "No active booking found in this session. Nothing to cancel.\n\n"
                    "Appointments can only be cancelled in the same browser session "
                    "they were booked. For older bookings call **(212) 555-0123**."
                )
            })

        success = calendar_service.cancel_appointment(event_id)
        if success:
            address = session.pop("booked_address", "the property")
            session.pop("google_event_id", None)
            session.pop("booked_property_id", None)
            return jsonify({
                "success": True,
                "message": f"✅ Your appointment for **{address}** has been cancelled."
            })

        return jsonify({
            "success": False,
            "message": "Could not cancel the appointment. Please try again or call (212) 555-0123."
        })

    except Exception as e:
        print(f"[/api/calendar/cancel] error: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/calendar/slots", methods=["GET"])
def calendar_slots():
    """
    Return available slots for a given date.
    Query param: ?date=today | tomorrow | YYYY-MM-DD | Monday etc.
    """
    try:
        import datetime as dt
        date_str = request.args.get("date", "today")
        date_obj = calendar_service._parse_date(date_str) or dt.date.today()
        menu = calendar_service.format_slot_menu(date_obj)
        return jsonify({"date": date_obj.isoformat(), "slots_display": menu})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    print("=" * 60)
    print("NYC Real Estate Finder — Starting")
    print("Open: http://localhost:5000")
    print("=" * 60)
    app.run(debug=True, host="0.0.0.0", port=5000)