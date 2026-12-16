import json
import os
import random
import re
import urllib.error
import urllib.parse
import urllib.request
from flask import Flask, render_template, request, jsonify, session, redirect, url_for
import spotipy
from spotipy.oauth2 import SpotifyOAuth

try:
    from google import genai
    from google.genai import types
except Exception:
    genai = None
    types = None

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "statify-session-secret-key-2026")

CLIENT_ID = os.environ.get("SPOTIPY_CLIENT_ID")
CLIENT_SECRET = os.environ.get("SPOTIPY_CLIENT_SECRET")
REDIRECT_URI = os.environ.get("SPOTIPY_REDIRECT_URI", "https://statify-iqhv.onrender.com/callback")
SCOPE = "playlist-modify-public playlist-modify-private user-read-private"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def get_oauth():
    return SpotifyOAuth(
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        redirect_uri=REDIRECT_URI,
        scope=SCOPE,
        cache_path=None,
    )


def get_valid_access_token():
    token_info = session.get("token_info")
    if not token_info or not CLIENT_ID or not CLIENT_SECRET:
        return None
    oauth = get_oauth()
    if oauth.is_token_expired(token_info):
        refresh_token = token_info.get("refresh_token")
        if not refresh_token:
            return None
        token_info = oauth.refresh_access_token(refresh_token)
        session["token_info"] = token_info
    return token_info.get("access_token")


def get_user_spotify():
    access_token = get_valid_access_token()
    if not access_token:
        return None
    return spotipy.Spotify(auth=access_token)


def extract_playlist_id(raw_url: str):
    match = re.search(r"playlist/([a-zA-Z0-9]+)", (raw_url or "").strip())
    return match.group(1) if match else None


