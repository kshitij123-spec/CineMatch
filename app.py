
import os
import json
import threading
import pandas as pd
import requests
import re
import pickle
import numpy as np
import sqlite3
import secrets
import hmac

from pathlib import Path
from functools import wraps
from flask import (
    Flask, render_template, request, jsonify,
    redirect, url_for, session, flash
)
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from werkzeug.security import generate_password_hash, check_password_hash


# ==========================================
# 1. APPLICATION CONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")

app = Flask(__name__)

app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.getenv("COOKIE_SECURE", "false").lower() == "true"
)
app.config["PERMANENT_SESSION_LIFETIME"] = 60 * 60 * 24 * 7

DATABASE_FILE = BASE_DIR / "users.db"


# ==========================================
# 2. DATABASE
# ==========================================

def get_db_connection():
    connection = sqlite3.connect(DATABASE_FILE)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database():
    with get_db_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


initialize_database()


# ==========================================
# 3. CSRF PROTECTION
# ==========================================

def create_csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)

    return session["csrf_token"]


def valid_csrf_token():
    submitted = request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")

    return bool(
        submitted
        and expected
        and hmac.compare_digest(submitted, expected)
    )


# ==========================================
# 4. LOGIN REQUIRED DECORATOR
# ==========================================

def login_required(view_function):

    @wraps(view_function)
    def wrapped_view(*args, **kwargs):

        if not session.get("user_id"):

            if request.path.startswith(
                ("/search", "/recommend", "/poster")
            ):
                return jsonify({
                    "error": "Please log in to continue."
                }), 401

            return redirect(
                url_for("login", next=request.path)
            )

        return view_function(*args, **kwargs)

    return wrapped_view


# ==========================================
# 5. TMDB CONFIGURATION
# ==========================================

TMDB_API_KEY = os.getenv("TMDB_API_KEY", "").strip()

TMDB_BASE_URL = "https://api.themoviedb.org/3"

IMAGE_BASE_URL = "https://image.tmdb.org/t/p/w500"

CSV_FILE = BASE_DIR / "tmdb_5000_movies.csv"

MOVIE_LIST_FILE = BASE_DIR / "movie_list.pkl"

SIMILARITY_FILE = BASE_DIR / "similarity.pkl"


# ==========================================
# 6. HTTP SESSION
# ==========================================

# Separate name is important:
# Flask session is used for login.
# http_session is used for TMDB requests.

http_session = requests.Session()

retry_strategy = Retry(
    total=2,
    connect=2,
    read=1,
    backoff_factor=0.5,
    status_forcelist=[500, 502, 503, 504],
    allowed_methods=["GET"]
)

adapter = HTTPAdapter(max_retries=retry_strategy)

http_session.mount("https://", adapter)

http_session.headers.update({
    "User-Agent": "CineMatch/1.0"
})


# ==========================================
# 7. POSTER CACHE
# ==========================================

poster_cache = {}

poster_lock = threading.Lock()


# ==========================================
# 8. TITLE NORMALIZATION
# ==========================================

def normalize_title(title):

    return re.sub(
        r"[^a-z0-9]",
        "",
        str(title).lower()
    )


# ==========================================
# 9. GENRE CONVERSION
# ==========================================

def get_genres(genre_data):

    try:

        genres = json.loads(genre_data)

        return " / ".join(
            genre["name"] for genre in genres
        )

    except (TypeError, ValueError, KeyError):

        return "Unknown"


# ==========================================
# 10. TMDB API REQUEST
# ==========================================

def tmdb_request(endpoint, params=None):

    if not TMDB_API_KEY:
        return None

    request_params = {
        "api_key": TMDB_API_KEY
    }

    if params:
        request_params.update(params)

    try:

        response = http_session.get(
            f"{TMDB_BASE_URL}/{endpoint}",
            params=request_params,
            timeout=(5, 15)
        )

        if response.status_code == 401:
            print("TMDB authentication failed. Check API key.")
            return None

        if response.status_code == 429:
            print("TMDB API rate limit reached.")
            return None

        response.raise_for_status()

        return response.json()

    except requests.RequestException as error:

        print("TMDB request error:", error)
        return None

    except (ValueError, TypeError) as error:

        print("Invalid TMDB response:", error)
        return None


# ==========================================
# 11. POSTER FROM TMDB MOVIE ID
# ==========================================

def get_poster_by_id(movie_id):

    data = tmdb_request(f"movie/{movie_id}")

    if not data:
        return ""

    poster_path = data.get("poster_path")

    if poster_path:
        return IMAGE_BASE_URL + poster_path

    return ""


# ==========================================
# 12. FALLBACK POSTER SEARCH
# ==========================================

