import json
import os
import re
import urllib.request
from flask import Flask, render_template, request, jsonify
import spotipy
from spotipy.oauth2 import SpotifyClientCredentials

app = Flask(__name__)

CLIENT_ID = os.environ.get("SPOTIPY_CLIENT_ID")
CLIENT_SECRET = os.environ.get("SPOTIPY_CLIENT_SECRET")


def extract_playlist_id(raw_url: str):
    match = re.search(r"playlist/([a-zA-Z0-9]+)", raw_url.strip())
    return match.group(1) if match else None


def get_owner_profile_followers(playlist_id: str) -> int:
    if not CLIENT_ID or not CLIENT_SECRET:
        return 0
    try:
        auth_manager = SpotifyClientCredentials(
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
        )
        sp = spotipy.Spotify(auth_manager=auth_manager)
        meta = sp.playlist(playlist_id, fields="owner.id")
        owner_id = meta.get("owner", {}).get("id")
        if not owner_id:
            return 0

        profile_url = f"https://open.spotify.com/user/{owner_id}"
        req = urllib.request.Request(
            profile_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            html = resp.read().decode("utf-8", errors="ignore")

        patterns = [
            r'<meta[^>]+name=["\']description["\'][^>]+content=["\'][^"\']*?([\d,]+)\s+Followers?',
            r'"followers"\s*:\s*\{\s*[^}]*"total"\s*:\s*(\d+)',
            r'"followersCount"\s*:\s*(\d+)',
            r"([\d,]+)\s+Followers?",
        ]
        for pat in patterns:
            m = re.search(pat, html, re.IGNORECASE)
            if m:
                return int(m.group(1).replace(",", ""))
        return 0
    except Exception:
        return 0


def fetch_playlist_data(playlist_id: str) -> dict:
    embed_url = f"https://open.spotify.com/embed/playlist/{playlist_id}"
    req = urllib.request.Request(
        embed_url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            )
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        html = resp.read().decode("utf-8", errors="ignore")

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
            "sec": item.get("duration", 0) // 1000,
            "explicit": bool(item.get("isExplicit", False)),
        })

    return {
        "id": playlist_id,
        "title": entity.get("name") or entity.get("title") or "Untitled Playlist",
        "owner": entity.get("subtitle") or "Spotify User",
        "followers": get_owner_profile_followers(playlist_id),
        "tracks": tracks,
    }


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/api/analyze", methods=["POST"])
def analyze():
    data = request.get_json() or {}
    playlist_id = extract_playlist_id(data.get("url", ""))
    if not playlist_id:
        return jsonify({"error": "Please paste a valid Spotify playlist link."}), 400

    try:
        playlist = fetch_playlist_data(playlist_id)
        return jsonify(playlist)
    except Exception as e:
        return jsonify({"error": f"Could not fetch playlist: {e}"}), 500


if __name__ == "__main__":
    app.run(debug=True)