def fetch_html(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def fetch_json(url: str, timeout: int = 12) -> dict:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def fetch_playlist_data(playlist_id: str) -> dict:
    embed_url = f"https://open.spotify.com/embed/playlist/{playlist_id}"
    html = fetch_html(embed_url, timeout=15)

    match = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html,
        re.DOTALL,
    )
    if not match:
        raise RuntimeError("Could not read playlist data. Make sure the playlist is set to Public.")

    payload = json.loads(match.group(1))
    entity = (
        payload.get("props", {})
        .get("pageProps", {})
        .get("state", {})
        .get("data", {})
        .get("entity", {})
    )
    if not entity or not entity.get("trackList"):
        raise RuntimeError("No tracks found. Make sure the playlist is Public and not empty.")

    tracks = []
    for item in entity.get("trackList", []):
        title = item.get("title")
        if not title:
            continue
        tracks.append({
            "title": title,
            "artist": item.get("subtitle", "Unknown Artist"),
            "sec": int((item.get("duration", 0) or 0) // 1000),
            "explicit": bool(item.get("isExplicit", False)),
        })

    return {
        "id": playlist_id,
        "title": entity.get("name") or entity.get("title") or "Untitled Playlist",
        "owner": entity.get("subtitle") or "Spotify User",
        "tracks": tracks,
    }


def extract_top_artists(tracks: list[dict], limit: int = 4) -> list[str]:
    counts = {}
    for t in tracks:
        for part in (t.get("artist") or "").split(","):
            name = part.strip()
            if name:
                counts[name] = counts.get(name, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    return [name for name, _ in ranked[:limit]]


def build_excluded_set(tracks: list[dict] | None) -> set[str]:
    excluded = set()
    for t in tracks or []:
        title_l = (t.get("title") or "").strip().lower()
        artist_l = (t.get("artist") or "").strip().lower()
        if title_l:
            excluded.add(f"{title_l}||{artist_l}")
            excluded.add(title_l)
    return excluded


def enrich_track_metadata(title: str, artist: str) -> tuple[int, bool]:
    try:
        q = urllib.parse.quote(f"{title} {artist}")
        data = fetch_json(
            f"https://itunes.apple.com/search?term={q}&media=music&entity=song&limit=1",
            timeout=8,
        )
        results = data.get("results", [])
        if results:
            sec = int((results[0].get("trackTimeMillis", 210000) or 210000) // 1000)
            explicit = (results[0].get("trackExplicitness") or "").lower() == "explicit"
            return sec, explicit
    except Exception:
        pass
    return 210, False


def discover_outside_single_tracks(
    pl: dict,
    mood_query: str = "",
    max_extra: int = 24,
    excluded: set[str] | None = None,
    roll: int = 0,
) -> list[dict]:
    blocked = set(excluded or set())
    for t in pl.get("tracks", []):
        title_l = (t.get("title") or "").strip().lower()
        artist_l = (t.get("artist") or "").strip().lower()
        if title_l:
            blocked.add(f"{title_l}||{artist_l}")
            blocked.add(title_l)

    top_artists = extract_top_artists(pl.get("tracks", []), limit=5)
    clean_mood = (mood_query or "").strip()

    seed_queries = []
    if clean_mood:
        seed_queries.extend([
            f"{clean_mood} {pl.get('title', '')}".strip(),
            f"{clean_mood} alternative indie",
            f"{clean_mood} remix edit",
            f"{clean_mood} electronic deep",
            f"{clean_mood} dance groove",
        ])
        for a in top_artists:
            seed_queries.append(f"{a} {clean_mood}".strip())
    else:
        for a in top_artists:
            seed_queries.append(f"{a} similar")
        seed_queries.extend([
            pl.get("title", "indie alternative"),
            "alternative indie vibe",
            "late night electronic indie",
        ])

    if seed_queries and roll:
        shift = roll % len(seed_queries)
        seed_queries = seed_queries[shift:] + seed_queries[:shift]

    discovered = []
    seen = set()

    for q in seed_queries[:6]:
        encoded = urllib.parse.quote(q)
        url = f"https://itunes.apple.com/search?term={encoded}&media=music&entity=song&limit=25"
        try:
            payload = fetch_json(url, timeout=10)
        except Exception:
            continue

        items = list(payload.get("results", []))
        if roll:
            random.Random(roll * 97 + len(q)).shuffle(items)

        for item in items:
            title = (item.get("trackName") or "").strip()
            artist = (item.get("artistName") or "").strip()
            if not title or not artist:
                continue

            lower_title = title.lower()
            if any(bad in lower_title for bad in ["karaoke", "tribute", "instrumental version", "8-bit"]):
                continue

            full_key = f"{lower_title}||{artist.lower()}"
            if full_key in blocked or lower_title in blocked or full_key in seen:
                continue

            seen.add(full_key)
            sec = int((item.get("trackTimeMillis", 0) or 0) // 1000)
            is_explicit = (item.get("trackExplicitness") or "").lower() == "explicit"
            label = f"Outside ({clean_mood})" if clean_mood else f"Outside ({item.get('primaryGenreName') or 'Vibe'})"

            discovered.append({
                "title": title,
                "artist": artist,
                "sec": sec,
                "explicit": is_explicit,
                "source": label,
                "is_outside": True,
            })
            if len(discovered) >= max_extra:
                return discovered

    return discovered


def get_ai_single_vibe_tracks(
    pl: dict,
    mood_query: str = "",
    count: int = 8,
    excluded: set[str] | None = None,
    roll: int = 0,
) -> list[dict]:
    api_key = os.environ.get("GEMINI_API_KEY")
    fallback = discover_outside_single_tracks(
        pl,
        mood_query=mood_query,
        max_extra=max(count * 3, 24),
        excluded=excluded,
        roll=roll,
    )

    if not api_key or genai is None or types is None:
        return fallback[:count]

    blocked = set(excluded or set())
    for t in pl.get("tracks", []):
        title_l = (t.get("title") or "").strip().lower()
        artist_l = (t.get("artist") or "").strip().lower()
        if title_l:
            blocked.add(f"{title_l}||{artist_l}")
            blocked.add(title_l)

    all_pl_tracks = [f"{t['title']} — {t['artist']}" for t in pl.get("tracks", [])]
    if roll and all_pl_tracks:
        shift = (roll * 7) % len(all_pl_tracks)
        sampled = (all_pl_tracks[shift:] + all_pl_tracks[:shift])[:16]
    else:
        sampled = all_pl_tracks[:16]

    avoid_sample = sorted(list(blocked))[:35]
    clean_mood = (mood_query or "matching mood").strip()

    prompt = f"""
You are a music curator mixing a playlist with a requested vibe/mood and bringing in FRESH outside songs.
This is regeneration round #{roll + 1} because the user wants DIFFERENT songs than previous rounds.

Playlist Title: "{pl.get('title', 'Playlist')}"
Sample tracks from the playlist: {sampled}
Requested Vibe / Mood to mix with this playlist: "{clean_mood}"
Do NOT repeat any of these already-used or excluded songs/keys: {avoid_sample}

Suggest {count + 4} fresh real songs outside the playlist that fit its sound and match "{clean_mood}".
"""

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema={
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "title": {"type": "STRING"},
                            "artist": {"type": "STRING"},
                        },
                        "required": ["title", "artist"],
                    },
                },
            ),
        )
        suggestions = json.loads(response.text or "[]")
    except Exception:
        return fallback[:count]

    results_out = []
    seen = set()
    for item in suggestions:
        title = (item.get("title") or "").strip()
        artist = (item.get("artist") or "").strip()
        if not title or not artist:
            continue
        key = f"{title.lower()}||{artist.lower()}"
        if key in blocked or title.lower() in blocked or key in seen:
            continue
        seen.add(key)
        sec, explicit = enrich_track_metadata(title, artist)
        results_out.append({
            "title": title,
            "artist": artist,
            "sec": sec,
            "explicit": explicit,
            "source": f"AI #{roll + 1}: {clean_mood[:24]}",
            "is_outside": True,
        })
        if len(results_out) >= count:
            break

    if len(results_out) < count:
        for fb in fallback:
            key = f"{fb['title'].lower()}||{fb['artist'].lower()}"
            if key not in seen and key not in blocked and fb["title"].lower() not in blocked:
                seen.add(key)
                results_out.append(fb)
                if len(results_out) >= count:
                    break

    return results_out


