import hashlib
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import db

SONG = {"id": "s1", "title": "Strobe", "artist": "deadmau5", "album": "For Lack", "albumId": "al1", "duration": 600,
        "bitRate": 320, "suffix": "flac", "coverArt": "al1", "path": "deadmau5/For Lack/01 Strobe.flac", "track": 1,
        "comment": "Tracklist :\n1. A - B\n2. C - D"}
AUDIO = bytes(range(256)) * 40  # 10 240 octets


class Fake(BaseHTTPRequestHandler):
    """Serveur Subsonic minimal : vérifie le jeton (md5 du mot de passe et du sel), répond en JSON."""
    calls = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        method = url.path.rsplit("/", 1)[-1]
        Fake.calls.append((method, q))
        if q.get("t") != hashlib.md5(("secret" + q.get("s", "")).encode()).hexdigest():
            return self._json({"status": "failed", "error": {"code": 40, "message": "Wrong username or password"}})
        if method == "stream":
            if q["id"] != "s1":
                return self._json({"status": "failed", "error": {"code": 70, "message": "not found"}})
            body, status, extra = AUDIO, 200, {}
            if rng := self.headers.get("Range"):
                start = int(rng.split("=")[1].split("-")[0])
                body, status = AUDIO[start:], 206
                extra = {"Content-Range": f"bytes {start}-{len(AUDIO) - 1}/{len(AUDIO)}"}
            self.send_response(status)
            self.send_header("Content-Type", "audio/flac" if "format" not in q else "audio/mpeg")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            return self.wfile.write(body)
        if method == "getCoverArt":
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.end_headers()
            return self.wfile.write(b"\xff\xd8jpeg")
        data = {"ping": {}, "getAlbumList2": {"albumList2": {"album": [{"id": "al1", "name": "For Lack", "artist": "deadmau5",
                                                                        "coverArt": "al1", "songCount": 1, "year": 2008}]}},
                "getAlbum": {"album": {"name": "For Lack", "artist": "deadmau5", "song": [SONG]}},
                "getArtists": {"artists": {"index": [{"artist": [{"id": "ar1", "name": "deadmau5", "albumCount": 1}]}]}},
                "search3": {"searchResult3": {"song": [SONG]}},
                "getAlbumInfo2": {"albumInfo": {"notes": "<p>Un <b>grand</b> album</p>"}},
                "getRandomSongs": {"randomSongs": {"song": [SONG]}},
                "getArtist": {"artist": {"name": "deadmau5", "album": [{"id": "al1", "name": "For Lack", "year": 2008}]}},
                "scrobble": {}, "getSong": {"song": SONG}}[method]
        if method == "search3" and q.get("songCount") == "0":
            data = {"searchResult3": {"artist": [{"id": "ar1", "name": "deadmau5", "albumCount": 1}, {"id": "ar9", "name": "deadmau5 & Kaskade"}]}}
        if method == "getArtists":
            data["artists"]["index"].append({"artist": [{"id": "a1", "name": "Tiësto", "albumCount": 3}, {"id": "a2", "name": "Tiesto", "albumCount": 12},
                                                        {"id": "a3", "name": "R\u200böyksopp", "albumCount": 9}, {"id": "a4", "name": "Röyksopp", "albumCount": 1}]})
        self._json({"status": "ok", **data})

    def _json(self, data):
        body = json.dumps({"subsonic-response": {"version": "1.16.1", **data}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def navidrome(settings):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    settings.navidrome_url = f"http://127.0.0.1:{srv.server_port}"
    settings.navidrome_user, settings.navidrome_password = "kix", "secret"
    yield srv
    srv.shutdown()


def test_navidrome_absent_hides_the_tab(user_client):
    assert user_client.get("/api/navidrome/status").json() == {"enabled": False}
    assert user_client.get("/api/navidrome/albums").status_code == 404


def test_navidrome_browse_search_stream_and_cast(navidrome, settings, user_client, client):
    assert user_client.get("/api/navidrome/status").json() == {"enabled": True, "ok": True}
    assert user_client.get("/api/navidrome/albums").json()[0]["cover"] == "/api/navidrome/cover/al1"
    assert user_client.get("/api/navidrome/artists").json()[0] == {"id": "ar1", "name": "deadmau5", "albums": 1}
    album = user_client.get("/api/navidrome/album/al1").json()
    assert album["notes"] == "Un grand album" and album["tracks"][0]["comment"].startswith("Tracklist")  # HTML retiré
    t = album["tracks"][0]
    assert (t["id"], t["nd"], t["title"], t["release_name"], t["bitrate"], t["suffix"]) == ("nd:s1", "s1", "Strobe", "For Lack", 320000, "flac")
    assert user_client.get("/api/navidrome/search", params={"q": "strobe"}).json()["tracks"][0]["id"] == "nd:s1"
    # morceaux à l'unité : les listes et la page d'un artiste se montrent en pistes
    assert [t["id"] for t in user_client.get("/api/navidrome/tracks").json()] == ["nd:s1"]
    assert [t["id"] for t in user_client.get("/api/navidrome/tracks", params={"type": "random"}).json()] == ["nd:s1"]
    assert [t["title"] for t in user_client.get("/api/navidrome/artist/ar1").json()["tracks"]] == ["Strobe"]
    # le son passe par Mp3 Scene, déplacement compris ; le mot de passe ne sort jamais vers le navigateur
    r = user_client.get("/api/navidrome/stream/s1", params={"original": 1})
    assert r.status_code == 200 and r.content == AUDIO and r.headers["content-type"] == "audio/flac"
    r = user_client.get("/api/navidrome/stream/s1", params={"original": 1}, headers={"Range": "bytes=10000-"})
    assert r.status_code == 206 and r.content == AUDIO[10000:] and r.headers["content-range"] == "bytes 10000-10239/10240"
    assert user_client.get("/api/navidrome/stream/s1").headers["content-type"] == "audio/mpeg"  # sans original : MP3
    # économie de données : taille calculée, et un déplacement devient un instant demandé à Navidrome
    light = lambda rng: user_client.get("/api/navidrome/stream/s1", params={"kbps": 128}, headers={"Range": rng})
    total = SONG["duration"] * 16000
    r = light("bytes=0-1")
    assert (r.status_code, len(r.content), r.headers["content-range"]) == (206, 2, f"bytes 0-1/{total}")
    r = light("bytes=160100-160199")
    assert r.content == AUDIO[100:200] and (Fake.calls[-1][1]["timeOffset"], Fake.calls[-1][1]["maxBitRate"]) == ("10", "128")
    assert Fake.calls[-1][1].get("format") == "mp3" and all("secret" not in json.dumps(q) for _, q in Fake.calls)
    assert user_client.get("/api/navidrome/stream/zz").status_code == 404
    assert user_client.get("/api/navidrome/stream/..%2F..").status_code == 404
    assert user_client.get("/api/navidrome/cover/al1").content == b"\xff\xd8jpeg"
    assert client.get("/api/navidrome/albums").status_code == 401  # sans session : rien
    # Chromecast : URL signée vers /cast/nd/…, lisible sans session
    url = user_client.post("/api/cast/urls", json={"nd_ids": ["s1"]}, headers={"X-CSRF": "1"}).json()["urls"]["nd:s1"]
    path = url.removeprefix(settings.public_url)
    r = client.get(path)
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"
    assert client.get(path.replace("sig=", "sig=0")).status_code == 403
    assert client.get(path.replace("?", "/cover?")).content == b"\xff\xd8jpeg"


def test_navidrome_wrong_password_is_a_clear_error(navidrome, settings, user_client):
    settings.navidrome_password = "faux"
    s = user_client.get("/api/navidrome/status").json()
    assert s["ok"] is False and "Wrong username or password" in s["error"]
    assert user_client.get("/api/navidrome/albums").status_code == 502


def test_share_a_navidrome_track(navidrome, user_client, admin_client, client):
    url = user_client.post("/api/share", json={"kind": "navidrome", "nd": "s1"}).json()["url"]
    token = url.rsplit("/", 1)[-1]
    assert 'content="deadmau5 - Strobe"' in client.get(f"/s/{token}").text  # aperçu WhatsApp : nom du morceau
    assert client.get(f"/s/{token}/info").json() == {"name": "deadmau5 - Strobe",
                                                     "tracks": [{"id": "s1", "title": "Strobe", "artist": "deadmau5", "duration": 600}]}
    r = client.get(f"/s/{token}/track/s1")
    assert r.status_code == 200 and r.content == AUDIO and r.headers["content-type"] == "audio/flac"  # FLAC lu tel quel
    assert client.get(f"/s/{token}/track/s2").status_code == 404 and client.get(f"/s/{token}/track/1").status_code == 404
    assert client.get(f"/s/{token}/cover").content == b"\xff\xd8jpeg"
    mine = user_client.get("/api/shares").json()
    assert [(s["kind"], s["name"], s["opens"]) for s in mine] == [("navidrome", "deadmau5 - Strobe", 1)]
    assert user_client.post("/api/share", json={"kind": "navidrome", "nd": "../x"}).status_code == 422
    assert user_client.post("/api/share", json={"kind": "navidrome"}).status_code == 422
    assert user_client.delete(f"/api/shares/{mine[0]['id']}").status_code == 204
    assert client.get(f"/s/{token}/track/s1").status_code == 404


def test_navidrome_share_needs_navidrome(user_client):
    assert user_client.post("/api/share", json={"kind": "navidrome", "nd": "s1"}).status_code == 404


def test_navidrome_plays_count_in_history_stats_and_navidrome(navidrome, settings, user_client, admin_client):
    Fake.calls.clear()
    h = {"X-CSRF": "1"}
    assert user_client.post("/api/navidrome/history/s1", headers=h).status_code == 204
    item = user_client.get("/api/history").json()["items"][0]
    assert (item["id"], item["nd"], item["title"], item["release_name"]) == ("nd:s1", "s1", "Strobe", "For Lack") and item["played_at"]
    conn = db.connect(settings.data_dir)
    conn.execute("UPDATE nd_plays SET played_at=played_at-1000")
    conn.commit()
    sent = lambda: [q["submission"] for m, q in Fake.calls if m == "scrobble"]
    for seconds, want in ((100, ["false"]), (250, ["false", "true"]), (280, ["false", "true"])):  # comptée une fois, après 4 min
        assert user_client.put("/api/navidrome/history/s1", json={"seconds": seconds}, headers=h).status_code == 204
        assert sent() == want
    s = user_client.get("/api/stats").json()
    assert (s["plays"], s["duration"]) == (1, 280) and s["tracks"][0]["id"] == "nd:s1" and s["tracks"][0]["plays"] == 1
    assert s["artists"] == [{"name": "deadmau5", "plays": 1}]
    u = admin_client.get("/api/admin/usage").json()
    assert (u["plays"], u["distinct_tracks"], u["releases"]) == (1, 1, []) and u["tracks"][0]["song"]["nd"] == "s1"
    assert admin_client.get("/api/admin/activity").text.count("deadmau5 - Strobe") == 1
    assert user_client.delete("/api/history", headers=h).status_code == 204 and user_client.get("/api/history").json()["items"] == []


def test_navidrome_artist_tracks_and_duplicates(navidrome, user_client, admin_client):
    r = user_client.get("/api/navidrome/by-artist", params={"name": "Deadmau5"}).json()
    assert r["artists"] == [{"id": "ar1", "name": "deadmau5"}] and [t["id"] for t in r["tracks"]] == ["nd:s1"]
    assert user_client.get("/api/navidrome/by-artist", params={"name": "Inconnu"}).json() == {"artists": [], "tracks": []}
    assert user_client.get("/api/navidrome/duplicates").status_code == 403
    d = admin_client.get("/api/navidrome/duplicates").json()
    assert [[x["name"] for x in g["names"]] for g in d] == [["Tiesto", "Tiësto"], ["Röyksopp", "R\u200böyksopp"]] and d[1]["names"][1]["odd"]
    assert admin_client.delete("/api/navidrome/duplicates", params={"key": "tiesto"}, headers={"X-CSRF": "1"}).status_code == 204
    assert len(admin_client.get("/api/navidrome/duplicates").json()) == 1


def test_navidrome_song_has_genre_and_added_date():
    from app import navidrome
    s = navidrome._song({"id": "a", "title": "Alright", "genres": [{"name": "House"}], "created": "2026-07-12T11:52:45.307Z"})
    assert s["genre"] == "House" and s["added"] == 1783857165.307
    assert navidrome._song({"id": "b", "genre": "Techno", "created": "bad"})["genre"] == "Techno"
    assert navidrome._song({"id": "b"})["added"] is None
