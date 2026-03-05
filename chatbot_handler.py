"""
Real Estate Chatbot Handler - Improved Version
- Full conversation context memory
- Robust intent + parameter extraction (no strict JSON required)
- Flexible DB queries that always find results
- Property context tracking (crime, schools, etc. from previous results)
"""

import os
import json
import re
import datetime
from typing import Dict, List, Any, Optional
from azure.ai.inference import ChatCompletionsClient
from azure.ai.inference.models import SystemMessage, UserMessage, AssistantMessage
from azure.core.credentials import AzureKeyCredential
from query_helper import RealEstateQueryHelper
import calendar_service as cal


class RealEstateChatbot:
    def __init__(self, db_path: str, company_policy_path: str = "company_policy.json"):
        self.db_helper = RealEstateQueryHelper(db_path)

        self.token = os.getenv("GITHUB_TOKEN", "")
        self.endpoint = "https://models.github.ai/inference"
        self.model_name = "deepseek/DeepSeek-R1-0528"

        self.client = ChatCompletionsClient(
            endpoint=self.endpoint,
            credential=AzureKeyCredential(self.token)
        )

        self.company_policy = self._load_policy(company_policy_path)
        self.conversation_history: List[Dict] = []

        # Context: last search results & last referenced property
        self.last_search_results: List[Dict] = []
        self.last_referenced_property: Optional[Dict] = None

        # Pending booking: stores slot details between "available" reply and "confirm"
        # Format: {"prop_id": int, "address": str, "date": date, "sh": int, "eh": int}
        self.pending_booking: Optional[Dict] = None


        self._price_relax    = self.company_policy.get("price_relaxation_pct", 0.15)
        self._amenity_radius = self.company_policy.get("amenity_search_radius_km", 1.5)
        self._guidelines     = self.company_policy.get("smart_guidelines", [])
        self._conv_flow      = self.company_policy.get("conversation_flow", {})
        self._tone           = self.company_policy.get("tone", "Professional and friendly.")

    # ------------------------------------------------------------------ #
    #  Helpers                                                             #
    # ------------------------------------------------------------------ #

    def _load_policy(self, path: str) -> Dict:
        try:
            if os.path.exists(path):
                with open(path, "r") as f:
                    return json.load(f)
        except Exception:
            pass
        return {}

    def _borough_aliases(self, text: str) -> Optional[str]:
        text = text.lower()
        mapping = {
            "manhattan": "Manhattan",
            "brooklyn": "Brooklyn",
            "queens": "Queens",
            "bronx": "Bronx", "the bronx": "Bronx",
            "staten island": "Staten Island", "si": "Staten Island",
        }
        for alias, canonical in mapping.items():
            if alias in text:
                return canonical
        return None

    def _parse_price(self, text: str) -> Optional[int]:
        """Parse prices like $1.5M, $500k, 2000000, 1,500,000"""
        text = text.lower().replace(",", "")
        m = re.search(r'\$?([\d.]+)\s*(m|million|k|thousand)?', text)
        if not m:
            return None
        val = float(m.group(1))
        suffix = m.group(2) or ""
        if suffix in ("m", "million"):
            val *= 1_000_000
        elif suffix in ("k", "thousand"):
            val *= 1_000
        return int(val)

    def _extract_params_from_text(self, text: str) -> Dict:
        """
        Rule-based extraction as fallback / supplement to LLM extraction.
        Returns dict with any found: beds, baths, borough, min_price, max_price, property_type
        """
        params = {}
        lower = text.lower()

        # Beds
        m = re.search(r'(\d+)\s*(?:bed(?:room)?s?|br\b)', lower)
        if m:
            params["beds"] = int(m.group(1))

        # Baths
        m = re.search(r'(\d+(?:\.\d+)?)\s*(?:bath(?:room)?s?|ba\b)', lower)
        if m:
            params["baths"] = float(m.group(1))

        # Borough
        borough = self._borough_aliases(lower)
        if borough:
            params["borough"] = borough

        # Price patterns
        # "under/below/less than X"
        m = re.search(r'(?:under|below|less than|max|maximum|up to|budget[^\d]*)\s*\$?([\d,.]+\s*(?:m|million|k|thousand)?)', lower)
        if m:
            price = self._parse_price(m.group(1))
            if price:
                params["max_price"] = price

        # "over/above/more than/at least X"
        m = re.search(r'(?:over|above|more than|at least|minimum|min|starting)\s*\$?([\d,.]+\s*(?:m|million|k|thousand)?)', lower)
        if m:
            price = self._parse_price(m.group(1))
            if price:
                params["min_price"] = price

        # "between X and Y" or "X to Y" or "X - Y"
        m = re.search(r'between\s*\$?([\d,.]+\s*(?:m|million|k|thousand)?)\s*(?:and|to|-)\s*\$?([\d,.]+\s*(?:m|million|k|thousand)?)', lower)
        if not m:
            m = re.search(r'\$?([\d,.]+\s*(?:m|million|k|thousand)?)\s*(?:to|-)\s*\$?([\d,.]+\s*(?:m|million|k|thousand)?)', lower)
        if m:
            p1 = self._parse_price(m.group(1))
            p2 = self._parse_price(m.group(2))
            if p1 and p2:
                params["min_price"] = min(p1, p2)
                params["max_price"] = max(p1, p2)

        # "around/approximately X" → ±20%
        m = re.search(r'(?:around|approximately|about|roughly|~)\s*\$?([\d,.]+\s*(?:m|million|k|thousand)?)', lower)
        if m and "min_price" not in params and "max_price" not in params:
            price = self._parse_price(m.group(1))
            if price:
                params["min_price"] = int(price * 0.80)
                params["max_price"] = int(price * 1.20)

        # Property type
        for ptype in ["condo", "house", "townhouse", "co-op", "apartment", "studio"]:
            if ptype in lower:
                params["property_type"] = ptype
                break

        # Amenity mentions
        if any(w in lower for w in ["school", "schools"]):
            params["need_schools"] = True
        if any(w in lower for w in ["hospital", "hospitals", "health", "medical"]):
            params["need_hospitals"] = True
        if any(w in lower for w in ["subway", "transit", "train", "station", "mta"]):
            params["need_transit"] = True

        return params

    def _intent(self, text: str) -> str:
        """Classify user intent."""
        lower = text.lower()

        # --- Booking continuation: slot changes / date changes mid-booking ---
        # If the user already has a property in context and says things like
        # "different slot", "change to monday", "9am instead", treat as appointment.
        if self.last_referenced_property and any(phrase in lower for phrase in [
            "different slot", "change slot", "another slot", "other slot",
            "different time", "change time", "change date", "different day",
            "instead", "how about", "what about", "confirm",
        ]):
            return "appointment"

        # Also treat pure weekday + time combinations as appointment continuation
        # e.g. "monday at 9am", "friday 3pm"
        if self.last_referenced_property:
            has_day = any(d in lower for d in ["monday", "tuesday", "wednesday",
                                                "thursday", "friday"])
            has_slot = any(s in lower for s in ["9am", "11am", "1pm", "3pm",
                                                 "9 am", "11 am", "1 pm", "3 pm",
                                                 "morning", "afternoon"])
            if has_day or has_slot:
                return "appointment"

        # --- Cancellation must be checked BEFORE appointment ---
        if any(phrase in lower for phrase in [
            "cancel appointment", "cancel booking", "cancel my appointment",
            "cancel the appointment", "cancel viewing", "cancel my booking",
            "cancel my visit", "cancel the booking"
        ]):
            return "cancel_appointment"

        # Appointment / booking
        if any(w in lower for w in ["book", "appointment", "viewing", "schedule", "tour", "visit"]):
            return "appointment"

        # Crime / safety about last result or referenced property
        if any(w in lower for w in ["crime", "safe", "safety", "dangerous", "security"]):
            return "crime_query"

        # Schools about last result
        if any(w in lower for w in ["school", "schools", "education"]) and \
           any(w in lower for w in ["near", "nearby", "around", "close"]):
            return "schools_query"

        # Hospitals
        if any(w in lower for w in ["hospital", "hospitals", "clinic", "health facility"]) and \
           any(w in lower for w in ["near", "nearby", "around", "close"]):
            return "hospitals_query"

        # Transit
        if any(w in lower for w in ["subway", "transit", "station", "train"]) and \
           any(w in lower for w in ["near", "nearby", "around", "close"]):
            return "transit_query"

        # Property details
        m = re.search(r'property\s*(?:id\s*)?#?\s*(\d+)', lower)
        if m:
            return "property_detail"

        # "more details", "tell me more", "details about the first one" etc.
        if any(w in lower for w in ["detail", "more about", "tell me about", "more info", "info about",
                                     "show me", "the first", "the second", "the third", "number 1",
                                     "number 2", "#1", "#2"]):
            return "property_detail"

        # Price per sqft / analysis
        if any(w in lower for w in ["price per sqft", "price analysis", "sqft", "value"]):
            return "price_analysis"

        # Greeting / general
        if any(w in lower for w in ["hello", "hi", "hey", "help", "what can you"]):
            return "greeting"

        # Search
        if any(w in lower for w in ["find", "search", "looking for", "want", "need", "show me",
                                     "list", "bedroom", "bath", "apartment", "house", "property",
                                     "properties", "budget", "price", "cheap", "expensive",
                                     "manhattan", "brooklyn", "queens", "bronx", "staten"]):
            return "search"

        return "general"

    def _resolve_property_reference(self, text: str) -> Optional[Dict]:
        """
        Try to resolve a reference like 'the first one', 'property 3', '#2', 'property id 42',
        'ID: 3363', 'apartment of ID: 3363', 'id 3363' from conversation context.
        """
        lower = text.lower()

        # Explicit property ID — broad pattern catches:
        #   "property id 42", "property #42", "ID: 3363", "id: 3363",
        #   "apartment of id: 3363", "for id 3363", etc.
        m = re.search(
            r'(?:property\s*(?:id\s*)?#?\s*|(?:^|[\s,;:])id[:\s#]*)\s*(\d+)',
            lower
        )
        if m:
            prop_id = int(m.group(1))
            result = self.db_helper.get_property_by_id(prop_id)
            if result:
                return result

        # Ordinal references: "the first", "number 2", "#3"
        ordinals = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
                    "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5}
        for word, idx in ordinals.items():
            if word in lower and self.last_search_results:
                if idx <= len(self.last_search_results):
                    return self.last_search_results[idx - 1]

        m = re.search(r'(?:number\s*|#\s*)(\d+)', lower)
        if m:
            idx = int(m.group(1))
            if self.last_search_results and idx <= len(self.last_search_results):
                return self.last_search_results[idx - 1]

        # Fall back to last referenced property
        return self.last_referenced_property

    # ------------------------------------------------------------------ #
    #  DB-backed responses                                                 #
    # ------------------------------------------------------------------ #

    def _do_search(self, params: Dict) -> str:
        beds = params.get("beds")
        baths = params.get("baths")
        borough = params.get("borough")
        min_price = params.get("min_price")
        max_price = params.get("max_price")

        # Only ask for missing info if we have NOTHING to search on.
        # If ANY filter is provided, just search — don't block the user.
        has_any_filter = any([borough, min_price, max_price, beds, baths])
        if not has_any_filter:
            return "🤔 " + self._conv_flow.get("missing_borough", "Which borough are you interested in, and what's your budget?")

        properties = self.db_helper.search_properties(
            min_price=min_price,
            max_price=max_price,
            beds=beds,
            baths=int(baths) if baths else None,
            borough=borough,
            limit=100
        )

        # If no results and we have a price filter, relax by policy pct
        if not properties and (min_price or max_price):
            relaxed_min = int(min_price * (1 - self._price_relax)) if min_price else None
            relaxed_max = int(max_price * (1 + self._price_relax)) if max_price else None
            properties = self.db_helper.search_properties(
                min_price=relaxed_min,
                max_price=relaxed_max,
                beds=beds,
                baths=int(baths) if baths else None,
                borough=borough,
                limit=100
            )
            if properties:
                note = "_(Price range slightly relaxed to find results)_\n\n"
            else:
                note = ""
        else:
            note = ""

        # If still nothing, drop bed/bath constraint
        if not properties and beds:
            properties = self.db_helper.search_properties(
                min_price=min_price,
                max_price=max_price,
                borough=borough,
                limit=100
            )
            if properties:
                note = "_(Bedroom filter relaxed to show available properties)_\n\n"

        if not properties:
            # Policy: suggest alternatives instead of hard reject
            alt_msg = ""
            if borough == "Manhattan" and max_price and max_price < 500_000:
                alt_msg = "\n\n💡 " + self._conv_flow.get(
                    "low_budget_manhattan",
                    "Manhattan properties typically start higher. Consider Brooklyn or Queens for similar budgets."
                )
            elif beds and beds >= 4 and max_price and max_price < 800_000:
                alt_msg = "\n\n💡 " + self._conv_flow.get(
                    "high_bedrooms_low_budget",
                    "For that bedroom count at this price, Bronx or Staten Island offer the best options."
                )
            return (
                "😕 I couldn't find properties matching those exact criteria."
                + alt_msg
                + "\n\nTry a different borough, wider price range, or fewer filters — or just tell me what's flexible!"
            )

        # Enrich with amenity counts (top 15 only for performance)
        enriched = []
        for prop in properties[:15]:
            p = dict(prop)
            if p.get("latitude") and p.get("longitude"):
                try:
                    p["_schools"] = len(self.db_helper.get_nearby_schools(p["latitude"], p["longitude"], self._amenity_radius))
                    p["_hospitals"] = len(self.db_helper.get_nearby_hospitals(p["latitude"], p["longitude"], self._amenity_radius))
                    p["_transit"] = len(self.db_helper.get_nearby_transit(p["latitude"], p["longitude"], self._amenity_radius))
                except Exception:
                    p["_schools"] = p["_hospitals"] = p["_transit"] = 0
            enriched.append(p)

        self.last_search_results = enriched
        if enriched:
            self.last_referenced_property = enriched[0]

        total = len(properties)
        response = f"{note}🏠 **Found {total} properties**"
        if total > 15:
            response += " (showing top 15)"
        response += ":\n\n"

        for i, prop in enumerate(enriched, 1):
            sqft = prop.get("sqft") or 0
            price_sqft = f"${prop['price'] / sqft:.0f}/sqft" if sqft else ""
            response += (
                f"**{i}. ${prop['price']:,}** — {prop.get('address', 'N/A')}\n"
                f"   🛏 {prop.get('beds', '?')} beds • 🚿 {prop.get('baths', '?')} baths"
                f" • 📐 {sqft:,} sqft {price_sqft}\n"
                f"   🏫 {prop.get('_schools', 0)} schools • 🏥 {prop.get('_hospitals', 0)} hospitals"
                f" • 🚇 {prop.get('_transit', 0)} transit  |  ID: `{prop['property_id']}`\n\n"
            )

        response += (
            "---\n"
            "💬 Ask me **details**, **crime rate**, **nearby schools**, or to **book a viewing** "
            "for any property (e.g. *'tell me about #1'* or *'crime rate near the second one'*)."
        )
        return response

    def _do_crime_query(self, prop: Dict) -> str:
        if not prop:
            return "Please specify which property you mean, or search for properties first."
        lat, lon = prop.get("latitude"), prop.get("longitude")
        if not lat or not lon:
            return f"I don't have coordinates for property {prop.get('property_id')} to look up crime data."

        crime_stats = self.db_helper.get_nearby_crimes(lat, lon, radius_km=1.0)
        total = crime_stats.get("total_crimes", 0)

        if total == 0:
            safety_label = "🟢 Very low crime"
        elif total < 10:
            safety_label = "🟢 Low crime"
        elif total < 30:
            safety_label = "🟡 Moderate crime"
        elif total < 60:
            safety_label = "🟠 Higher crime"
        else:
            safety_label = "🔴 High crime"

        response = (
            f"🛡️ **Crime Report** — {prop.get('address', 'this property')} *(within 1 km)*\n\n"
            f"**Safety level:** {safety_label} ({total} incidents)\n\n"
        )

        by_level = crime_stats.get("by_level", {})
        if by_level:
            response += "**By severity:**\n"
            for level, count in sorted(by_level.items(), key=lambda x: -x[1])[:5]:
                response += f"  • {level}: {count}\n"
            response += "\n"

        by_offense = crime_stats.get("by_offense", {})
        if by_offense:
            response += "**Top offenses:**\n"
            for offense, count in sorted(by_offense.items(), key=lambda x: -x[1])[:5]:
                response += f"  • {offense}: {count}\n"

        return response

    def _do_schools_query(self, prop: Dict) -> str:
        if not prop:
            return "Please specify which property you mean first."
        lat, lon = prop.get("latitude"), prop.get("longitude")
        if not lat or not lon:
            return "No coordinates available for that property."

        schools = self.db_helper.get_nearby_schools(lat, lon, radius_km=self._amenity_radius)
        if not schools:
            return f"No schools found within 1.5 km of {prop.get('address', 'that property')}."

        response = f"🏫 **Nearby Schools** — {prop.get('address', 'this property')} *(within 1.5 km)*\n\n"
        for s in schools[:10]:
            response += f"  • **{s.get('name', 'N/A')}** — {s.get('distance_km', '?')} km\n"
            if s.get("grades"):
                response += f"    Grades: {s['grades']}\n"
        return response

    def _do_hospitals_query(self, prop: Dict) -> str:
        if not prop:
            return "Please specify which property you mean first."
        lat, lon = prop.get("latitude"), prop.get("longitude")
        if not lat or not lon:
            return "No coordinates available for that property."

        hospitals = self.db_helper.get_nearby_hospitals(lat, lon, radius_km=self._amenity_radius)
        if not hospitals:
            return f"No health facilities found within 2 km of {prop.get('address', 'that property')}."

        response = f"🏥 **Nearby Health Facilities** — {prop.get('address', 'this property')} *(within 2 km)*\n\n"
        for h in hospitals[:10]:
            response += f"  • **{h.get('name', 'N/A')}** — {h.get('distance_km', '?')} km\n"
        return response

    def _do_transit_query(self, prop: Dict) -> str:
        if not prop:
            return "Please specify which property you mean first."
        lat, lon = prop.get("latitude"), prop.get("longitude")
        if not lat or not lon:
            return "No coordinates available for that property."

        stations = self.db_helper.get_nearby_transit(lat, lon, radius_km=self._amenity_radius)
        if not stations:
            return f"No transit stations found within 1 km of {prop.get('address', 'that property')}."

        response = f"🚇 **Nearby Transit Stations** — {prop.get('address', 'this property')} *(within 1 km)*\n\n"
        for s in stations[:10]:
            routes = s.get("routes", s.get("daytime_routes", ""))
            response += f"  • **{s.get('name', 'N/A')}** — {s.get('distance_km', '?')} km"
            if routes:
                response += f"  _(Lines: {routes})_"
            response += "\n"
        return response

    def _do_property_detail(self, prop: Dict) -> str:
        if not prop:
            return "Please specify which property (e.g. 'tell me about #1' or 'property id 42')."

        self.last_referenced_property = prop
        prop_id = prop.get("property_id")

        # Re-fetch full analysis from DB
        analysis = self.db_helper.get_property_price_analysis(prop_id)
        if "error" in analysis:
            p = prop
            amenities = {}
        else:
            p = analysis["property"]
            amenities = analysis.get("nearby_amenities", {})

        sqft = p.get("sqft") or 0
        price_sqft = f"${p['price'] / sqft:.0f}" if sqft else "N/A"

        response = (
            f"🏠 **Property Details — ID {prop_id}**\n\n"
            f"📍 **Address:** {p.get('address', 'N/A')}\n"
            f"💰 **Price:** ${p['price']:,}\n"
            f"🛏️ **Bedrooms:** {p.get('beds', 'N/A')}\n"
            f"🚿 **Bathrooms:** {p.get('baths', 'N/A')}\n"
            f"📐 **Size:** {sqft:,} sqft\n"
            f"📊 **Price/sqft:** {price_sqft}\n"
            f"🏙️ **Borough:** {p.get('borough', 'N/A')}\n\n"
        )

        if amenities:
            response += "**📍 Nearby Amenities (within 1 km):**\n"
            schools = amenities.get("schools", [])
            hospitals = amenities.get("hospitals", [])
            transit = amenities.get("transit_stations", [])
            crime = amenities.get("crime_stats", {})

            response += f"  🏫 {len(schools)} schools\n"
            response += f"  🏥 {len(hospitals)} health facilities\n"
            response += f"  🚇 {len(transit)} transit stations\n"

            total_crimes = crime.get("total_crimes", 0)
            if total_crimes == 0:
                safety = "🟢 Very low crime"
            elif total_crimes < 10:
                safety = "🟢 Low crime"
            elif total_crimes < 30:
                safety = "🟡 Moderate crime"
            elif total_crimes < 60:
                safety = "🟠 Higher crime"
            else:
                safety = "🔴 High crime"
            response += f"  🛡️ Safety: {safety} ({total_crimes} incidents)\n"

        response += (
            "\n📅 **Want to book a viewing?** Just say *'book appointment for this property'*!\n"
            "🔍 Ask about *crime rate*, *nearby schools*, *hospitals*, or *transit* for more details."
        )
        return response

    # ------------------------------------------------------------------ #
    #  Appointment — Google Calendar integrated                            #
    # ------------------------------------------------------------------ #

    def _do_appointment(self, prop: Dict, user_message: str,
                        flask_session: dict = None) -> str:
        """
        Handle booking intent with Google Calendar slot selection.
        flask_session is the Flask session dict passed in from the chat() call.
        All existing property-resolution logic is preserved exactly.
        """
        # --- Always honour an explicit ID in the message, even if prop was pre-resolved ---
        explicit_id_match = re.search(
            r'(?:property\s*(?:id\s*)?#?\s*|(?:^|[\s,;:])id[:\s#]*)\s*(\d+)',
            user_message.lower()
        )
        if explicit_id_match:
            requested_id = int(explicit_id_match.group(1))
            explicit_prop = self.db_helper.get_property_by_id(requested_id)
            if explicit_prop:
                prop = explicit_prop
            elif not prop:
                return f"⚠️ Property ID {requested_id} not found. Please check and try again."

        # --- Resolve property (original logic, unchanged) ---
        if not prop:
            m = re.search(r'(?:property\s*(?:id\s*)?#?\s*)?(\d+)', user_message.lower())
            if m:
                requested_id = int(m.group(1))
                prop = self.db_helper.get_property_by_id(requested_id)
                if not prop:
                    return f"⚠️ Property ID {requested_id} not found. Please check and try again."
            elif self.last_referenced_property:
                # Only fallback if user did NOT provide an ID
                prop = self.last_referenced_property
            if not prop:
                return (
                    "📅 I'd love to help you book a viewing! "
                    "Which property are you interested in? "
                    "You can say a property number from the list or give me the Property ID."
                )

        self.last_referenced_property = prop
        prop_id = prop.get("property_id")
        address = prop.get("address", "N/A")
        price   = prop.get("price", 0)

        prop_summary = (
            f"🏠 **{address}**\n"
            f"💰 ${price:,} • 🛏 {prop.get('beds', '?')} beds • 🚿 {prop.get('baths', '?')} baths\n"
            f"ID: `{prop_id}`\n\n"
        )

        lower = user_message.lower()

        # --- ASAP booking ---
        if any(w in lower for w in ["asap", "as soon as possible", "earliest",
                                     "soonest", "next available"]):
            result = cal.find_next_available_slot()
            if result:
                nd, sh, eh = result
                label = cal.SLOT_LABELS[(sh, eh)]
                self.pending_booking = {"prop_id": prop_id, "address": address,
                                        "date": nd, "sh": sh, "eh": eh}
                return (
                    f"📅 **Booking Request — ASAP**\n\n"
                    + prop_summary
                    + f"✅ **Next available slot:** {nd.strftime('%A, %B %d %Y')} — {label}\n\n"
                    f"Say **'confirm'** to book this slot, or pick a different date/time.\n\n"
                    f"__BOOK_SLOT__|{prop_id}|{address}|{nd.isoformat()}|{sh}|{eh}"
                )
            return (
                f"📅 **Booking Request**\n\n" + prop_summary
                + "⚠️ No slots available in the next 14 days. "
                  "Please call us at **(212) 555-0123** to arrange a viewing."
            )

        # --- Try to extract date from message ---
        date_obj = None
        for phrase in ["today", "tomorrow", "monday", "tuesday", "wednesday",
                       "thursday", "friday", "saturday", "sunday"]:
            if phrase in lower:
                date_obj = cal._parse_date(phrase)
                break
        if not date_obj:
            date_obj = cal._parse_date(user_message)

        # --- Try to extract time slot from message ---
        slot = cal._parse_slot_label(user_message)

        # --- Both date AND slot provided ---
        if date_obj and slot:
            sh, eh = slot
            available = cal.check_slot_availability(date_obj, sh, eh)
            if available:
                label = cal.SLOT_LABELS[(sh, eh)]
                self.pending_booking = {"prop_id": prop_id, "address": address,
                                        "date": date_obj, "sh": sh, "eh": eh}
                return (
                    f"📅 **Booking Request**\n\n"
                    + prop_summary
                    + f"✅ **{date_obj.strftime('%A, %B %d %Y')}** — {label} is **available!**\n\n"
                    f"Say **'confirm'** to book, or choose a different slot.\n\n"
                    f"__BOOK_SLOT__|{prop_id}|{address}|{date_obj.isoformat()}|{sh}|{eh}"
                )
            else:
                # Slot taken — find and suggest the next one
                next_slot = cal.find_next_available_slot(date_obj)
                if next_slot:
                    nd, ns, ne = next_slot
                    nl = cal.SLOT_LABELS[(ns, ne)]
                    self.pending_booking = {"prop_id": prop_id, "address": address,
                                            "date": nd, "sh": ns, "eh": ne}
                    return (
                        f"📅 **Booking Request**\n\n"
                        + prop_summary
                        + f"❌ That slot is already booked.\n\n"
                        f"💡 **Next available:** {nd.strftime('%A, %B %d %Y')} — {nl}\n\n"
                        f"Say **'confirm'** to book this instead.\n\n"
                        f"__BOOK_SLOT__|{prop_id}|{address}|{nd.isoformat()}|{ns}|{ne}"
                    )
                return (
                    f"📅 **Booking Request**\n\n" + prop_summary
                    + "⚠️ No slots available. Please call **(212) 555-0123**."
                )

        # --- Date provided but no slot — show full availability menu ---
        if date_obj:
            return (
                f"📅 **Booking Request**\n\n"
                + prop_summary
                + cal.format_slot_menu(date_obj)
                + "\n\nWhich slot works for you? (e.g. *'9am'*, *'1pm'*, *'3pm'*)"
            )

        # --- No date or slot — show today's menu and ASAP option ---
        today = datetime.date.today()
        return (
            f"📅 **Booking Request**\n\n"
            + prop_summary
            + "Please choose a date and time slot:\n\n"
            + cal.format_slot_menu(today)
            + "\n\nOr say **'ASAP'** and I'll find the earliest available slot for you! 🚀"
        )

    # ------------------------------------------------------------------ #
    #  Cancellation — Google Calendar integrated                           #
    # ------------------------------------------------------------------ #

    def _do_cancel_appointment(self, flask_session: dict = None) -> str:
        """
        Handle cancel intent. Checks Flask session for an active google_event_id.
        Returns a message with a __CANCEL_CONFIRM__ token so the frontend
        can render a confirmation button that calls /api/calendar/cancel.
        """
        event_id = (flask_session or {}).get("google_event_id")
        if not event_id:
            return (
                "❌ I couldn't find an active appointment to cancel in your current session.\n\n"
                "Appointments can only be cancelled during the same browser session they were booked. "
                "For older bookings, please call **(212) 555-0123**."
            )
        address = (flask_session or {}).get("booked_address", "your property")
        return (
            f"🗑️ **Cancel Appointment?**\n\n"
            f"I found your booking for **{address}**.\n\n"
            f"Click the button below to confirm cancellation.\n\n"
            f"__CANCEL_CONFIRM__"
        )

    # ------------------------------------------------------------------ #
    #  LLM fallback for general questions                                  #
    # ------------------------------------------------------------------ #

    def _call_llm(self, user_message: str) -> str:
        """Call LLM for general questions, passing conversation context."""
        guidelines_text = "\n".join(f"- {g}" for g in self._guidelines) if self._guidelines else ""
        system = (
            f"You are a helpful NYC Real Estate Assistant. Tone: {self._tone}\n\n"
            f"Guidelines:\n{guidelines_text}\n\n"
            "Answer questions about real estate, neighborhoods, and the NYC property market. "
            "Be concise and friendly. Do NOT make up property listings."
        )

        messages = [SystemMessage(content=system)]
        # Add last 6 turns of conversation for context
        for turn in self.conversation_history[-6:]:
            if turn["role"] == "user":
                messages.append(UserMessage(content=turn["content"]))
            else:
                messages.append(AssistantMessage(content=turn["content"]))
        messages.append(UserMessage(content=user_message))

        try:
            response = self.client.complete(
                messages=messages,
                model=self.model_name,
                temperature=0.5,
                max_tokens=600,
            )
            raw = response.choices[0].message.content
            # Strip <think>...</think> blocks that DeepSeek-R1 sometimes emits
            clean = re.sub(r'<think>.*?</think>', '', raw, flags=re.DOTALL).strip()
            return clean
        except Exception as e:
            return f"I encountered an API error: {e}. Please check your GITHUB_TOKEN."

    # ------------------------------------------------------------------ #
    #  Main chat entry point                                               #
    # ------------------------------------------------------------------ #

    def chat(self, user_message: str, flask_session: dict = None) -> str:
        self.conversation_history.append({"role": "user", "content": user_message})

        # --- Confirm pending booking ---
        # If user says "confirm" (or yes/ok/proceed) and we have a pending slot stored,
        # book it immediately without going through intent routing.
        lower_msg = user_message.lower().strip()
        if self.pending_booking and any(w in lower_msg for w in [
            "confirm", "yes", "ok", "sure", "book it", "go ahead",
            "proceed", "do it", "yes please", "yep", "yeah"
        ]):
            pb = self.pending_booking
            try:
                event_id = cal.book_appointment(
                    property_id=pb["prop_id"],
                    address=pb["address"],
                    date=pb["date"],
                    start_hour=pb["sh"],
                    end_hour=pb["eh"],
                )
            except Exception as e:
                print(f"[chatbot] book_appointment exception: {e}")
                event_id = None
            self.pending_booking = None   # clear after attempt
            if event_id:
                if flask_session is not None:
                    flask_session["google_event_id"]    = event_id
                    flask_session["booked_property_id"] = pb["prop_id"]
                    flask_session["booked_address"]     = pb["address"]
                slot_label = cal.SLOT_LABELS.get((pb["sh"], pb["eh"]),
                                                  f"{pb['sh']}:00–{pb['eh']}:00")
                response = (
                    f"✅ **Appointment Confirmed!**\n\n"
                    f"🏠 {pb['address']}\n"
                    f"📅 {pb['date'].strftime('%A, %B %d %Y')} — {slot_label}\n\n"
                    f"Your viewing has been added to Google Calendar.\n"
                    f"To cancel, say *'cancel my appointment'* anytime."
                )
            else:
                response = (
                    "⚠️ The slot was available but the calendar booking failed. "
                    "Please try again or call **(212) 555-0123**."
                )
            self.conversation_history.append({"role": "assistant", "content": response})
            return response

        intent = self._intent(user_message)

        # --- Cancel appointment ---
        if intent == "cancel_appointment":
            response = self._do_cancel_appointment(flask_session)

        # --- Greeting ---
        elif intent == "greeting":
            response = (
                "👋 **Hi! I'm your NYC Real Estate Assistant!**\n\n"
                "I can help you:\n"
                "  🔍 **Search** properties by price, bedrooms, borough\n"
                "  🛡️ **Check crime rates** in any area\n"
                "  🏫 **Find nearby schools**, hospitals & transit\n"
                "  📅 **Book viewings** via Google Calendar\n\n"
                "Just tell me what you're looking for — e.g. *'3 bedroom apartment in Queens under $800,000'*"
            )

        # --- Search ---
        elif intent == "search":
            params = self._extract_params_from_text(user_message)
            response = self._do_search(params)

        # --- Crime query ---
        elif intent == "crime_query":
            prop = self._resolve_property_reference(user_message)
            response = self._do_crime_query(prop)

        # --- Schools query ---
        elif intent == "schools_query":
            prop = self._resolve_property_reference(user_message)
            response = self._do_schools_query(prop)

        # --- Hospitals query ---
        elif intent == "hospitals_query":
            prop = self._resolve_property_reference(user_message)
            response = self._do_hospitals_query(prop)

        # --- Transit query ---
        elif intent == "transit_query":
            prop = self._resolve_property_reference(user_message)
            response = self._do_transit_query(prop)

        # --- Property detail ---
        elif intent == "property_detail":
            prop = self._resolve_property_reference(user_message)
            response = self._do_property_detail(prop)

        # --- Appointment (now Google Calendar aware) ---
        elif intent == "appointment":
            prop = self._resolve_property_reference(user_message)
            response = self._do_appointment(prop, user_message, flask_session)

        # --- General / fallback to LLM ---
        else:
            response = self._call_llm(user_message)

        self.conversation_history.append({"role": "assistant", "content": response})
        return response

    def reset_conversation(self):
        self.conversation_history = []
        self.last_search_results = []
        self.last_referenced_property = None
        self.pending_booking = None

    def close(self):
        self.db_helper.close()