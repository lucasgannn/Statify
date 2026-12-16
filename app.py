import json
import os
import re
import urllib.parse
import urllib.request
from flask import Flask, render_template, request, jsonify, session, redirect, url_for
import spotipy
from spotipy.oauth2 import SpotifyOAuth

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


def get_user_spotify():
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
    return spotipy.Spotify(auth=token_info["access_token"])


def extract_playlist_id(raw_url: str):
    match = re.search(r"playlist/([a-zA-Z0-9]+)", (raw_url or "").strip())
    return match.group(1) if match else None


def fetch_html(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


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


def discover_extra_tracks(seed_terms: list[str], exclude_ids: set[str], max_extra: int = 25) -> list[dict]:
    extra_tracks = []
    seen_keys = set()

    for term in seed_terms[:3]:
        clean_term = term.strip()
        if not clean_term:
            continue
        try:
            search_url = f"https://open.spotify.com/search/{urllib.parse.quote(clean_term)}/playlists"
            html = fetch_html(search_url, timeout=10)
            found_ids = re.findall(r"/playlist/([a-zA-Z0-9]{22})", html)
            for pid in found_ids:
                if pid in exclude_ids:
                    continue
                exclude_ids.add(pid)
                try:
                    pl = fetch_playlist_data(pid)
                    for t in pl.get("tracks", [])[:12]:
                        key = f"{t['title'].lower()}||{t['artist'].lower()}"
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        t_copy = dict(t)
                        t_copy["source"] = f"Discover ({pl['title']})"
                        extra_tracks.append(t_copy)
                        if len(extra_tracks) >= max_extra:
                            return extra_tracks
                except Exception:
                    continue
        except Exception:
            continue

    return extra_tracks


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

    if not id_a or not id_b:
        return jsonify({"error": "Please paste two valid Spotify playlist links first."}), 400

    try:
        pl_a = fetch_playlist_data(id_a)
        pl_b = fetch_playlist_data(id_b)

        seed_terms = []
        if vibe_note:
            seed_terms.append(vibe_note)
        seed_terms.append(f"{pl_a['title']} {pl_b['title']}")
        for pl in (pl_a, pl_b):
            if pl["tracks"]:
                first_artist = pl["tracks"][0]["artist"].split(",")[0].strip()
                if first_artist:
                    seed_terms.append(first_artist)

        extra_tracks = discover_extra_tracks(seed_terms, {id_a, id_b}, max_extra=24)
        return jsonify({
            "playlist_a": pl_a,
            "playlist_b": pl_b,
            "extra_tracks": extra_tracks,
        })
    except Exception as e:
        return jsonify({"error": f"Could not build vibe mix: {e}"}), 500


@app.route("/api/save-playlist", methods=["POST"])
def save_playlist():
    sp = get_user_spotify()
    if not sp:
        return jsonify({"error": "Click 'Connect Spotify' first to log into your Spotify account."}), 401

    data = request.get_json() or {}
    name = (data.get("name") or "Statify Mix").strip()[:100] or "Statify Mix"
    tracks = data.get("tracks") or []
    if not tracks:
        return jsonify({"error": "Generate a mix first before saving to Spotify."}), 400

    try:
        me = sp.current_user()
        user_id = me["id"]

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

        created = sp.user_playlist_create(
            user=user_id,
            name=name,
            public=False,
            description="Created with Statify",
        )
        playlist_id = created["id"]

        for i in range(0, len(uris), 100):
            sp.playlist_add_items(playlist_id, uris[i:i + 100])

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