def search_movie_poster(title, year):

    if not title or title == "Unknown":
        return ""

    params = {
        "query": title,
        "include_adult": "false",
        "language": "en-US",
        "page": 1
    }

    if str(year).isdigit():
        params["year"] = str(year)

    data = tmdb_request("search/movie", params)

    if not data:
        return ""

    results = data.get("results", [])

    if not results:
        return ""

    target_title = normalize_title(title)

    exact_matches = []

    for result in results:

        result_titles = [
            result.get("title", ""),
            result.get("original_title", "")
        ]

        if any(
            normalize_title(name) == target_title
            for name in result_titles
            if name
        ):
            exact_matches.append(result)

    # Prefer exact title and year match

    for result in exact_matches:

        release_date = result.get("release_date", "")
        result_year = release_date[:4]
        poster_path = result.get("poster_path")

        if (
            poster_path
            and str(year).isdigit()
            and result_year == str(year)
        ):

            print("Poster found using title and year:", title)

            return IMAGE_BASE_URL + poster_path

    # Fallback to exact title match

    for result in exact_matches:

        poster_path = result.get("poster_path")

        if poster_path:

            print("Poster found using title:", title)

            return IMAGE_BASE_URL + poster_path

    return ""


# ==========================================
# 13. GET MOVIE POSTER
# ==========================================

def get_movie_poster(movie_id, title="", year=""):

    movie_id = int(movie_id)

    with poster_lock:

        if movie_id in poster_cache:
            return poster_cache[movie_id]

    movie = movie_lookup.get(movie_id)

    if movie:

        poster_path = movie.get("poster_path", "")

        if poster_path and poster_path.startswith("/"):

            poster_url = IMAGE_BASE_URL + poster_path

            with poster_lock:
                poster_cache[movie_id] = poster_url

            return poster_url

    if not TMDB_API_KEY:
        return ""

    poster_url = get_poster_by_id(movie_id)

    if not poster_url and title:

        print(f"Trying poster fallback for: {title}")

        poster_url = search_movie_poster(title, year)

    if poster_url:

        with poster_lock:
            poster_cache[movie_id] = poster_url

    return poster_url


# ==========================================
# 14. LOAD DATASET
# ==========================================

if not CSV_FILE.exists():

    raise FileNotFoundError(
        f"Dataset not found: {CSV_FILE}"
    )

df = pd.read_csv(CSV_FILE)

required_columns = [
    "id",
    "title",
    "genres",
    "release_date",
    "vote_average",
    "overview"
]

missing_columns = [
    column for column in required_columns
    if column not in df.columns
]

if missing_columns:

    raise ValueError(
        f"Missing CSV columns: {missing_columns}"
    )

HAS_POSTER_PATH = "poster_path" in df.columns

print(
    "CSV poster_path column available:",
    HAS_POSTER_PATH
)


# ==========================================
# 15. PREPARE MOVIE DATA
# ==========================================

movies = []

movie_lookup = {}

for _, row in df.iterrows():

    try:

        movie_id = int(row["id"])

        title = (
            str(row["title"])
            if pd.notna(row["title"])
            else "Unknown"
        )

        genre = get_genres(row["genres"])

        release_date = row["release_date"]

        year = (
            str(release_date)[:4]
            if pd.notna(release_date)
            else "N/A"
        )

        rating = (
            round(float(row["vote_average"]), 1)
            if pd.notna(row["vote_average"])
            else 0
        )

        overview = (
            str(row["overview"])
            if pd.notna(row["overview"])
            else ""
        )

        poster_path = ""

        if HAS_POSTER_PATH:

            if pd.notna(row["poster_path"]):

                poster_path = str(
                    row["poster_path"]
                ).strip()

        movie = {
            "id": movie_id,
            "title": title,
            "genre": genre,
            "year": year,
            "rating": rating,
            "overview": overview,
            "poster_path": poster_path
        }

        movies.append(movie)

        movie_lookup[movie_id] = movie

    except (ValueError, TypeError) as error:

        print("Skipping invalid movie:", error)


print("Total movies loaded:", len(movies))


# ==========================================
# 16. LOAD MACHINE LEARNING MODEL
# ==========================================

movie_list = None

similarity = None

model_movie_ids = None

model_index = {}

movie_id_column = None

MODEL_LOADED = False

