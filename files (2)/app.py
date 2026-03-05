"""
Flask Web Application - NYC Real Estate Finder
"""

import os
import uuid
from flask import Flask, render_template, request, jsonify
from query_helper import RealEstateQueryHelper
from chatbot_handler import RealEstateChatbot
from dotenv import load_dotenv
import logger  # chat log persistence

load_dotenv()

app = Flask(__name__)
app.config["DATABASE"] = os.getenv("DB_PATH", "database/real_estate.db")
app.config["COMPANY_POLICY"] = "company_policy.json"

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
#  Routes                                                             #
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
        response = chatbot.chat(user_message)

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
            # Remove session so re-opening the widget starts a clean conversation
            del chatbot_sessions[session_id]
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


if __name__ == "__main__":
    print("=" * 60)
    print("NYC Real Estate Finder — Starting")
    print("Open: http://localhost:5000")
    print("=" * 60)
    app.run(debug=True, host="0.0.0.0", port=5000)