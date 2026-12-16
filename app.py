import json
import re
import urllib.request
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)


def extract_playlist_id(raw_url: str):
    match = re.search(r"playlist/([a-zA-Z0-9]+)", (raw_url or "").strip())
    return match.group(1) if match else None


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


if __name__ == "__main__":
    app.run(debug=True)
