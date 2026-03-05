import sqlite3
import math


class RealEstateQueryHelper:
    def __init__(self, db_path):
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.cursor = self.conn.cursor()

    # ------------------------------------------------------------------ #
    #  Borough mapping                                                     #
    #  The import script stores ADMINISTRATIVE_AREA_LEVEL_2 in borough    #
    #  (county names like "Richmond County") and SUBLOCALITY in           #
    #  neighborhood (e.g. "Staten Island"). We must search both.          #
    # ------------------------------------------------------------------ #
    BOROUGH_MAP = {
        "manhattan":     ["New York County", "Manhattan"],
        "brooklyn":      ["Kings County", "Brooklyn"],
        "queens":        ["Queens County", "Queens"],
        "bronx":         ["Bronx County", "Bronx", "The Bronx"],
        "the bronx":     ["Bronx County", "Bronx", "The Bronx"],
        "staten island": ["Richmond County", "Staten Island"],
        "staten":        ["Richmond County", "Staten Island"],
        "si":            ["Richmond County", "Staten Island"],
    }

    def _borough_variants(self, borough: str):
        key = borough.lower().strip()
        return self.BOROUGH_MAP.get(key, [borough])

    # ------------------------------------------------------------------ #
    #  Haversine distance (km)                                             #
    # ------------------------------------------------------------------ #
    def calculate_distance(self, lat1, lon1, lat2, lon2):
        if None in [lat1, lon1, lat2, lon2]:
            return None
        R = 6371
        lat1_r = math.radians(lat1)
        lat2_r = math.radians(lat2)
        dlat = math.radians(lat2 - lat1)
        dlon = math.radians(lon2 - lon1)
        a = math.sin(dlat / 2) ** 2 + math.cos(lat1_r) * math.cos(lat2_r) * math.sin(dlon / 2) ** 2
        return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    # ------------------------------------------------------------------ #
    #  Property search                                                     #
    # ------------------------------------------------------------------ #
    def search_properties(self, min_price=None, max_price=None, beds=None,
                          baths=None, borough=None, neighborhood=None, limit=100):
        query = "SELECT * FROM properties WHERE 1=1"
        params = []

        if min_price is not None:
            query += " AND price >= ?"
            params.append(min_price)
        if max_price is not None:
            query += " AND price <= ?"
            params.append(max_price)
        if beds is not None:
            query += " AND beds >= ?"
            params.append(beds)
        if baths is not None:
            query += " AND baths >= ?"
            params.append(baths)
        if borough:
            variants = self._borough_variants(borough)
            placeholders = ",".join("?" * len(variants))
            # Match borough column (county name) OR neighborhood column (sublocality)
            query += f" AND (borough IN ({placeholders}) OR neighborhood IN ({placeholders}))"
            params.extend(variants)
            params.extend(variants)
        if neighborhood:
            query += " AND neighborhood = ?"
            params.append(neighborhood)

        query += " ORDER BY price LIMIT ?"
        params.append(limit)

        try:
            results = self.cursor.execute(query, params).fetchall()
            return [dict(row) for row in results]
        except sqlite3.OperationalError as e:
            print(f"DB search error: {e}")
            return []

    def get_property_by_id(self, property_id):
        try:
            result = self.cursor.execute(
                "SELECT * FROM properties WHERE property_id = ?", (property_id,)
            ).fetchone()
            return dict(result) if result else None
        except Exception as e:
            print(f"get_property_by_id error: {e}")
            return None

    # ------------------------------------------------------------------ #
    #  Generic nearby helper (bounding box + haversine)                   #
    # ------------------------------------------------------------------ #
    def _get_nearby(self, table: str, lat: float, lon: float, radius_km: float = 1.0):
        lat_delta = radius_km / 111.0
        lon_delta = radius_km / (111.0 * math.cos(math.radians(lat)))
        try:
            rows = self.conn.execute(
                f"""SELECT * FROM {table}
                    WHERE latitude BETWEEN ? AND ?
                      AND longitude BETWEEN ? AND ?""",
                (lat - lat_delta, lat + lat_delta,
                 lon - lon_delta, lon + lon_delta)
            ).fetchall()
        except sqlite3.OperationalError:
            try:
                rows = self.conn.execute(
                    f"SELECT * FROM {table} WHERE latitude IS NOT NULL AND longitude IS NOT NULL"
                ).fetchall()
            except Exception as e:
                print(f"_get_nearby {table} error: {e}")
                return []

        nearby = []
        for row in rows:
            r = dict(row)
            dist = self.calculate_distance(lat, lon, r.get("latitude"), r.get("longitude"))
            if dist is not None and dist <= radius_km:
                r["distance_km"] = round(dist, 3)
                nearby.append(r)
        return sorted(nearby, key=lambda x: x["distance_km"])

    def get_nearby_schools(self, latitude, longitude, radius_km=1.0):
        return self._get_nearby("schools", latitude, longitude, radius_km)

    def get_nearby_hospitals(self, latitude, longitude, radius_km=1.0):
        return self._get_nearby("health_facilities", latitude, longitude, radius_km)

    def get_nearby_transit(self, latitude, longitude, radius_km=1.0):
        return self._get_nearby("transit_stations", latitude, longitude, radius_km)

    def get_nearby_crimes(self, latitude, longitude, radius_km=1.0):
        nearby = self._get_nearby("crime_data", latitude, longitude, radius_km)
        stats = {
            "total_crimes": len(nearby),
            "by_offense": {},
            "by_level": {},
            "crimes": nearby[:20]
        }
        for crime in nearby:
            offense = crime.get("offense_description", "Unknown")
            level = crime.get("offense_level", "Unknown")
            stats["by_offense"][offense] = stats["by_offense"].get(offense, 0) + 1
            stats["by_level"][level] = stats["by_level"].get(level, 0) + 1
        return stats

    # ------------------------------------------------------------------ #
    #  Full property analysis                                              #
    # ------------------------------------------------------------------ #
    def get_property_price_analysis(self, property_id):
        prop = self.get_property_by_id(property_id)
        if not prop:
            return {"error": "Property not found"}
        sqft = prop.get("sqft") or 0
        analysis = {
            "property": prop,
            "price_per_sqft": round(prop["price"] / sqft, 2) if sqft else None
        }
        if prop.get("latitude") and prop.get("longitude"):
            analysis["nearby_amenities"] = {
                "schools": self.get_nearby_schools(prop["latitude"], prop["longitude"]),
                "hospitals": self.get_nearby_hospitals(prop["latitude"], prop["longitude"]),
                "transit_stations": self.get_nearby_transit(prop["latitude"], prop["longitude"]),
                "crime_stats": self.get_nearby_crimes(prop["latitude"], prop["longitude"])
            }
        if prop.get("neighborhood") and prop.get("borough"):
            try:
                nb = self.cursor.execute(
                    "SELECT * FROM neighborhood_stats WHERE neighborhood = ? AND borough = ?",
                    (prop["neighborhood"], prop["borough"])
                ).fetchone()
                if nb:
                    analysis["neighborhood_stats"] = dict(nb)
            except Exception:
                pass
        return analysis

    def get_borough_statistics(self):
        try:
            results = self.cursor.execute(
                "SELECT * FROM borough_statistics ORDER BY property_count DESC"
            ).fetchall()
            return [dict(r) for r in results]
        except Exception:
            return []

    def close(self):
        self.conn.close()
