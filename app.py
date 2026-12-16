import os
import re
from flask import Flask, render_template, request, jsonify
import spotipy
from spotipy.oauth2 import SpotifyClientCredentials

app = Flask(__name__)

CLIENT_ID = os.environ.get("b6305e3f81c5498eaa7312056b90bb5d")
CLIENT_SECRET = os.environ.get("cb735eb677e44e028aa172b0179d8cc9")


def extract_playlist_id(raw_url: str):
    match = re.search(r"playlist/([a-zA-Z0-9]+)", raw_url.strip())
    return match.group(1) if match else None


def fetch_playlist_data(playlist_id: str) -> dict:
    if not CLIENT_ID or not CLIENT_SECRET:
        raise RuntimeError("Missing SPOTIPY_CLIENT_ID or SPOTIPY_CLIENT_SECRET on server.")

    auth_manager = SpotifyClientCredentials(
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
    )
    sp = spotipy.Spotify(auth_manager=auth_manager)

    meta = sp.playlist(playlist_id, fields="name,owner.display_name,followers.total")
    tracks = []
    offset = 0

    while True:
        batch = sp.playlist_items(
            playlist_id,
            offset=offset,
            limit=100,
            fields="items(track(name,duration_ms,explicit,artists(name))),next",
        )
        for item in batch["items"]:
            t = item.get("track")
            if not t or not t.get("name"):
                continue
            tracks.append({
                "title": t["name"],
                "artist": ", ".join(a["name"] for a in t.get("artists", [])),
                "sec": t.get("duration_ms", 0) // 1000,
                "explicit": bool(t.get("explicit", False)),
            })
        if not batch.get("next"):
            break
        offset += 100

    return {
        "id": playlist_id,
        "title": meta["name"],
        "owner": meta["owner"]["display_name"],
        "followers": meta["followers"]["total"],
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