def discover_outside_vibe_tracks(
    pl_a: dict,
    pl_b: dict,
    vibe_note: str = "",
    max_extra: int = 36,
    excluded: set[str] | None = None,
    roll: int = 0,
) -> list[dict]:
    blocked = set(excluded or set())
    for pl in (pl_a, pl_b):
        for t in pl.get("tracks", []):
            title_l = (t.get("title") or "").strip().lower()
            artist_l = (t.get("artist") or "").strip().lower()
            if title_l:
                blocked.add(f"{title_l}||{artist_l}")
                blocked.add(title_l)

    top_a = extract_top_artists(pl_a.get("tracks", []), limit=4)
    top_b = extract_top_artists(pl_b.get("tracks", []), limit=4)

    queries = []
    if vibe_note.strip():
        queries.extend([
            vibe_note.strip(),
            f"{vibe_note.strip()} remix",
            f"{vibe_note.strip()} indie",
        ])
    for a in top_a:
        queries.append(f"{a} similar")
    for b in top_b:
        queries.append(f"{b} similar")
    queries.extend(["indie rock alternative", "moody alternative", "electronic crossover"])

    if queries and roll:
        shift = roll % len(queries)
        queries = queries[shift:] + queries[:shift]

    discovered = []
    seen_out = set()

    for q in queries[:7]:
        encoded = urllib.parse.quote(q)
        url = f"https://itunes.apple.com/search?term={encoded}&media=music&entity=song&limit=25"
        try:
            payload = fetch_json(url, timeout=10)
        except Exception:
            continue

        items = list(payload.get("results", []))
        if roll:
            random.Random(roll * 131 + len(q)).shuffle(items)

        for item in items:
            title = (item.get("trackName") or "").strip()
            artist = (item.get("artistName") or "").strip()
            if not title or not artist:
                continue

            lower_title = title.lower()
            if any(bad in lower_title for bad in ["karaoke", "tribute", "instrumental version", "8-bit"]):
                continue

            full_key = f"{lower_title}||{artist.lower()}"
            if full_key in blocked or lower_title in blocked or full_key in seen_out:
                continue

            seen_out.add(full_key)
            sec = int((item.get("trackTimeMillis", 0) or 0) // 1000)
            is_explicit = (item.get("trackExplicitness") or "").lower() == "explicit"

            discovered.append({
                "title": title,
                "artist": artist,
                "sec": sec,
                "explicit": is_explicit,
                "source": f"Outside Vibe #{roll + 1} ({item.get('primaryGenreName') or q})",
                "is_outside": True,
            })
            if len(discovered) >= max_extra:
                return discovered

    return discovered


def get_ai_cross_mix_tracks(
    pl_a: dict,
    pl_b: dict,
    vibe_note: str = "",
    count: int = 12,
    excluded: set[str] | None = None,
    roll: int = 0,
) -> list[dict]:
    api_key = os.environ.get("GEMINI_API_KEY")
    fallback_tracks = discover_outside_vibe_tracks(
        pl_a,
        pl_b,
        vibe_note=vibe_note,
        max_extra=max(count * 3, 28),
        excluded=excluded,
        roll=roll,
    )

    if not api_key or genai is None or types is None:
        return fallback_tracks[:count]

    blocked = set(excluded or set())
    for pl in (pl_a, pl_b):
        for t in pl.get("tracks", []):
            title_l = (t.get("title") or "").strip().lower()
            artist_l = (t.get("artist") or "").strip().lower()
            if title_l:
                blocked.add(f"{title_l}||{artist_l}")
                blocked.add(title_l)

    list_a = [f"{t['title']} — {t['artist']}" for t in pl_a.get("tracks", [])]
    list_b = [f"{t['title']} — {t['artist']}" for t in pl_b.get("tracks", [])]
    shift_a = (roll * 5) % len(list_a) if list_a else 0
    shift_b = (roll * 5) % len(list_b) if list_b else 0
    sample_a = (list_a[shift_a:] + list_a[:shift_a])[:15]
    sample_b = (list_b[shift_b:] + list_b[:shift_b])[:15]
    avoid_sample = sorted(list(blocked))[:35]

    prompt = f"""
You are a music curator building a cross-mixed playlist that blends two distinct vibes into one cohesive mood.
This is regeneration round #{roll + 1}: give DIFFERENT outside songs than previous rounds.

Playlist A: "{pl_a.get('title', 'Playlist A')}"
Sample tracks from A: {sample_a}

Playlist B: "{pl_b.get('title', 'Playlist B')}"
Sample tracks from B: {sample_b}

Extra vibe guidance from user: "{vibe_note or 'None'}"
Do NOT include any of these already-used or excluded songs/keys: {avoid_sample}
Return {count + 4} fresh cross-mixed songs outside both playlists.
"""

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema={
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "title": {"type": "STRING"},
                            "artist": {"type": "STRING"},
                            "vibe_reason": {"type": "STRING"},
                        },
                        "required": ["title", "artist"],
                    },
                },
            ),
        )
        suggestions = json.loads(response.text or "[]")
    except Exception:
        return fallback_tracks[:count]

    enriched = []
    seen = set()
    for item in suggestions:
        title = (item.get("title") or "").strip()
        artist = (item.get("artist") or "").strip()
        if not title or not artist:
            continue
        key = f"{title.lower()}||{artist.lower()}"
        if key in blocked or title.lower() in blocked or key in seen:
            continue
        seen.add(key)
        sec, explicit = enrich_track_metadata(title, artist)
        reason = (item.get("vibe_reason") or "AI Cross-Vibe").strip()
        enriched.append({
            "title": title,
            "artist": artist,
            "sec": sec,
            "explicit": explicit,
            "source": f"AI #{roll + 1}: {reason[:30]}",
            "is_outside": True,
        })
        if len(enriched) >= count:
            break

    if len(enriched) < count:
        for fb in fallback_tracks:
            key = f"{fb['title'].lower()}||{fb['artist'].lower()}"
            if key not in seen and key not in blocked and fb["title"].lower() not in blocked:
                seen.add(key)
                enriched.append(fb)
                if len(enriched) >= count:
                    break

    return enriched