try:

    if not MOVIE_LIST_FILE.exists():

        raise FileNotFoundError(
            f"Movie list not found: {MOVIE_LIST_FILE}"
        )

    if not SIMILARITY_FILE.exists():

        raise FileNotFoundError(
            f"Similarity file not found: {SIMILARITY_FILE}"
        )

    with open(MOVIE_LIST_FILE, "rb") as file:
        movie_list = pickle.load(file)

    with open(SIMILARITY_FILE, "rb") as file:
        similarity = pickle.load(file)

    if not isinstance(movie_list, pd.DataFrame):
        movie_list = pd.DataFrame(movie_list)

    print("\n========== ML MODEL DIAGNOSTICS ==========")

    print("Movie list columns:", movie_list.columns.tolist())

    print("Total model rows:", len(movie_list))

    if "movie_id" in movie_list.columns:
        movie_id_column = "movie_id"

    elif "id" in movie_list.columns:
        movie_id_column = "id"

    else:
        raise ValueError(
            "Movie list must contain movie_id or id column."
        )

    model_movie_ids = pd.to_numeric(
        movie_list[movie_id_column],
        errors="coerce"
    )

    if model_movie_ids.isna().any():

        raise ValueError(
            "Invalid movie IDs found in movie_list.pkl"
        )

    model_movie_ids = model_movie_ids.astype(int)

    duplicate_mask = model_movie_ids.duplicated(
        keep=False
    )

    print("Unique movie IDs:", model_movie_ids.nunique())

    print("Duplicate rows:", int(duplicate_mask.sum()))

    if duplicate_mask.any():

        print("\nDuplicate movie entries:")

        print(
            movie_list.loc[
                duplicate_mask
            ].head(20).to_string(index=False)
        )

    else:

        print("No duplicate movie IDs found.")

    similarity = np.asarray(similarity)

    if similarity.ndim != 2:

        raise ValueError(
            "Similarity matrix must be two-dimensional."
        )

    if (
        similarity.shape[0] != len(movie_list)
        or similarity.shape[1] != len(movie_list)
    ):

        raise ValueError(
            "Movie list and similarity matrix dimensions do not match."
        )

    # Keep first occurrence of each ID.
    # Do not modify the original notebook or pickle files.

    model_index = {}

    for index, movie_id in enumerate(model_movie_ids):

        movie_id = int(movie_id)

        if movie_id not in model_index:
            model_index[movie_id] = index

    print("\nUnique movie IDs mapped:", len(model_index))

    print(
        "Duplicate entries skipped:",
        len(movie_list) - len(model_index)
    )

    MODEL_LOADED = True

    print("\nMachine Learning model loaded successfully!")

    print("Model movies:", len(movie_list))

    print("Similarity matrix shape:", similarity.shape)

    print("==========================================\n")


except Exception as error:

    print("\nML MODEL LOADING FAILED:", error)

    print(
        "Movie search will continue, "
        "but recommendations are unavailable."
    )

    movie_list = None
    similarity = None
    model_movie_ids = None
    model_index = {}
    movie_id_column = None
    MODEL_LOADED = False


# ==========================================
# 17. SIGNUP ROUTE
# ==========================================

@app.route("/signup", methods=["GET", "POST"])
def signup():

    if session.get("user_id"):
        return redirect(url_for("home"))

    if request.method == "POST":

        if not valid_csrf_token():

            flash(
                "Your session expired. Please try again.",
                "error"
            )

            return redirect(url_for("signup"))

        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not name or not email or not password or not confirm_password:

            flash("Please fill in all fields.", "error")

        elif len(name) > 80:

            flash("Name must be 80 characters or fewer.", "error")

        elif not re.fullmatch(
            r"[^\s@]+@[^\s@]+\.[^\s@]+",
            email
        ):

            flash("Please enter a valid email address.", "error")

        elif len(password) < 8:

            flash(
                "Password must contain at least 8 characters.",
                "error"
            )

        elif password != confirm_password:

            flash("Passwords do not match.", "error")

        else:

            try:

                with get_db_connection() as connection:

                    cursor = connection.execute(
                        """
                        INSERT INTO users
                        (name, email, password_hash)
                        VALUES (?, ?, ?)
                        """,
                        (
                            name,
                            email,
                            generate_password_hash(password)
                        )
                    )

                    user_id = cursor.lastrowid

                session.clear()

                session.permanent = True
                session["user_id"] = user_id
                session["user_name"] = name
                session["user_email"] = email

                create_csrf_token()

                return redirect(url_for("home"))

            except sqlite3.IntegrityError:

                flash(
                    "An account with this email already exists. Please log in.",
                    "error"
                )

    return render_template(
        "signup.html",
        csrf_token=create_csrf_token()
    )


