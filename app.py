import json
import re
import urllib.parse
import urllib.request
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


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


if __name__ == "__main__":
    app.run(debug=True)