def spotify_api_request(method: str, path: str, access_token: str, body: dict | None = None) -> dict:
    url = f"https://api.spotify.com/v1{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Spotify API {e.code} on {path}: {detail or e.reason}")


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/login")
def login():
    if not CLIENT_ID or not CLIENT_SECRET:
        return "Missing SPOTIPY_CLIENT_ID or SPOTIPY_CLIENT_SECRET environment variables.", 500
    return redirect(get_oauth().get_authorize_url())


@app.route("/callback")
def callback():
    code = request.args.get("code")
    if code:
        token_info = get_oauth().get_access_token(code, as_dict=True)
        session["token_info"] = token_info
    return redirect(url_for("home"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


@app.route("/api/status")
def api_status():
    sp = get_user_spotify()
    if not sp:
        return jsonify({"logged_in": False})
    try:
        me = sp.current_user()
        return jsonify({
            "logged_in": True,
            "user_name": me.get("display_name") or me.get("id") or "Spotify User",
        })
    except Exception:
        session.pop("token_info", None)
        return jsonify({"logged_in": False})


@app.route("/api/analyze", methods=["POST"])
def analyze():
    data = request.get_json() or {}
    playlist_id = extract_playlist_id(data.get("url", ""))
    if not playlist_id:
        return jsonify({"error": "Please paste a valid Spotify playlist link."}), 400

    try:
        return jsonify(fetch_playlist_data(playlist_id))
    except Exception as e:
        return jsonify({"error": f"Could not fetch playlist: {e}"}), 500


@app.route("/api/single-vibe-mix", methods=["POST"])
def single_vibe_mix():
    data = request.get_json() or {}
    playlist_id = extract_playlist_id(data.get("url", ""))
    mood_query = (data.get("mood") or "").strip()
    limit = max(4, min(30, int(data.get("limit", 12) or 12)))
    roll = max(0, int(data.get("roll", 0) or 0))
    excluded = build_excluded_set(data.get("exclude_tracks") or [])

    if not playlist_id:
        return jsonify({"error": "Please paste a valid Spotify playlist link."}), 400

    try:
        pl = fetch_playlist_data(playlist_id)
        outside_count = max(3, limit // 2)
        inside_count = max(1, limit - outside_count)

        outside_tracks = get_ai_single_vibe_tracks(
            pl,
            mood_query=mood_query,
            count=outside_count,
            excluded=excluded,
            roll=roll,
        )

        pool = list(pl.get("tracks", []))
        if mood_query:
            q_low = mood_query.lower()
            matched = [
                t for t in pool
                if q_low in (t.get("title") or "").lower() or q_low in (t.get("artist") or "").lower()
            ]
            if matched:
                pool = matched

        fresh_pool = [
            t for t in pool
            if f"{(t.get('title') or '').lower()}||{(t.get('artist') or '').lower()}" not in excluded
            and (t.get("title") or "").lower() not in excluded
        ] or pool

        inside_picks = []
        if fresh_pool:
            offset = (roll * 3) % len(fresh_pool)
            rotated = fresh_pool[offset:] + fresh_pool[:offset]
            step = len(rotated) / min(inside_count, len(rotated))
            for i in range(min(inside_count, len(rotated))):
                item = dict(rotated[int(i * step)])
                item["source"] = f"Playlist ({pl['title']})"
                inside_picks.append(item)

        blended = []
        seen = set()
        max_len = max(len(inside_picks), len(outside_tracks))
        for i in range(max_len):
            for bucket in (inside_picks, outside_tracks):
                if i < len(bucket) and len(blended) < limit:
                    t = bucket[i]
                    key = f"{t['title'].lower()}||{t['artist'].lower()}"
                    if key not in seen:
                        seen.add(key)
                        blended.append(t)

        return jsonify({
            "playlist_title": pl.get("title"),
            "mood": mood_query,
            "tracks": blended,
            "outside_count": sum(1 for t in blended if t.get("is_outside")),
        })
    except Exception as e:
        return jsonify({"error": f"Could not generate mood mix: {e}"}), 500


@app.route("/api/compare", methods=["POST"])
def compare():
    data = request.get_json() or {}
    id_a = extract_playlist_id(data.get("url_a", ""))
    id_b = extract_playlist_id(data.get("url_b", ""))
    if not id_a or not id_b:
        return jsonify({"error": "Please paste two valid Spotify playlist links to compare."}), 400

    try:
        pl_a = fetch_playlist_data(id_a)
        pl_b = fetch_playlist_data(id_b)
        return jsonify({"playlist_a": pl_a, "playlist_b": pl_b})
    except Exception as e:
        return jsonify({"error": f"Could not compare playlists: {e}"}), 500


@app.route("/api/blend", methods=["POST"])
def blend():
    data = request.get_json() or {}
    id_a = extract_playlist_id(data.get("url_a", ""))
    id_b = extract_playlist_id(data.get("url_b", ""))
    vibe_note = (data.get("vibe_note") or "").strip()
    count = max(6, min(28, int(data.get("count", 12) or 12)))
    roll = max(0, int(data.get("roll", 0) or 0))
    excluded = build_excluded_set(data.get("exclude_tracks") or [])

    if not id_a or not id_b:
        return jsonify({"error": "Please paste two valid Spotify playlist links first."}), 400

    try:
        pl_a = fetch_playlist_data(id_a)
        pl_b = fetch_playlist_data(id_b)
        extra_tracks = discover_outside_vibe_tracks(
            pl_a,
            pl_b,
            vibe_note=vibe_note,
            max_extra=36,
            excluded=excluded,
            roll=roll,
        )
        ai_tracks = get_ai_cross_mix_tracks(
            pl_a,
            pl_b,
            vibe_note=vibe_note,
            count=count,
            excluded=excluded,
            roll=roll,
        )

        return jsonify({
            "playlist_a": pl_a,
            "playlist_b": pl_b,
            "extra_tracks": extra_tracks,
            "ai_tracks": ai_tracks,
        })
    except Exception as e:
        return jsonify({"error": f"Could not build vibe mix: {e}"}), 500


@app.route("/api/save-playlist", methods=["POST"])
def save_playlist():
    access_token = get_valid_access_token()
    if not access_token:
        return jsonify({"error": "Click 'Connect Spotify' first to log into your Spotify account."}), 401

    sp = spotipy.Spotify(auth=access_token)
    data = request.get_json() or {}
    name = (data.get("name") or "Statify Mix").strip()[:100] or "Statify Mix"
    tracks = data.get("tracks") or []
    if not tracks:
        return jsonify({"error": "Generate a mix first before saving to Spotify."}), 400

    try:
        uris = []
        seen_uris = set()
        for t in tracks[:100]:
            title = (t.get("title") or "").strip()
            artist = (t.get("artist") or "").split(",")[0].strip()
            if not title:
                continue
            q = f"track:{title} artist:{artist}" if artist else f"track:{title}"
            res = sp.search(q=q, type="track", limit=1)
            items = res.get("tracks", {}).get("items", [])
            if not items and artist:
                res = sp.search(q=f"{title} {artist}", type="track", limit=1)
                items = res.get("tracks", {}).get("items", [])
            if items:
                uri = items[0].get("uri")
                if uri and uri not in seen_uris:
                    seen_uris.add(uri)
                    uris.append(uri)

        if not uris:
            return jsonify({"error": "Could not match those tracks on Spotify to add to a playlist."}), 400

        created = spotify_api_request(
            "POST",
            "/me/playlists",
            access_token,
            body={
                "name": name,
                "public": False,
                "description": "Created with Statify",
            },
        )
        playlist_id = created.get("id")
        if not playlist_id:
            raise RuntimeError("Spotify did not return a playlist ID.")

        for i in range(0, len(uris), 100):
            spotify_api_request(
                "POST",
                f"/playlists/{playlist_id}/items",
                access_token,
                body={"uris": uris[i:i + 100]},
            )

        return jsonify({
            "ok": True,
            "playlist_name": created.get("name", name),
            "playlist_url": created.get("external_urls", {}).get("spotify"),
            "added_count": len(uris),
            "requested_count": len(tracks),
        })
    except Exception as e:
        return jsonify({"error": f"Failed to save playlist to Spotify: {e}"}), 500


if __name__ == "__main__":
    app.run(debug=True)