# ==========================================
# 18. LOGIN ROUTE
# ==========================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if session.get("user_id"):
        return redirect(url_for("home"))

    if request.method == "POST":

        if not valid_csrf_token():

            flash(
                "Your session expired. Please try again.",
                "error"
            )

            return redirect(url_for("login"))

        email = request.form.get("email", "").strip().lower()

        password = request.form.get("password", "")

        if not email or not password:

            flash(
                "Please enter your email and password.",
                "error"
            )

        else:

            with get_db_connection() as connection:

                user = connection.execute(
                    """
                    SELECT id, name, email, password_hash
                    FROM users
                    WHERE email = ?
                    """,
                    (email,)
                ).fetchone()

            if user and check_password_hash(
                user["password_hash"],
                password
            ):

                session.clear()

                session.permanent = True

                session["user_id"] = user["id"]
                session["user_name"] = user["name"]
                session["user_email"] = user["email"]

                create_csrf_token()

                return redirect(url_for("home"))

            flash("Incorrect email or password.", "error")

    return render_template(
        "login.html",
        csrf_token=create_csrf_token()
    )


# ==========================================
# 19. LOGOUT ROUTE
# ==========================================

@app.route("/logout", methods=["POST"])
@login_required
def logout():

    if not valid_csrf_token():

        return (
            "Invalid security token. Please refresh the page and try again.",
            400
        )

    session.clear()

    return redirect(url_for("login"))


# ==========================================
# 20. HOMEPAGE
# ==========================================

@app.route("/")
@login_required
def home():

    return render_template(
        "index.html",
        movies=movies
    )


# ==========================================
# 21. LAZY LOAD POSTER API
# ==========================================

@app.route("/poster/<int:movie_id>")
@login_required
def movie_poster(movie_id):

    movie = movie_lookup.get(movie_id)

    if not movie:
        return "", 404

    poster_url = get_movie_poster(
        movie_id,
        movie["title"],
        movie["year"]
    )

    if not poster_url:
        return "", 404

    return redirect(
        poster_url,
        code=302
    )


# ==========================================
# 22. MOVIE SEARCH API
# ==========================================

@app.route("/search")
@login_required
def search():

    query = request.args.get(
        "q",
        ""
    ).strip().lower()

    if not query:
        return jsonify([])

    results = [

        movie.copy()

        for movie in movies

        if query in movie["title"].lower()

    ][:30]

    for movie in results:

        movie["poster_url"] = (
            f"/poster/{movie['id']}"
        )

    return jsonify(results)


# ==========================================
# 23. MACHINE LEARNING RECOMMENDATION API
# ==========================================

@app.route("/recommend/<int:movie_id>")
@login_required
def recommend(movie_id):

    if not MODEL_LOADED:

        return jsonify({
            "error": "Machine Learning model is not loaded."
        }), 503

    if movie_id not in model_index:

        return jsonify({
            "error": "Selected movie is not available in the ML model."
        }), 404

    movie_position = model_index[movie_id]

    distances = similarity[movie_position]

    sorted_indices = np.argsort(
        distances
    )[::-1]

    recommendations = []

    seen_movie_ids = {movie_id}

    for index in sorted_indices:

        index = int(index)

        recommended_id = int(
            model_movie_ids.iloc[index]
        )

        if recommended_id in seen_movie_ids:
            continue

        seen_movie_ids.add(recommended_id)

        movie = movie_lookup.get(recommended_id)

        if not movie:
            continue

        recommended_movie = movie.copy()

        recommended_movie["poster_url"] = (
            f"/poster/{recommended_id}"
        )

        recommended_movie["similarity_score"] = round(
            float(distances[index]),
            3
        )

        recommendations.append(recommended_movie)

        if len(recommendations) == 5:
            break

    return jsonify(recommendations)


# ==========================================
# 24. HEALTH CHECK
# ==========================================

@app.route("/health")
def health():

    return jsonify({

        "status": "running",

        "total_movies": len(movies),

        "tmdb_api_configured": bool(TMDB_API_KEY),

        "cached_posters": len(poster_cache),

        "csv_has_poster_path": HAS_POSTER_PATH,

        "ml_model_loaded": MODEL_LOADED,

        "ml_model_movies": (
            len(movie_list)
            if MODEL_LOADED
            else 0
        ),

        "unique_model_movie_ids": (
            len(model_index)
            if MODEL_LOADED
            else 0
        )

    })


# ==========================================
# 25. START APPLICATION
# ==========================================

if __name__ == "__main__":

    print("\n================================")

    print("CINEMATCH MOVIE RECOMMENDER")

    print("================================")

    print("Dataset movies:", len(movies))

    print(
        "TMDB API configured:",
        bool(TMDB_API_KEY)
    )

    print(
        "CSV poster_path available:",
        HAS_POSTER_PATH
    )

    print("ML model loaded:", MODEL_LOADED)

    print("Poster loading: Lazy Loading Enabled")

    print("Poster source: TMDB API + Optional CSV path")

    print("Server: http://127.0.0.1:5000")

    print("Authentication: Email + Password enabled")

    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 5000)),
        debug=os.getenv("FLASK_DEBUG", "false").lower() == "true"
    )
