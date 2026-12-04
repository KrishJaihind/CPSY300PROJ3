import hashlib
import json
import os
from datetime import datetime, timezone
from io import StringIO
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
from azure.storage.blob import BlobServiceClient
import pandas as pd

app = Flask(__name__)
CORS(app)

CONNECTION_STRING = os.environ.get("AZURE_STORAGE_CONNECTION_STRING", "")
CONTAINER_NAME = "datasets"
BLOB_NAME = "All_Diets.csv"
CACHE_FILE = "cache_data.json"
USERS_FILE = "users.json"


def hash_password(password: str, salt: str = "nutritional_salt_2026") -> str:
    return hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()


def load_users() -> dict:
    if os.path.exists(USERS_FILE):
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    default_users = {
        "demo@nutritional.app": {
            "name": "Demo User",
            "password_hash": hash_password("Demo@123"),
        }
    }
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(default_users, f, indent=2)
    return default_users


def fetch_blob_csv_text() -> str:
    if CONNECTION_STRING:
        client = BlobServiceClient.from_connection_string(CONNECTION_STRING)
        blob_client = client.get_blob_client(container=CONTAINER_NAME, blob=BLOB_NAME)
        return blob_client.download_blob().content_as_text(encoding="utf-8")
    raise RuntimeError("AZURE_STORAGE_CONNECTION_STRING is not set")


def clean_and_compute(csv_text: str) -> dict:
    df = pd.read_csv(StringIO(csv_text))
    df.columns = [c.strip() for c in df.columns]
    df = df.dropna(subset=["Recipe_name", "Diet_type"]).drop_duplicates()

    for col in ["Protein(g)", "Carbs(g)", "Fat(g)"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    recipes = df.to_dict(orient="records")
    by_diet = (
        df.groupby("Diet_type", as_index=False)[["Protein(g)", "Carbs(g)", "Fat(g)"]]
        .mean()
        .round(2)
        .to_dict(orient="records")
    )

    return {
        "total_recipes": len(recipes),
        "by_diet_avg": by_diet,
        "recipes": recipes,
    }


def sync_cache_once() -> dict:
    csv_text = fetch_blob_csv_text()
    blob_hash = hashlib.sha256(csv_text.encode("utf-8")).hexdigest()

    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if cached.get("blob_hash") == blob_hash:
            return {
                "cache_hit": True,
                "cleaned_now": False,
                "message": "Blob unchanged -> served from cache",
                "data": cached,
            }

    computed = clean_and_compute(csv_text)
    payload = {
        "blob_name": BLOB_NAME,
        "blob_hash": blob_hash,
        "last_cleaned_at": datetime.now(timezone.utc).isoformat(),
        **computed,
    }
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    return {
        "cache_hit": False,
        "cleaned_now": True,
        "message": "New/updated blob detected -> cleaned once and cached",
        "data": payload,
    }


@app.route("/", methods=["GET"])
def serve_ui():
    base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    return send_from_directory(base_dir, "UI-for-project3.html")


@app.route("/api/auth/login", methods=["POST"])
def login():
    body = request.get_json(force=True) or {}
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    users = load_users()
    user = users.get(email)
    if not user or user["password_hash"] != hash_password(password):
        return jsonify({"ok": False, "error": "Invalid email or password"}), 401
    return jsonify({"ok": True, "email": email, "name": user["name"]})

@app.route("/api/auth/register", methods=["POST"])
def register():
    body = request.get_json(force=True) or {}
    name = (body.get("name") or "").strip() or "User"
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    if not email or not password:
        return jsonify({"ok": False, "error": "Email and password required"}), 400
    users = load_users()
    users[email] = {
        "name": name,
        "password_hash": hash_password(password),
    }
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, indent=2)
    return jsonify({"ok": True, "email": email, "name": name})

@app.route("/api/insights", methods=["GET"])
def get_insights():
    diet = (request.args.get("diet") or "").strip().lower()
    q = (request.args.get("q") or "").strip().lower()
    page = max(1, int(request.args.get("page", 1)))
    limit = max(1, min(50, int(request.args.get("limit", 10))))

    result = sync_cache_once()
    data = result["data"]
    rows = data["recipes"]

    if diet and diet != "all":
        rows = [r for r in rows if str(r.get("Diet_type", "")).lower() == diet]
    if q:
        rows = [
            r
            for r in rows
            if q in str(r.get("Recipe_name", "")).lower()
            or q in str(r.get("Cuisine_type", "")).lower()
        ]

    total = len(rows)
    start = (page - 1) * limit
    paged_rows = rows[start : start + limit]

    return jsonify(
        {
            "cache_hit": result["cache_hit"],
            "cleaned_now": result["cleaned_now"],
            "status_message": result["message"],
            "last_cleaned_at": data["last_cleaned_at"],
            "blob_hash": data["blob_hash"][:12],
            "by_diet_avg": data["by_diet_avg"],
            "page": page,
            "total": total,
            "items": paged_rows,
        }
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)