import time
import pytest
from app import db
from fastapi import HTTPException

from app.security import safe_path

A = "A-Trak--Ibanez-(SP983)-WEB-2015-WUS"


def test_list_sorted_and_paginated(user_client, library):
    r = user_client.get("/api/releases?limit=2").json()
    assert len(r["items"]) == 2 and r["has_more"] is True
    assert user_client.get("/api/releases?limit=5000").status_code == 200   # plafonné, pas d'erreur
    assert {"id", "name", "path", "category", "added_at", "size", "track_count", "has_nfo", "artist", "title",
            "source", "year", "grp", "genre", "duration", "favorite"} <= r["items"][0].keys()
    keys = [(x["added_at"], x["id"]) for x in user_client.get("/api/releases").json()["items"]]
    assert keys == sorted(keys, reverse=True)
    assert user_client.get("/api/releases?offset=2&limit=2").json()["has_more"] is False


@pytest.mark.parametrize("qs", ["offset=-1", "limit=0", "limit=-3", "limit=abc", "offset=x", "year=abc"])
def test_bad_paging_is_422(user_client, library, qs):
    assert user_client.get(f"/api/releases?{qs}").status_code == 422


def test_filters(user_client, library):
    f = user_client.get("/api/filters").json()
    assert f["categories"] == ["Singles", "Albums"] and "House" in f["genres"] and f["years"] == [2017, 2015, 2003]
    assert [x["name"] for x in user_client.get("/api/releases?genre=House&year=2015").json()["items"]] == [A]
    assert [x["name"] for x in user_client.get("/api/releases?category=Albums").json()["items"]] == ["VA-Big_Mix-2CD-2003-GRP"]


def test_groups(user_client, library):
    g = user_client.get("/api/groups").json()
    assert sorted(x["name"] for x in g) == ["GRP", "PWT", "WUS"] and all(x["releases"] == 1 and x["size"] > 0 for x in g)
    assert [x["name"] for x in user_client.get("/api/groups?genre=House&year=2015").json()] == ["WUS"]
    assert user_client.get("/api/groups?name=WUS&year=2017").json() == []
    assert [x["name"] for x in user_client.get("/api/releases?grp=WUS").json()["items"]] == [A]
    assert {"A-Trak", "Bicep"} <= {x["name"] for x in user_client.get("/api/groups?by=artist").json()}
    assert {x["name"] for x in user_client.get("/api/groups?by=genre").json()} == {"House", "Techno"}
    assert [x["name"] for x in user_client.get("/api/releases?artist=A-Trak").json()["items"]] == [A]
    assert user_client.get("/api/groups?by=password_hash").status_code == 422


def test_search_tracks(user_client, library):
    find = lambda q: [t["title"] for t in user_client.get("/api/tracks", params={"q": q}).json()["items"]]
    assert find("ibanez") == ["Ibanez", "Ibanez Dub"] and find("trak dub") == ["Ibanez Dub"] and find("glu") == ["Glue"]
    assert find("") == [] and find("%") == [] and find("_") == [] and find("zzz") == []
    # mot du nom de la release seulement (le DJ d'un mix), seul ou avec un mot des tags
    assert find("big_mix") == find("big mix") == ["One", "Two"] and find("big two") == ["Two"]


def test_playlists(user_client, admin_client, library):
    ids = [t["id"] for t in user_client.get("/api/tracks", params={"q": "ibanez"}).json()["items"]]
    rid = user_client.get("/api/releases?grp=PWT").json()["items"][0]["id"]
    pid = user_client.post("/api/playlists", json={"name": " Soir "}).json()["id"]
    assert user_client.post("/api/playlists", json={"name": "  "}).status_code == 422
    add = lambda body: user_client.post(f"/api/playlists/{pid}/tracks", json=body).status_code
    assert add({"track_ids": [ids[1], 99999]}) == 204 and add({"track_ids": ids}) == 204 and add({"release_id": rid}) == 204
    p = user_client.get(f"/api/playlists/{pid}").json()
    assert p["name"] == "Soir" and [t["title"] for t in p["items"]] == ["Ibanez Dub", "Ibanez", "Glue"]
    assert user_client.get("/api/playlists").json()[0]["tracks"] == 3
    # privées : un autre utilisateur ne les voit pas et ne peut rien y faire
    assert admin_client.get("/api/playlists").json() == [] and admin_client.get(f"/api/playlists/{pid}").status_code == 404
    assert admin_client.post(f"/api/playlists/{pid}/tracks", json={"track_ids": ids}).status_code == 404
    assert admin_client.delete(f"/api/playlists/{pid}").status_code == 204 and len(user_client.get("/api/playlists").json()) == 1
    assert user_client.delete(f"/api/playlists/{pid}/tracks/{ids[0]}").status_code == 204
    assert user_client.put(f"/api/playlists/{pid}", json={"name": "Nuit"}).status_code == 204
    assert [t["title"] for t in user_client.get(f"/api/playlists/{pid}").json()["items"]] == ["Ibanez Dub", "Glue"]
    assert user_client.get("/api/playlists").json()[0]["name"] == "Nuit"
    assert user_client.delete(f"/api/playlists/{pid}").status_code == 204 and user_client.get("/api/playlists").json() == []


def test_player_state(user_client, admin_client, library):
    assert user_client.get("/api/player-state").json() == {"state": None, "updated_at": 0}
    at = user_client.put("/api/player-state", json={"queue": {"tracks": [{"id": 1}], "index": 0}, "position": 12}).json()["updated_at"]
    got = user_client.get("/api/player-state").json()
    assert got["updated_at"] == at > 0 and got["state"]["position"] == 12
    assert user_client.put("/api/player-state", json={"position": 3}).json()["updated_at"] >= at
    assert user_client.get("/api/player-state").json()["state"] == {"position": 3}
    assert admin_client.get("/api/player-state").json()["state"] is None   # un état par utilisateur
    assert user_client.put("/api/player-state", json={"x": "a" * 600_000}).status_code == 413
    assert user_client.put("/api/player-state", json=[1]).status_code == 422


def test_mix_and_new_count(user_client, library):
    ids = lambda qs="": sorted(t["title"] for t in user_client.get("/api/mix" + qs).json()["items"])
    assert ids() == ["Glue", "Ibanez", "Ibanez Dub", "One", "Two"]
    assert ids("?grp=WUS") == ["Ibanez", "Ibanez Dub"] and ids("?genre=Techno&limit=5") == ["Glue"] and ids("?year=1990") == []
    assert user_client.get("/api/new-count?since=0").json() == {"count": 3}
    assert user_client.get("/api/new-count?since=99999999999").json() == {"count": 0}
    assert user_client.get("/api/new-count").status_code == 422


def test_playlist_move(user_client, library):
    rid = user_client.get("/api/releases?grp=GRP").json()["items"][0]["id"]
    pid = user_client.post("/api/playlists", json={"name": "Ordre"}).json()["id"]
    user_client.post(f"/api/playlists/{pid}/tracks", json={"release_id": rid})
    titles = lambda: [t["title"] for t in user_client.get(f"/api/playlists/{pid}").json()["items"]]
    ids = [t["id"] for t in user_client.get(f"/api/playlists/{pid}").json()["items"]]
    assert titles() == ["One", "Two"]
    move = lambda tid, d: user_client.post(f"/api/playlists/{pid}/tracks/{tid}/move?dir={d}").status_code
    assert move(ids[0], "down") == 204 and titles() == ["Two", "One"]
    assert move(ids[0], "down") == 204 and titles() == ["Two", "One"]   # déjà en bas
    assert move(ids[0], "up") == 204 and titles() == ["One", "Two"]
    assert move(99999, "up") == 404 and move(ids[0], "left") == 422


def test_share(client, user_client, admin_client, library, settings):
    rid = user_client.get("/api/releases?grp=WUS").json()["items"][0]["id"]
    other = user_client.get("/api/tracks", params={"q": "glue"}).json()["items"][0]["id"]
    url = user_client.post("/api/share", json={"kind": "release", "id": rid}).json()["url"]
    token = url.rsplit("/", 1)[-1]
    assert client.get(f"/s/{token}").status_code == 200   # sans session
    info = client.get(f"/s/{token}/info").json()
    assert info["name"] == A and [t["title"] for t in info["tracks"]] == ["Ibanez", "Ibanez Dub"]
    tid = info["tracks"][0]["id"]
    assert client.get(f"/s/{token}/track/{tid}").status_code == 200
    assert client.get(f"/s/{token}/track/{other}").status_code == 404   # piste hors du partage
    bad = token[:-1] + ("0" if token[-1] != "0" else "1")
    assert client.get(f"/s/{bad}").status_code == 404 and client.get(f"/s/{bad}/info").status_code == 404
    assert client.get(f"/s/{bad}/track/{tid}").status_code == 404 and client.get("/s/nimporte").status_code == 404
    # anciens liens signés (1.15.0) : valides jusqu'à leur échéance, refusés ensuite
    import time
    from app.security import sign_share
    assert client.get(f"/s/{sign_share(settings.secret_key, 'r', rid, int(time.time()) + 3600)}/info").status_code == 200
    assert client.get(f"/s/{sign_share(settings.secret_key, 'r', rid, 1000)}/info").status_code == 404
    # playlist : seul son propriétaire peut la partager
    pid = user_client.post("/api/playlists", json={"name": "Amis"}).json()["id"]
    user_client.post(f"/api/playlists/{pid}/tracks", json={"track_ids": [other]})
    assert admin_client.post("/api/share", json={"kind": "playlist", "id": pid}).status_code == 404
    ptoken = user_client.post("/api/share", json={"kind": "playlist", "id": pid}).json()["url"].rsplit("/", 1)[-1]
    assert [t["title"] for t in client.get(f"/s/{ptoken}/info").json()["tracks"]] == ["Glue"]
    assert client.get(f"/s/{ptoken}/track/{tid}").status_code == 404
    assert user_client.post("/api/share", json={"kind": "release", "id": 99999}).status_code == 404
    # liste, compteur d'ouvertures, révocation
    mine = user_client.get("/api/shares").json()
    assert [(s["kind"], s["name"], s["opens"]) for s in mine] == [("playlist", "Amis", 1), ("release", A, 1)]
    assert mine[1]["url"] == url and admin_client.get("/api/shares").json() == []
    assert admin_client.delete(f"/api/shares/{mine[1]['id']}").status_code == 204   # pas le sien : sans effet
    assert client.get(f"/s/{token}/info").status_code == 200
    assert user_client.delete(f"/api/shares/{mine[1]['id']}").status_code == 204
    assert client.get(f"/s/{token}").status_code == 404 and client.get(f"/s/{token}/track/{tid}").status_code == 404
    assert len(user_client.get("/api/shares").json()) == 1
    # morceau seul : sa page a l'aperçu (nom, pochette) ; la visite du robot d'aperçu n'est pas comptée
    turl = user_client.post("/api/share", json={"kind": "track", "id": tid}).json()["url"]
    ttoken = turl.rsplit("/", 1)[-1]
    page = client.get(f"/s/{ttoken}").text
    assert 'property="og:title" content="' in page and f'content="{turl}/cover"' in page
    assert [t["id"] for t in client.get(f"/s/{ttoken}/info").json()["tracks"]] == [tid]
    assert client.get(f"/s/{ttoken}/track/{tid}").status_code == 200 and client.get(f"/s/{ttoken}/track/{other}").status_code == 404
    assert client.get(f"/s/{ttoken}/cover").status_code in (200, 404) and client.get(f"/s/{bad}/cover").status_code == 404
    assert user_client.get("/api/shares").json()[0]["kind"] == "track" and user_client.get("/api/shares").json()[0]["opens"] == 1
    assert user_client.post("/api/share", json={"kind": "track", "id": 99999}).status_code == 404


def test_old_shares_table_accepts_tracks(tmp_path):
    import sqlite3
    from app import db as _db
    _db.init(tmp_path)
    c = sqlite3.connect(tmp_path / "mp3scene.db")
    c.execute("DROP TABLE shares")
    c.execute("CREATE TABLE shares(id INTEGER PRIMARY KEY, token TEXT UNIQUE NOT NULL, user_id INTEGER NOT NULL REFERENCES users"
              " ON DELETE CASCADE, kind TEXT NOT NULL CHECK(kind IN ('r','p')), item_id INTEGER NOT NULL, created_at REAL NOT NULL,"
              " expires_at REAL NOT NULL, opens INTEGER NOT NULL DEFAULT 0)")
    c.execute("INSERT INTO users(id, username, password_hash, role) VALUES (1, 'u', 'x', 'user')")
    c.execute("INSERT INTO shares(token, user_id, kind, item_id, created_at, expires_at) VALUES ('a', 1, 'r', 1, 0, 9)")
    c.commit(); c.close()
    _db.init(tmp_path)
    c = _db.connect(tmp_path)
    c.execute("INSERT INTO shares(token, user_id, kind, item_id, created_at, expires_at) VALUES ('b', 1, 't', 1, 0, 9)")
    c.execute("INSERT INTO shares(token, user_id, kind, item_id, created_at, expires_at, nd, name) VALUES ('c', 1, 'n', 0, 0, 9, 's1', 'A - B')")
    assert [r[0] for r in c.execute("SELECT token FROM shares ORDER BY id")] == ["a", "b", "c"]


def test_admin_library_and_quality(user_client, admin_client, library):
    assert user_client.get("/api/admin/library").status_code == 403 and user_client.get("/api/admin/quality").status_code == 403
    s = admin_client.get("/api/admin/library").json()
    assert s["releases"] == 3 and s["tracks"] == 5 and s["size"] > 0
    assert [y["name"] for y in s["years"]] == [2017, 2015, 2003] and {g["name"] for g in s["genres"]} == {"House", "Techno"}
    assert sum(b["n"] for b in s["bitrates"]) == 5 and len(s["months"]) >= 1 and {c["name"] for c in s["categories"]} == {"Albums", "Singles"}
    assert [(f["name"], f["n"]) for f in s["formats"]] == [("mp3", 5)] and s["formats"][0]["size"] > 0
    assert sum(g["n"] for g in s["groups"]) == 3 and all(g["size"] > 0 for g in s["groups"])   # releases par groupe
    assert s["genre_years"]["years"] == []  # trois releases : aucune année n'atteint 5
    from app.routes_admin import _genre_years
    from app import db as _db
    c = _db.connect(admin_client.app.state.settings.data_dir)
    for i, g in enumerate(["Deep House"] * 4 + ["House", "Techno", "Rock"]):
        c.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, genre, year)"
                  " VALUES (?,?,'','Singles',0,0,1,1,0,?,2001)", (f"gy{i}", f"gy{i}", g))
    gy = _genre_years(c, top=1)
    assert gy == {"genres": ["House"], "years": [2001], "rows": [[5, 2]]}  # Deep House rejoint House ; le reste à part
    cats = user_client.get("/api/groups?by=category&artist=A-Trak").json()   # page d'un artiste : ses releases par catégorie
    assert len(cats) == 1 and cats[0]["releases"] == 1 and cats[0]["size"] > 0
    q = admin_client.get("/api/admin/quality").json()
    assert q["no_nfo"] == 2 and q["no_tracks"] == 0 and q["no_year"] == 0
    names = [r["name"] for r in admin_client.get("/api/admin/quality?kind=no_nfo").json()["items"]]
    assert names == ["Bicep-Glue-(NT123)-WEB-2017-PWT", "VA-Big_Mix-2CD-2003-GRP"]
    assert admin_client.get("/api/admin/quality?kind=drop").status_code == 422
    assert q["no_cover"] == 3                                                  # aucune image, aucun tag APIC


def test_cover_check_and_similar(user_client, admin_client, library, settings):
    from app import db
    from app.scanner import scan_tags
    (settings.music_root / "Singles/A" / A / "Cover.JPG").write_bytes(b"x")
    c = db.connect(settings.data_dir)
    c.execute("UPDATE releases SET has_cover=NULL"); c.commit()                # comme une base antérieure à la colonne
    scan_tags(c, settings.music_root)
    c.execute("UPDATE releases SET genre='House', year=2015 WHERE name LIKE 'Bicep%'"); c.commit(); c.close()
    assert admin_client.get("/api/admin/quality").json()["no_cover"] == 2
    rid = user_client.get("/api/release-by-name", params={"name": A}).json()["id"]
    assert [r["name"] for r in user_client.get(f"/api/releases/{rid}/similar").json()] == ["Bicep-Glue-(NT123)-WEB-2017-PWT"]
    assert user_client.get("/api/releases/999999/similar").status_code == 404
    assert [t["title"] for t in user_client.get(f"/api/releases/{rid}/radio").json()["items"]] == ["Glue"]   # 2017 : à deux ans près
    assert user_client.get("/api/releases/999999/radio").status_code == 404


def test_stats(user_client, admin_client, library):
    ids = [t["id"] for t in user_client.get("/api/tracks", params={"q": "ibanez"}).json()["items"]]
    for tid in (ids[0], ids[0], ids[1]):
        assert user_client.post(f"/api/history/{tid}").status_code == 204
    s = user_client.get("/api/stats?days=7").json()
    assert s["plays"] == 3 and s["duration"] == 0 and [(t["id"], t["plays"]) for t in s["tracks"]] == [(ids[0], 2), (ids[1], 1)]
    assert s["artists"] == [{"name": "A-Trak", "plays": 3}] and s["genres"] == [{"name": "House", "plays": 3}]
    assert s["groups"] == [{"name": "WUS", "plays": 3}]
    now = time.localtime()  # heures d'écoute : jour (0 : lundi) × heure locale
    assert s["hours"] == [{"d": now.tm_wday, "h": now.tm_hour, "n": 3}] or now.tm_min == 59
    assert [(m["name"], m["n"]) for m in s["months"]] == [(time.strftime("%Y-%m"), 3)]
    assert admin_client.get("/api/stats").json()["plays"] == 0
    # temps réellement écouté, pas la durée des pistes : 2 s restent 2 s
    put = lambda tid, sec: user_client.put(f"/api/history/{tid}", json={"seconds": sec}).status_code
    assert [put(ids[0], 2), put(ids[0], 1), put(ids[1], 5)] == [204] * 3  # un total ne baisse pas
    s = user_client.get("/api/stats?days=7").json()
    assert (s["duration"], s["days"][0]["duration"], s["months"][0]["duration"]) == (7, 7, 7)
    assert admin_client.get("/api/admin/usage?days=7").json()["duration"] == 7
    put(ids[1], 99999)  # au plus le temps passé depuis le lancement
    assert user_client.get("/api/stats").json()["duration"] < 60
    assert put(ids[1], -1) == 422


def test_search_words_and_prefix(user_client, library):
    names = lambda q: [x["name"] for x in user_client.get("/api/releases", params={"q": q}).json()["items"]]
    assert names("ibanez trak") == [A]
    assert names("big mi") == ["VA-Big_Mix-2CD-2003-GRP"]                    # _ séparateur + préfixe
    assert names("sp983") == [A]
    assert names("ibanez bicep") == []


@pytest.mark.parametrize("q", ['"', "*", "(", "a-", "AND", "NEAR(", "foo OR", "'; DROP", "  "])
def test_search_special_chars_never_500(user_client, library, q):
    assert user_client.get("/api/releases", params={"q": q}).status_code == 200


def test_blank_query_is_no_filter(user_client, library):
    assert len(user_client.get("/api/releases", params={"q": " - "}).json()["items"]) == 3


def test_folders(user_client, library):
    root = user_client.get("/api/folders").json()
    assert [f["name"] for f in root["folders"]] == ["Albums", "Singles"] and root["releases"]["items"] == []
    a = user_client.get("/api/folders", params={"path": "Singles/A"}).json()
    assert a["folders"] == [] and len(a["releases"]["items"]) == 1
    assert user_client.get("/api/folders", params={"path": "../etc"}).status_code == 404
    s = user_client.get("/api/folders", params={"path": "Singles"}).json()
    assert s["path"] == "Singles" and s["folders"] == [{"path": "Singles/A", "name": "A"},
                                                       {"path": "Singles/B", "name": "B"}]
    assert user_client.get("/api/folders", params={"path": "Singles", "offset": 1}).json()["folders"] == []


def test_history_per_user(user_client, admin_client, library):
    rel = user_client.get("/api/releases", params={"q": "ibanez"}).json()["items"][0]
    a, b = [t["id"] for t in user_client.get(f"/api/releases/{rel['id']}").json()["tracks"]]
    for tid in (a, b, a):
        assert user_client.post(f"/api/history/{tid}").status_code == 204
    items = user_client.get("/api/history").json()["items"]
    assert [t["id"] for t in items] == [a, b, a] and items[0]["played_at"] > 0 and items[0]["release_name"] == rel["name"]
    assert admin_client.get("/api/history").json()["items"] == []
    assert user_client.post("/api/history/99999").status_code == 404
    assert user_client.delete("/api/history").status_code == 204
    assert user_client.get("/api/history").json()["items"] == []


def test_sort(user_client, library):
    get = lambda **p: user_client.get("/api/releases", params=p).json()["items"]
    sizes = [r["size"] for r in get(sort="size", dir="desc")]
    assert sizes == sorted(sizes, reverse=True) and len(sizes) > 1
    names = [r["name"].lower() for r in get(sort="name")]
    assert names == sorted(names)
    assert get() == get(sort="date", dir="desc")  # l'ordre par défaut est inchangé
    rates = [r["bitrate"] or 0 for r in get(sort="bitrate", dir="desc")]
    assert rates == sorted(rates, reverse=True) and "bitrate" in get()[0]
    assert user_client.get("/api/releases", params={"sort": "id; DROP"}).status_code == 422
    f = user_client.get("/api/folders", params={"path": "Singles/A", "sort": "name", "dir": "desc"}).json()["releases"]["items"]
    assert [r["name"].lower() for r in f] == sorted((r["name"].lower() for r in f), reverse=True)


def test_detail_tracks_and_tag_artist(user_client, library):
    rid = user_client.get("/api/releases", params={"q": "ibanez"}).json()["items"][0]["id"]
    d = user_client.get(f"/api/releases/{rid}").json()
    assert d["artist"] == "A-Trak" and d["has_nfo"] in (1, True) and d["track_count"] == 2
    assert [t["filename"] for t in d["tracks"]] == ["01-a-trak--ibanez.mp3", "02-a-trak--ibanez_(dub).mp3"]
    assert {"id", "release_id", "release_name", "filename", "disc", "size", "title", "artist", "duration",
            "bitrate", "favorite"} <= d["tracks"][0].keys() and d["tracks"][0]["release_name"] == A
    assert d["tracks"][0]["genre"] == "House"
    assert user_client.get("/api/release-by-name", params={"name": A}).json() == d
    assert user_client.get("/api/release-by-name", params={"name": "inconnue"}).status_code == 404
    vid = user_client.get("/api/releases", params={"q": "big"}).json()["items"][0]["id"]
    v = user_client.get(f"/api/releases/{vid}").json()
    assert [t["disc"] for t in v["tracks"]] == [1, 2]
    assert user_client.get("/api/releases/99999").status_code == 404


def test_nfo_cp437(user_client, library):
    rid = user_client.get("/api/releases", params={"q": "ibanez"}).json()["items"][0]["id"]
    r = user_client.get(f"/api/releases/{rid}/nfo")
    assert r.headers["content-type"] == "text/plain; charset=utf-8" and "██" in r.text
    bid = user_client.get("/api/releases", params={"q": "bicep"}).json()["items"][0]["id"]
    assert user_client.get(f"/api/releases/{bid}/nfo").status_code == 404
    assert user_client.get("/api/releases/99999/nfo").status_code == 404


def test_nfo_folder_missing_is_404(user_client, library, settings):
    import shutil
    rid = user_client.get("/api/releases", params={"q": "ibanez"}).json()["items"][0]["id"]
    shutil.rmtree(settings.music_root / "Singles/A")
    assert user_client.get(f"/api/releases/{rid}/nfo").status_code == 404


def test_favorites_are_per_user(user_client, admin_client, library):
    rel = user_client.get("/api/releases", params={"q": "ibanez"}).json()["items"][0]
    tid = user_client.get(f"/api/releases/{rel['id']}").json()["tracks"][0]["id"]
    assert user_client.put(f"/api/favorites/release/{rel['id']}").status_code == 204
    assert user_client.put(f"/api/favorites/release/{rel['id']}").status_code == 204   # idempotent
    assert user_client.put(f"/api/favorites/track/{tid}").status_code == 204
    fav = lambda c: [x["id"] for x in c.get("/api/releases?favorites=1").json()["items"]]
    assert fav(user_client) == [rel["id"]] and fav(admin_client) == []
    assert user_client.get(f"/api/releases/{rel['id']}").json()["favorite"] is True
    assert admin_client.get(f"/api/releases/{rel['id']}").json()["favorite"] is False
    assert user_client.get(f"/api/releases/{rel['id']}").json()["tracks"][0]["favorite"] is True
    ft = user_client.get("/api/favorites/tracks").json()
    assert [t["id"] for t in ft["items"]] == [tid] and ft["has_more"] is False and ft["items"][0]["favorite"] is True
    assert admin_client.get("/api/favorites/tracks").json()["items"] == []
    assert user_client.delete(f"/api/favorites/release/{rel['id']}").status_code == 204
    assert user_client.delete(f"/api/favorites/release/{rel['id']}").status_code == 204   # déjà retiré
    assert fav(user_client) == []
    assert user_client.delete(f"/api/favorites/track/{tid}").status_code == 204
    assert user_client.get("/api/favorites/tracks").json()["items"] == []


def test_favorites_invalid(user_client, library):
    assert user_client.put("/api/favorites/album/1").status_code == 404
    assert user_client.put("/api/favorites/release/99999").status_code == 404
    assert user_client.put("/api/favorites/track/99999").status_code == 404
    assert user_client.delete("/api/favorites/album/1").status_code == 404


def test_library_requires_session(client, library):
    assert client.get("/api/releases").status_code == 401


def _code(fn):
    with pytest.raises(HTTPException) as e:
        fn()
    return e.value.status_code


def test_safe_path(tmp_path):
    root = tmp_path / "root"
    (root / "d").mkdir(parents=True)
    (root / "d/f.txt").write_text("x")
    (tmp_path / "out").mkdir()
    (tmp_path / "out/s.txt").write_text("s")
    (root / "link").symlink_to(tmp_path / "out")
    assert safe_path(root, "d", "f.txt") == (root / "d/f.txt").resolve()
    assert _code(lambda: safe_path(root, "..", "out", "s.txt")) == 404
    assert _code(lambda: safe_path(root, "/etc/passwd")) == 404
    assert _code(lambda: safe_path(root, "link", "s.txt")) == 404
    assert _code(lambda: safe_path(root, "d", "absent")) == 404


@pytest.mark.parametrize("n", [2**63, 2**64, 0])
@pytest.mark.parametrize("method,url,code", [
    ("get", "/api/releases?year={n}", None), ("get", "/api/releases?offset={n}", None),
    ("get", "/api/releases?limit={n}", None), ("get", "/api/folders?offset={n}", None),
    ("get", "/api/favorites/tracks?offset={n}", None),
    ("get", "/api/releases/{n}", 422), ("get", "/api/releases/{n}/nfo", 422), ("get", "/api/releases/{n}/zip", 422),
    ("get", "/api/tracks/{n}/stream", 422), ("put", "/api/favorites/release/{n}", 422),
    ("delete", "/api/favorites/track/{n}", 422), ("post", "/api/cast/urls", 422),
    ("patch", "/api/admin/users/{n}", 422), ("delete", "/api/admin/users/{n}", 422),
    ("get", "/cast/{n}?exp={exp}&sig=00", 403), ("get", "/cast/{n}?exp={exp}&sig={sig}", 404)])
def test_out_of_range_integers_never_500(admin_client, library, method, url, code, n):
    import time
    from app.security import sign_track
    if code is None:   # entier de requête : 0 est valide, seuls les grands sont refusés
        if n == 0:
            return
        code = 422
    exp = int(time.time()) + 60
    url = url.format(n=n, exp=exp, sig=sign_track("test", n, exp))
    kw = {"json": {"track_ids": [n]}} if method == "post" else {"json": {"role": "user"}} if method == "patch" else {}
    assert admin_client.request(method.upper(), url, **kw).status_code == code, url


def test_source_decade_appears_versions(user_client, admin_client, library, settings):
    from app import db
    names = lambda qs: sorted(x["name"] for x in user_client.get(f"/api/releases?{qs}").json()["items"])
    B, V = "Bicep-Glue-(NT123)-WEB-2017-PWT", "VA-Big_Mix-2CD-2003-GRP"
    assert user_client.get("/api/filters").json()["sources"] == ["WEB"]
    assert names("source=WEB") == [A, B] and names("decade=2010") == [A, B] and names("decade=2000") == [V]
    assert [x["name"] for x in user_client.get("/api/groups?decade=2000").json()] == ["GRP"]
    # apparitions : piste signée dans la release d'un autre ; ses propres releases n'en sont pas
    assert names("appears=X") == [V] and names("appears=A-Trak") == []
    assert all(t["artist"] == "X" for t in user_client.get("/api/mix?appears=X&source=WEB").json()["items"])
    rid = {x["name"]: x["id"] for x in user_client.get("/api/releases").json()["items"]}
    assert user_client.get(f"/api/releases/{rid[A]}/versions").json() == []
    assert admin_client.get("/api/admin/quality").json()["dupes"] == 0
    c = db.connect(settings.data_dir)
    c.execute("UPDATE releases SET artist='a-trak', title='IBANEZ', category='Albums' WHERE name=?", (B,))
    c.commit()
    c.close()
    assert [x["name"] for x in user_client.get(f"/api/releases/{rid[A]}/versions").json()] == [B]
    assert admin_client.get("/api/admin/quality").json()["dupes"] == 2
    # un dossier ne montre que les releases de sa catégorie
    assert user_client.get("/api/folders?path=Singles/B").json()["releases"]["items"] == []
    assert len(user_client.get("/api/folders?path=Singles/A").json()["releases"]["items"]) == 1


def test_date_from_nfo(user_client, library, settings):
    from app import db
    from app.scanner import scan_tags
    rel = lambda: {x["name"]: x for x in user_client.get("/api/releases").json()["items"]}
    assert all(x["date"] == x["added_at"] for x in rel().values())               # NFO sans date, ou pas de NFO
    (settings.music_root / "Singles/A" / A / "a-trak--ibanez.nfo").write_bytes(b"Rip Date: Mar-04-2015")
    c = db.connect(settings.data_dir)
    c.execute("UPDATE releases SET released_at=NULL"); c.commit()                  # comme une base antérieure à la colonne
    scan_tags(c, settings.music_root)
    c.close()
    r = rel()
    assert r[A]["date"] == 1425470400 != r[A]["added_at"]
    assert user_client.get("/api/releases?sort=date&dir=asc").json()["items"][0]["name"] == A  # 2015 avant les ajouts du jour
    assert user_client.get("/api/releases?sort=added&dir=desc").status_code == 200


def test_corrections_collab_and_nfo_year(user_client, admin_client, library, settings):
    from app import artists, db
    from app.scanner import scan_structure, scan_tags
    B = "Bicep-Glue-(NT123)-WEB-2017-PWT"
    rel = lambda: {x["name"]: x for x in user_client.get("/api/releases").json()["items"]}
    rid = rel()[A]["id"]
    fix = lambda body, c=admin_client: c.patch(f"/api/admin/releases/{rid}", json=body).status_code
    assert fix({"artist": "A-Trak & Friends", "genre": "techno", "category": "Albums"}) == 204
    assert fix({"artist": "X"}, user_client) == 403 and fix({"category": "Nope"}) == 400
    assert admin_client.patch("/api/admin/releases/99999", json={"genre": "x"}).status_code == 404
    want = ("A-Trak & Friends", "Techno", "Albums")
    assert (rel()[A]["artist"], rel()[A]["genre"], rel()[A]["category"]) == want
    c = db.connect(settings.data_dir)
    scan_structure(c, settings.music_root, now=2000.0); scan_tags(c, settings.music_root)   # la correction survit au scan
    db.init(settings.data_dir)                                                               # et au redémarrage
    assert (rel()[A]["artist"], rel()[A]["genre"], rel()[A]["category"]) == want
    assert fix({"artist": "", "genre": " ", "category": None}) == 204                        # retour à l'automatique
    assert (rel()[A]["artist"], rel()[A]["genre"], rel()[A]["category"]) == ("A-Trak", "House", "Singles")
    assert c.execute("SELECT COUNT(*) FROM overrides").fetchone()[0] == 0
    # « Avec » : le nom associe l'artiste à un autre
    assert artists.collab("Zedd_Feat_Bright_Lights-Title-WEB-2012-GRP", "Bright Lights")
    assert artists.collab("Daft_Punk_Vs_Madonna-Title-2005-GRP", "daft punk") and artists.collab("X_and_Bicep-T-2017-G", "Bicep")
    assert not artists.collab(A, "A-Trak") and not artists.collab("Bicepology_and_X-T-2017-G", "Bicep") and not artists.collab(A, " ")
    c.execute("UPDATE releases SET name='Bicep_Feat_A-Trak-Glue-WEB-2017-PWT' WHERE name=?", (B,))
    # année : sans année dans le nom, celle du NFO
    c.execute("UPDATE releases SET year=NULL, released_at=1425470400 WHERE id=?", (rid,)); c.commit()
    db.year_from_nfo(c); c.commit(); c.close()
    assert [x["name"] for x in user_client.get("/api/releases?collab=A-Trak").json()["items"]] == ["Bicep_Feat_A-Trak-Glue-WEB-2017-PWT"]
    assert rel()[A]["year"] == 2015


def test_admin_overview_classify_schedule(admin_client, user_client, library, app, settings):
    from app import db
    assert user_client.get("/api/admin/overview").status_code == 403
    o = admin_client.get("/api/admin/overview").json()
    assert o["artists"] >= 2 and o["groups"] == 3 and o["users"] == 2 and o["db_size"] > 0 and o["thumbs_size"] == 0
    assert o["overrides"] == {"total": 0, "artist": 0, "category": 0, "genre": 0, "year": 0, "hidden": 0} and o["shares"] == 0
    rid = admin_client.get("/api/releases?grp=WUS").json()["items"][0]["id"]
    admin_client.patch(f"/api/admin/releases/{rid}", json={"genre": "Techno"})
    assert admin_client.get("/api/admin/overrides").json() == [{"id": rid, "name": A, "artist": None, "category": None, "genre": "Techno", "year": None, "hidden": None}]
    assert admin_client.get("/api/admin/overview").json()["overrides"]["genre"] == 1
    # reclassement à la demande : une graphie isolée rejoint la majorité, la correction manuelle tient
    c = db.connect(settings.data_dir)
    c.execute("UPDATE releases SET grp='wus_INT', artist=NULL, tag_artist=NULL WHERE id=?", (rid,)); c.commit()
    assert admin_client.get("/api/admin/quality").json()["no_artist"] == 1
    assert admin_client.post("/api/admin/classify").status_code == 204
    r = admin_client.get(f"/api/releases/{rid}").json()
    assert r["grp"] == "wus" and r["genre"] == "Techno"
    # scan quotidien : heure du serveur, pas deux fois de suite
    runner = app.state.runner
    assert admin_client.put("/api/admin/scan/schedule", json={"hour": 24}).status_code == 422
    assert admin_client.put("/api/admin/scan/schedule", json={"hour": 3}).status_code == 204
    s = admin_client.get("/api/admin/scan").json()
    assert s["daily_at"] == 3 and len(s["server_time"]) == 5
    import time
    at = lambda h: time.mktime((2026, 11, 20, h, 30, 0, 0, 0, -1))
    c.execute("UPDATE scan_state SET started_at=?", (at(3) - 86400,)); c.commit()
    assert runner.due(c, at(3)) and not runner.due(c, at(4))
    c.execute("UPDATE scan_state SET started_at=?", (at(3) - 600,)); c.commit()
    assert not runner.due(c, at(3))
    assert admin_client.put("/api/admin/scan/schedule", json={"hour": None}).status_code == 204
    assert not runner.due(c, at(3) + 86400)
    c.close()


def test_bulk_correction_and_artist_alias(admin_client, user_client, library):
    rel = lambda: {x["name"]: x for x in admin_client.get("/api/releases").json()["items"]}
    B = "Bicep-Glue-(NT123)-WEB-2017-PWT"
    ids = [rel()[A]["id"], rel()[B]["id"]]
    bulk = lambda body, c=admin_client: c.patch("/api/admin/releases", json=body).status_code
    assert bulk({"ids": ids, "genre": "trance", "artist": " "}) == 204                 # champ vide : inchangé
    assert bulk({"ids": ids, "genre": "x"}, user_client) == 403 and bulk({"ids": ids}) == 400
    assert bulk({"ids": [], "genre": "x"}) == 422 and bulk({"ids": [ids[0], 99999], "genre": "x"}) == 404
    assert [rel()[n]["genre"] for n in (A, B)] == ["Trance", "Trance"] and rel()[A]["artist"] == "A-Trak"
    assert len(admin_client.get("/api/admin/overrides").json()) == 2
    # rattachement manuel : Bicep rejoint A-Trak, et y reste après un reclassement
    put = lambda body: admin_client.put("/api/admin/artists/aliases", json=body).status_code
    assert put({"alias": "bicep", "target": "A-Trak"}) == 204 and put({"alias": "A-Trak", "target": "a-trak"}) == 400
    assert rel()[B]["artist"] == "A-Trak"
    assert admin_client.post("/api/admin/classify").status_code == 204 and rel()[B]["artist"] == "A-Trak"
    assert admin_client.get("/api/admin/artists/aliases").json() == [{"alias": "bicep", "target": "A-Trak"}]
    assert admin_client.delete("/api/admin/artists/aliases", params={"alias": "Bicep"}).status_code == 204
    assert rel()[B]["artist"] == "Bicep" and rel()[A]["artist"] == "A-Trak"
    assert admin_client.delete("/api/admin/artists/aliases", params={"alias": "Bicep"}).status_code == 404


def test_year_correction_select_all_and_played_releases(admin_client, user_client, library, settings):
    from app import db
    rel = lambda: {x["name"]: x for x in admin_client.get("/api/releases").json()["items"]}
    B = "Bicep-Glue-(NT123)-WEB-2017-PWT"
    rid, auto = rel()[B]["id"], rel()[B]["year"]
    fix = lambda body: admin_client.patch(f"/api/admin/releases/{rid}", json=body).status_code
    assert fix({"year": 1999}) == 204 and fix({"year": 12}) == 422 and rel()[B]["year"] == 1999
    db.init(settings.data_dir)                                             # la correction survit au redémarrage
    assert rel()[B]["year"] == 1999 and admin_client.get("/api/admin/overview").json()["overrides"]["year"] == 1
    assert fix({"year": None}) == 204 and rel()[B]["year"] == auto == 2017  # retour à l'année du nom
    assert admin_client.get("/api/admin/overrides").json() == []
    ids = [x["id"] for x in rel().values()]
    assert admin_client.patch("/api/admin/releases", json={"ids": ids, "year": 2001}).status_code == 204
    assert {x["year"] for x in rel().values()} == {2001}
    # tout cocher : tous les identifiants d'un contrôle, réservés à l'administrateur
    c = db.connect(settings.data_dir)
    c.execute("UPDATE releases SET has_cover=0"); c.commit(); c.close()
    assert sorted(admin_client.get("/api/admin/quality?kind=no_cover&ids=1").json()["ids"]) == sorted(ids)
    assert user_client.get("/api/admin/quality?kind=no_cover&ids=1").status_code == 403
    # releases écoutées : la dernière écoutée d'abord, une fois chacune, par utilisateur
    track = lambda r: user_client.get(f"/api/releases/{r}").json()["tracks"][0]["id"]
    a, b = rel()[A]["id"], rid
    for r in (a, b, a):
        assert user_client.post(f"/api/history/{track(r)}").status_code == 204
    assert [x["id"] for x in user_client.get("/api/history/releases").json()["items"]] == [a, b]
    assert [x["name"] for x in user_client.get("/api/history/releases?sort=name&dir=desc").json()["items"]] == [B, A]
    assert admin_client.get("/api/history/releases").json()["items"] == []


def test_keep_version_separate_artist_label_smart_playlist(admin_client, user_client, library, settings):
    import sqlite3
    from app import artists, db, nfo
    from app.scanner import scan_structure, scan_tags
    rel = lambda c=admin_client, qs="": {x["name"]: x for x in c.get("/api/releases" + qs).json()["items"]}
    B = "Bicep-Glue-(NT123)-WEB-2017-PWT"
    a, b = rel()[A]["id"], rel()[B]["id"]
    # doublons : même artiste et même titre dans le nom ; garder une version masque l'autre des listes
    c = db.connect(settings.data_dir)
    c.execute("UPDATE releases SET artist='A-Trak', title='Ibanez' WHERE id=?", (b,)); c.commit()
    assert admin_client.get("/api/admin/quality").json()["dupes"] == 2
    assert user_client.put(f"/api/admin/releases/{a}/keep").status_code == 403
    assert admin_client.put(f"/api/admin/releases/{a}/keep").status_code == 204
    assert B not in rel() and A in rel() and admin_client.get("/api/admin/quality").json()["dupes"] == 0
    assert [(v["name"], v["hidden"]) for v in admin_client.get(f"/api/releases/{a}/versions").json()] == [(B, True)]
    db.init(settings.data_dir)                                              # masquée après un redémarrage aussi
    assert B not in rel() and admin_client.get(f"/api/releases/{b}").json()["hidden"] is True
    assert admin_client.put(f"/api/admin/releases/{b}/keep").status_code == 204 and A not in rel() and B in rel()
    assert admin_client.delete(f"/api/admin/releases/{b}/keep").status_code == 204 and {A, B} <= set(rel())
    assert admin_client.get("/api/admin/overrides").json() == []
    c.execute("UPDATE releases SET artist='Bicep', title='Glue' WHERE id=?", (b,)); c.commit()
    # artistes à ne jamais fusionner : « Florida » ne rejoint plus « Flo Rida »
    pairs = {1: ("Flo Rida", None), 2: ("Flo_Rida", None), 3: ("Florida", None)}
    assert {v[0] for v in artists._step(pairs, {}).values()} == {"Flo Rida"}
    assert [v[0] for v in artists._step(pairs, {}, frozenset({"florida"})).values()] == ["Flo Rida", "Flo Rida", "Florida"]
    c.execute("UPDATE releases SET name='A_Trak-Ibanez-WEB-2009-WUS' WHERE id=?", (a,)); c.commit()
    sep = lambda m, **kw: getattr(admin_client, m)("/api/admin/artists/separate", **kw).status_code
    assert sep("put", json={"name": "A_Trak"}) == 204 and admin_client.get("/api/admin/artists/separate").json() == ["A Trak"]
    assert user_client.get("/api/admin/artists/separate").status_code == 403
    assert sep("delete", params={"name": "a trak"}) == 204 and sep("delete", params={"name": "a trak"}) == 404
    c.execute("UPDATE releases SET name=? WHERE id=?", (A, a)); c.commit()
    # label et catalogue : lus dans le NFO, sinon le numéro entre parenthèses du nom
    assert nfo.label("\u2551 Label.....: Ministry of Sound      \u2551\n\u2551 Cat.Nr....: MOS123CD \u2551\n Category: x\n") == ("Ministry of Sound", "MOS123CD")
    assert nfo.label("LABEL: n/a\nCatalogue: -\n") == (None, None) and nfo.label("Label : http://x.com") == (None, None)
    folder = settings.music_root / c.execute("SELECT path FROM releases WHERE id=?", (b,)).fetchone()[0]
    (folder / "00-bicep.nfo").write_bytes(b"Label....: Ninja Tune\nR.Date...: 2017-09-01\n")
    scan_structure(c, settings.music_root, now=3000.0); scan_tags(c, settings.music_root); c.commit()
    r = admin_client.get(f"/api/releases/{b}").json()
    assert (r["label"], r["catalog"]) == ("Ninja Tune", "NT123")
    assert admin_client.get("/api/groups?by=label").json()[0]["name"] == "Ninja Tune"
    assert list(rel(qs="?label=Ninja%20Tune")) == [B]
    # labels : restes de mise en forme retirés, graphies proches réunies sous la plus répandue
    cl = nfo.clean_label
    assert [cl(x) for x in ("..... Defected", "] Deep State", "\u2588 PIAS", "(Warner)", "(P) 2014 Protocol Recordings", "!K7", "?", ".....", "X")] \
        == ["Defected", "Deep State", "PIAS", "Warner", "Protocol Recordings", "!K7", "", "", ""]
    assert cl("((JOLLY ROGER) SOUND OF PIRATES))") == "JOLLY ROGER SOUND OF PIRATES"
    assert len({nfo.label_key(cl(x)) for x in ("Spinnin Records", "Spinnin' Records", "SpinninRecords", "spinnin", "..... Spinnin`Records")}) == 1
    assert nfo.label_key("Records") == "records" and nfo.label_key("Armada") == nfo.label_key("Armada Music")
    c.execute("UPDATE releases SET label='..... ninja-tune records' WHERE id=?", (a,))
    c.execute("UPDATE releases SET label='?' WHERE name LIKE 'VA-%'"); c.commit()
    db.merge_labels(c); c.commit()
    assert [r[0] for r in c.execute("SELECT DISTINCT label FROM releases WHERE label!='' ORDER BY 1")] in (["Ninja Tune"], ["ninja-tune records"])
    assert c.execute("SELECT label FROM releases WHERE name LIKE 'VA-%'").fetchone()[0] == ""
    c.execute("UPDATE releases SET label='' WHERE id=?", (a,)); c.commit()
    # numéro de catalogue pris pour un label, parenthèse redondante, « Music » final, puis rattachement manuel
    assert {nfo.label_key(cl(x)) for x in ("ZYX", "ZYX (ZYX-9168-8)", "ZYX 55786-2", "ZYX82273-2", "ZYX Music", "Zyx Music (ZYX)",
                                           "ZYX Music / Noise Traxx", "ZYX Music \u00fb ZYX 20590-2")} == {"zyx"}
    assert cl("Studio 2000") == "Studio 2000" and cl("Area 51") == "Area 51" and cl("Kontor Records (Edel)") == "Kontor Records (Edel)"
    c.execute("UPDATE releases SET label='ZYX Germany' WHERE id=?", (a,)); c.commit()
    lab = lambda m, **kw: getattr(admin_client, m)("/api/admin/labels/aliases", **kw).status_code
    assert lab("put", json={"alias": "ZYX Germany", "target": "Ninja Tune"}) == 204
    assert lab("put", json={"alias": "Ninja Tune", "target": "ninja-tune"}) == 400 and user_client.get("/api/admin/labels/aliases").status_code == 403
    assert admin_client.get(f"/api/releases/{a}").json()["label"] == "Ninja Tune"
    assert admin_client.get("/api/admin/labels/aliases").json() == [{"alias": "ZYX Germany", "target": "Ninja Tune"}]
    assert lab("delete", params={"alias": "zyx germany"}) == 204 and lab("delete", params={"alias": "zyx germany"}) == 404
    scan_structure(c, settings.music_root, now=3500.0); scan_tags(c, settings.music_root); c.commit()   # relus dans les NFO
    assert admin_client.get(f"/api/releases/{a}").json()["label"] is None and admin_client.get(f"/api/releases/{b}").json()["label"] == "Ninja Tune"
    # playlist intelligente : les pistes des releases qui passent les filtres, sans modification manuelle
    mk = lambda body: user_client.post("/api/playlists", json=body)
    assert mk({"name": "Vide", "rules": {}}).status_code == 400
    pid = mk({"name": "Ninja", "rules": {"label": "Ninja Tune"}}).json()["id"]
    p = user_client.get(f"/api/playlists/{pid}").json()
    assert p["smart"] and p["rules"] == {"label": "Ninja Tune"} and {t["release_id"] for t in p["items"]} == {b}
    row = next(x for x in user_client.get("/api/playlists").json() if x["id"] == pid)
    assert row["smart"] and row["tracks"] == len(p["items"]) > 0
    assert user_client.post(f"/api/playlists/{pid}/tracks", json={"release_id": a}).status_code == 400
    assert admin_client.get(f"/api/playlists/{pid}").status_code == 404
    c.close()


def test_other_formats_are_indexed_and_transcoded(admin_client, library, settings, monkeypatch):
    import shutil, subprocess
    from app import db, routes_media
    from app.scanner import scan_structure, scan_tags
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg absent")
    folder = settings.music_root / "Singles" / "Tone-Sine-WEB-FLAC-2020-GRP"
    folder.mkdir(parents=True)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-metadata", "title=Sine",
                    str(folder / "01-tone-sine.flac")], check=True)
    c = db.connect(settings.data_dir)
    scan_structure(c, settings.music_root, now=4000.0); scan_tags(c, settings.music_root); c.commit(); c.close()
    rel = admin_client.get("/api/release-by-name", params={"name": folder.name}).json()
    t = rel["tracks"][0]
    assert t["title"] == "Sine" and t["filename"].endswith(".flac") and 0.9 < t["duration"] < 1.1
    assert (rel["artist"], rel["title"], rel["source"], rel["year"]) == ("Tone", "Sine", "WEB", 2020)   # « FLAC » hors du titre
    r = admin_client.get(f"/api/tracks/{t['id']}/stream")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg" and r.content[:3] in (b"ID3", b"\xff\xfb\xe0"[:3])
    assert len(list((settings.data_dir / "transcode").glob("*.mp3"))) == 1
    part = admin_client.get(f"/api/tracks/{t['id']}/stream", headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and len(part.content) == 10                      # déplacement dans la piste
    assert admin_client.get(f"/api/tracks/{t['id']}/stream?download=1").content[:4] == b"fLaC"   # l'original
    assert admin_client.get(f"/api/tracks/{t['id']}/waveform").status_code == 200
    # sans ffmpeg : erreur claire, pas de fichier servi à moitié
    for f in (settings.data_dir / "transcode").glob("*"):
        f.unlink()
    monkeypatch.setattr(routes_media.shutil, "which", lambda name: None)
    assert admin_client.get(f"/api/tracks/{t['id']}/stream").status_code == 503
    assert not list(settings.music_root.rglob("*.mp3.part")) and not list(settings.music_root.rglob("*.part"))


def test_filters_accept_several_values(user_client, library):
    names = lambda qs: sorted(x["name"] for x in user_client.get("/api/releases?" + qs).json()["items"])
    B = "Bicep-Glue-(NT123)-WEB-2017-PWT"
    assert names("genre=House&genre=Techno") == [A, B] and names("genre=House") == [A]
    assert names("year=2015&year=2017") == [A, B] and names("year=2015&decade=2000") == [A, "VA-Big_Mix-2CD-2003-GRP"]
    assert names("genre=House&genre=Techno&year=2017") == [B] and names("decade=1980") == []
    assert user_client.get("/api/mix?genre=House&genre=Techno").status_code == 200
    assert [g["name"] for g in user_client.get("/api/groups?by=category").json()] == ["Singles", "Albums"]
    grp = lambda qs: sorted(g["name"] for g in user_client.get("/api/groups?by=artist&" + qs).json())
    assert grp("genre=House&genre=Techno") == ["A-Trak", "Bicep"] and grp("year=2015&decade=2000") == ["A-Trak", "VA"]
    pid = user_client.post("/api/playlists", json={"name": "Deux genres", "rules": {"genre": ["House", "Techno"], "year": [2015, 2017]}}).json()["id"]
    assert len(user_client.get(f"/api/playlists/{pid}").json()["items"]) == 3


def test_truncated_id3v1_title_is_completed_from_filename():
    from app.naming import complete_title as ct
    cut = "Dajae\u00b0-\u00b0Everyday My Life (Cevi"
    assert len(cut) == 30
    assert ct(cut, "01-dajae-everyday_my_life_(cevin_fisher_mix).mp3") == cut + "n fisher mix)"
    assert ct(cut, "track01.mp3") == cut and ct("Short title", "01-short_title_extended.mp3") == "Short title"
    assert ct("Only If I (Alex Megane Radio E", "02-foo-only_if_i_(alex_megane_radio_edit)-etlmp3.mp3") == "Only If I (Alex Megane Radio Edit)"
    assert ct("The Black Lodge (Original Mix)", "01-x-the_black_lodge_(original_mix)-eithel.mp3") == "The Black Lodge (Original Mix)"
    assert ct("Hotel St Tropez La Suite (Cd1)", "01-hotel_st_tropez_la_suite_(cd1)_jimmys_bar.mp3") == "Hotel St Tropez La Suite (Cd1)"
    assert ct(None, "x.mp3") is None and ct("A" * 30, "01-" + "a" * 30 + ".mp3") == "A" * 30


def test_track_search_filters_and_title_order(user_client, library):
    titles = lambda qs: [t["title"] for t in user_client.get("/api/tracks?" + qs).json()["items"]]
    assert titles("q=e") == ["Glue", "Ibanez", "Ibanez Dub", "One"]                       # par titre
    assert titles("q=e&genre=House") == ["Ibanez", "Ibanez Dub"] and titles("q=e&year=2017&year=2003") == ["Glue", "One"]
    assert titles("q=e&category=Albums&genre=House") == [] and titles("q=e&decade=2010") == ["Glue", "Ibanez", "Ibanez Dub"]


def test_backup_daily_copy_rotation_and_admin(admin_client, user_client, library, settings, tmp_path):
    import sqlite3, time
    from app import backup, db
    assert admin_client.get("/api/admin/backup").json() == {"configured": False, "hour": 3, "last": None, "last_ok_at": None, "late": False}
    assert admin_client.post("/api/admin/backup").status_code == 400 and user_client.get("/api/admin/backup").status_code == 403
    settings.backup_dir, settings.stack_dir = tmp_path / "nas", tmp_path / "pile"
    settings.backup_dir.mkdir(); settings.stack_dir.mkdir()
    (settings.stack_dir / "compose.yaml").write_text("services: {}"); (settings.stack_dir / ".env").write_text("X=1")
    at = lambda day, hour: time.mktime((2026, 11, day, hour, 30, 0, 0, 0, -1))
    c = db.connect(settings.data_dir)
    assert not backup.due(c, settings, at(10, 2)) and backup.due(c, settings, at(10, 3))      # à partir de 3 h
    for day in range(1, 10):                                                                    # neuf jours : sept gardés
        assert backup.run(settings, at(day, 3))["ok"]
    days = sorted(p.name for p in settings.backup_dir.iterdir())
    assert days == [f"2026-11-0{d}" for d in range(3, 10)]
    last = settings.backup_dir / "2026-11-09"
    copy = sqlite3.connect(last / "mp3scene.db")
    # .env (secrets) seulement sur demande expresse (BACKUP_ENV=1) ; le reste en 0600
    assert copy.execute("SELECT COUNT(*) FROM releases").fetchone()[0] == 3 and sorted(p.name for p in (last / "config").iterdir()) == ["compose.yaml"]
    assert oct((last / "mp3scene.db").stat().st_mode & 0o777) == "0o600"
    copy.close()
    assert not backup.due(c, settings, at(9, 5)) and backup.due(c, settings, at(10, 9))        # faite ; puis nuit manquée rattrapée
    # un dossier illisible : l'échec est inscrit, rien n'est supprimé, pas de nouvelle tentative avant une heure
    good, settings.backup_dir = settings.backup_dir, tmp_path / "absent" / "x"
    (tmp_path / "absent").write_text("fichier, pas dossier")
    bad = backup.run(settings, at(10, 9))
    assert not bad["ok"] and bad["message"] and len(list(good.iterdir())) == 7
    assert not backup.due(c, settings, at(10, 9) + 600) and backup.due(c, settings, at(10, 11))
    st = backup.status(c, settings, at(12, 9))
    assert st["late"] and st["last"]["ok"] is False and st["last_ok_at"] == at(9, 3)
    c.close()
    settings.backup_dir = good
    r = admin_client.post("/api/admin/backup")
    assert r.status_code == 200 and r.json()["size"] > 0 and admin_client.get("/api/admin/backup").json()["last"]["ok"] is True


def test_categories_keep_a_fixed_order():
    from app.routes_library import _category_rank
    names = ["Albums", "03.Live & Radio", "02.Various Artists - Compilations", "Zzz", "01.Singles", "Autres"]
    assert sorted(names, key=_category_rank) == ["01.Singles", "Albums", "02.Various Artists - Compilations", "03.Live & Radio", "Autres", "Zzz"]


def test_admin_usage_counts_all_accounts(admin_client, user_client, library):
    assert user_client.get("/api/admin/usage").status_code == 403
    empty = admin_client.get("/api/admin/usage").json()
    assert empty["plays"] == 0 and empty["days"] == [] and empty["accounts"] == 2
    tid = lambda c, name: c.get("/api/release-by-name", params={"name": name}).json()["tracks"][0]["id"]
    for c, name in ((user_client, A), (user_client, A), (admin_client, "Bicep-Glue-(NT123)-WEB-2017-PWT")):
        assert c.post(f"/api/history/{tid(c, name)}").status_code == 204
    u = admin_client.get("/api/admin/usage?days=7").json()
    assert (u["plays"], u["distinct_tracks"], u["active"]) == (3, 2, 2) and u["duration"] == 0 and len(u["days"]) == 1 and u["days"][0]["n"] == 3
    assert [(x["name"], x["n"]) for x in u["users"]] == [("user", 2), ("admin", 1)] and len(u["tracks"]) == 2
    assert [(x["name"], x["n"]) for x in u["artists"]] == [("A-Trak", 2), ("Bicep", 1)] and u["releases"][0] == {"name": A, "n": 2, "duration": 0, "id": user_client.get("/api/release-by-name", params={"name": A}).json()["id"]}
    assert {x["id"] for x in u["tracks"]} == {tid(user_client, A), tid(admin_client, "Bicep-Glue-(NT123)-WEB-2017-PWT")} and all(x["release_id"] for x in u["tracks"])
    assert [x["name"] for x in u["genres"]] == ["House", "Techno"]


def test_truncated_artist_search_original_stream_and_custom_cover(admin_client, user_client, library, settings, make_mp3):
    import io, shutil, subprocess
    from PIL import Image
    from app import db
    from app.naming import complete_title as ct
    from app.scanner import scan_structure, scan_tags
    # artiste coupé à 30 caractères : complété jusqu'au tiret qui le sépare du titre
    cut = "Bob Sinclar Feat Gary Nesta Pi"
    assert len(cut) == 30 and ct(cut, "01-bob_sinclar_feat_gary_nesta_pine-love_generation-grp.mp3", artist=True) == cut + "ne"
    assert ct("Short", "01-short_name-title.mp3", artist=True) == "Short"
    # recherche : un mot de la partie coupée d'un titre de 30 caractères est trouvé par le nom du fichier
    folder = settings.music_root / "Singles" / "Dajae-Everyday_My_Life-WEB-2001-GRP"
    folder.mkdir(parents=True)
    make_mp3(folder / "01-dajae-everyday_my_life_(cevin_fisher_mix).mp3", title="Dajae - Everyday My Life (Cevi", artist="Dajae")
    c = db.connect(settings.data_dir)
    scan_structure(c, settings.music_root, now=5000.0); scan_tags(c, settings.music_root); c.commit()
    hit = user_client.get("/api/tracks?q=fisher").json()["items"]
    assert [x["title"] for x in hit] == ["Dajae - Everyday My Life (Cevin Fisher Mix)"] and len("Dajae - Everyday My Life (Cevi") == 30 and user_client.get("/api/tracks?q=zzz").json()["items"] == []
    # pochette déposée à la main : réservée à l'administrateur, validée, servie avant celle du dossier, retirable
    rid = hit[0]["release_id"]
    png = io.BytesIO(); Image.new("RGB", (2400, 1200), (200, 30, 30)).save(png, "PNG")
    put = lambda cl, data: cl.put(f"/api/admin/releases/{rid}/cover", content=data, headers={"Content-Type": "image/png"}).status_code
    assert put(user_client, png.getvalue()) == 403 and put(admin_client, b"pas une image") == 400 and put(admin_client, b"") == 400
    assert user_client.get(f"/api/releases/{rid}/cover").status_code == 404
    assert put(admin_client, png.getvalue()) == 204
    got = user_client.get(f"/api/releases/{rid}/cover")
    assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg" and Image.open(io.BytesIO(got.content)).size == (1600, 800)
    assert user_client.get(f"/api/releases/{rid}/thumb").status_code == 200 and user_client.get(f"/api/releases/{rid}").json()["custom_cover"] is True
    c.execute("UPDATE releases SET has_cover=0 WHERE id=?", (rid,)); c.commit()
    assert rid not in admin_client.get("/api/admin/quality?kind=no_cover&ids=1").json()["ids"]
    assert not list(settings.music_root.rglob("*.jpg"))                       # rien n'est écrit dans la musique
    assert admin_client.delete(f"/api/admin/releases/{rid}/cover").status_code == 204
    assert user_client.get(f"/api/releases/{rid}/cover").status_code == 404 and admin_client.get("/api/admin/overrides").json() == []
    c.close()
    # qualité d'origine : un FLAC est servi tel quel sur demande, un MP3 ne change pas
    mp3 = user_client.get(f"/api/tracks/{hit[0]['id']}/stream?original=1")
    assert mp3.status_code == 200 and mp3.headers["content-type"] == "audio/mpeg"
    if shutil.which("ffmpeg"):
        f = settings.music_root / "Singles" / "Tone-Sine-WEB-FLAC-2020-GRP"
        f.mkdir()
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(f / "01-tone-sine.flac")], check=True)
        c = db.connect(settings.data_dir)
        scan_structure(c, settings.music_root, now=6000.0); scan_tags(c, settings.music_root); c.commit(); c.close()
        tid = user_client.get("/api/release-by-name", params={"name": f.name}).json()["tracks"][0]["id"]
        raw = user_client.get(f"/api/tracks/{tid}/stream?original=1", headers={"Range": "bytes=0-3"})
        assert raw.status_code == 206 and raw.content == b"fLaC" and raw.headers["content-type"] == "audio/flac"
        assert user_client.get(f"/api/tracks/{tid}/stream").headers["content-type"] == "audio/mpeg"


def test_chapters_tech_artist_years_and_activity(admin_client, user_client, library, settings):
    from app import cue
    text = 'PERFORMER "2ManyDJs"\nTITLE "Mix"\nFILE "01-a-trak--ibanez.mp3" MP3\n  TRACK 01 AUDIO\n    TITLE "Intro"\n    PERFORMER "2ManyDJs"\n' \
           '    INDEX 01 00:00:00\n  TRACK 02 AUDIO\n    TITLE "Mediate"\n    PERFORMER "INXS"\n    INDEX 00 01:50:00\n    INDEX 01 01:55:05\n' \
           '  TRACK 03 AUDIO\n    TITLE "Sans index"\n'
    parts = cue.parse(text)["01-a-trak--ibanez.mp3"]
    assert [(p["artist"], p["title"], round(p["start"], 2)) for p in parts] == [("2ManyDJs", "Intro", 0.0), ("INXS", "Mediate", 115.07)]
    assert cue.parse("n'importe quoi\n") == {}
    rel = user_client.get("/api/release-by-name", params={"name": A}).json()
    assert user_client.get(f"/api/releases/{rel['id']}/chapters").json() == {}          # pas de .cue : rien
    (settings.music_root / rel["path"] / "mix.cue").write_text(text)
    from app import db
    from app.scanner import _scan_cues
    c = db.connect(settings.data_dir)
    c.execute("UPDATE releases SET cue_done=NULL WHERE id=?", (rel["id"],)); c.commit()   # comme après un changement du dossier
    ch = user_client.get(f"/api/releases/{rel['id']}/chapters").json()                    # pas encore en base : lu dans le fichier
    assert [x["title"] for x in ch[str(rel["tracks"][0]["id"])]] == ["Intro", "Mediate"]
    _scan_cues(c, settings.music_root, lambda: False)                                     # le scan les met en base
    assert c.execute("SELECT COUNT(*) FROM chapters").fetchone()[0] == 2 and c.execute("SELECT cue_done FROM releases WHERE id=?", (rel["id"],)).fetchone()[0] == 1
    c.close()
    tid = rel["tracks"][0]["id"]
    assert [x["title"] for x in user_client.get(f"/api/tracks/{tid}/chapters").json()] == ["Intro", "Mediate"]
    assert user_client.get(f"/api/tracks/{rel['tracks'][1]['id']}/chapters").json() == []
    # recherche : un morceau joué dans un mix est trouvé par son chapitre, avec l'endroit où il commence
    hit = user_client.get("/api/tracks?q=inxs mediate").json()["items"]
    assert [x["id"] for x in hit] == [tid] and round(hit[0]["chapter"]["start"]) == 115 and hit[0]["chapter"]["artist"] == "INXS"
    assert "chapter" not in user_client.get("/api/tracks?q=ibanez").json()["items"][0]
    # position gardée dans une longue piste, par utilisateur
    assert user_client.get(f"/api/positions/{tid}").json() == {"pos": 0}
    assert user_client.put(f"/api/positions/{tid}", json={"pos": 2592.5}).status_code == 204
    assert user_client.get(f"/api/positions/{tid}").json() == {"pos": 2592.5} and admin_client.get(f"/api/positions/{tid}").json() == {"pos": 0}
    assert user_client.put(f"/api/positions/{tid}", json={"pos": 0}).status_code == 204 and user_client.get(f"/api/positions/{tid}").json() == {"pos": 0}
    assert user_client.put("/api/positions/99999", json={"pos": 5}).status_code == 204 and user_client.get("/api/positions/99999").json() == {"pos": 0}
    ch = user_client.get(f"/api/releases/{rel['id']}/chapters").json()
    assert list(ch) == [str(rel["tracks"][0]["id"])] and [c["title"] for c in ch[str(rel["tracks"][0]["id"])]] == ["Intro", "Mediate"]
    assert user_client.get("/api/releases/99999/chapters").status_code == 404
    # tracklist collée : remplace les chapitres de la piste, réservée à l'administrateur ; vide, elle les retire
    url, paste = f"/api/admin/tracks/{tid}/chapters", "[00:00] Sasha - Xpander\n[06:30] Bedrock - Heaven Scent\n"
    assert user_client.put(url, json={"text": paste}).status_code == 403
    assert admin_client.put(url, json={"text": "rien de minuté"}).status_code == 422
    assert admin_client.put(url, json={"text": paste}).json() == {"count": 1, "ignored": 1}   # 6:30 dépasse la piste de test
    assert admin_client.put(url, json={"text": "[10:00] A - B\n[12:00] C - D"}).status_code == 422  # tout dépasse
    c = db.connect(settings.data_dir); c.execute("UPDATE tracks SET duration=3600 WHERE id=?", (tid,)); c.commit(); c.close()
    # copie d'une page 1001Tracklists : temps seul, titre et label dessous ; au-delà d'une heure, ignoré
    copied = ("Mau P MERTHER Artwork\n25\n25:15\nMau P - MERTHER  DEFECTED\n820\nswiftacid69\n(74.1k)\n"
              "26\n28:32\nShakedown - At Night (Anyma Remix) DEFECTED/PANORAMA\n403\n33\n1:56:18\nA - B HIGHER LEVEL\n")
    assert admin_client.put(url, json={"text": copied}).json() == {"count": 2, "ignored": 1}
    assert [(x["artist"], x["title"], x["start"]) for x in user_client.get(f"/api/tracks/{tid}/chapters").json()] == \
        [("Mau P", "MERTHER", 1515), ("Shakedown", "At Night (Anyma Remix)", 1712)]
    from app import nfo
    assert [c["title"] for c in nfo.tracklist_1001("0:00\nGuy J - Metal Dreams LOST & FOUND\n5:00\nA - B")] == ["Metal Dreams", "B"]
    assert admin_client.put(url, json={"text": paste}).json() == {"count": 2, "ignored": 0}
    ch = user_client.get(f"/api/tracks/{tid}/chapters").json()
    assert [(x["artist"], x["start"]) for x in ch] == [("Sasha", 0), ("Bedrock", 390)]
    assert admin_client.put(url, json={"text": ""}).json() == {"count": 0, "ignored": 0} and user_client.get(f"/api/tracks/{tid}/chapters").json() == []
    assert admin_client.put("/api/admin/tracks/99999/chapters", json={"text": ""}).status_code == 404
    # page 1001Tracklists retenue pour la release : seulement une adresse de ce site, vide l'oublie
    u, page = f"/api/admin/releases/{rel['id']}/tracklist-url", "https://www.1001tracklists.com/tracklist/abc/camelphat.html"
    assert user_client.put(u, json={"url": page}).status_code == 403
    assert admin_client.put(u, json={"url": "https://evil.example/1001tracklists.com/x"}).status_code == 422
    assert admin_client.put(u, json={"url": page}).status_code == 204
    assert user_client.get(f"/api/releases/{rel['id']}").json()["tracklist_url"] == page
    assert admin_client.put(u, json={"url": ""}).status_code == 204 and user_client.get(f"/api/releases/{rel['id']}").json()["tracklist_url"] is None
    assert admin_client.put("/api/admin/releases/99999/tracklist-url", json={"url": ""}).status_code == 404
    assert admin_client.put(url, json={"text": "[00:00] 2ManyDJs - Intro\n[01:55] INXS - Mediate"}).json()["count"] == 2
    # page d'un artiste : les mixes où un chapitre est de lui, à la casse près, avec l'endroit où il commence
    hit = user_client.get("/api/tracks?mixes=inxs").json()["items"]
    assert [x["id"] for x in hit] == [tid] and hit[0]["chapter"]["title"] == "Mediate"
    assert user_client.get("/api/tracks?mixes=Personne").json()["items"] == []
    # détails techniques lus dans le fichier
    tech = user_client.get(f"/api/tracks/{rel['tracks'][0]['id']}/tech").json()
    assert tech["format"] == "MP3" and tech["sample_rate"] == 44100 and tech["bitrate"] == 128000 and tech["size"] > 0
    assert user_client.get("/api/tracks/99999/tech").status_code == 404
    # chronologie d'un artiste : ses releases par année
    assert user_client.get("/api/groups?by=year&artist=A-Trak").json() == [{"name": 2015, "releases": 1, "size": rel["size"]}]
    # journal : connexion, action d'administration réussie (pas l'échec), écoutes à la demande
    assert user_client.get("/api/admin/activity").status_code == 403
    assert admin_client.patch(f"/api/admin/releases/{rel['id']}", json={"genre": "Techno"}).status_code == 204
    assert admin_client.patch("/api/admin/releases/99999", json={"genre": "x"}).status_code == 404
    assert user_client.post(f"/api/history/{rel['tracks'][0]['id']}").status_code == 204
    log = admin_client.get("/api/admin/activity").json()["items"]
    assert [(x["user"], x["action"]) for x in log[:2]] == [("user", "Écoute"), ("admin", "Correction")] and log[1]["detail"] == A
    assert {x["action"] for x in log} >= {"Connexion", "Correction", "Écoute"} and [x["action"] for x in log].count("Correction") == 1
    assert "Écoute" not in {x["action"] for x in admin_client.get("/api/admin/activity?plays=0").json()["items"]}


def test_similar_follows_series_and_label_for_compilations(user_client, library, settings):
    from app import db
    from app.routes_library import _series
    assert _series("Global Underground 47 Joseph Capriati Montreal") == "Global Underground"
    assert _series("Kontor Top Of The Clubs Vol. 63") == "Kontor Top Of The Clubs" and _series("Hits Vol 3") == "Hits Vol"
    assert _series("Ibanez") is None and _series("Big Mix") is None and _series("Hed Kandi 2005") == "Hed Kandi" and _series(None) is None
    names = lambda rid: [x["name"] for x in user_client.get(f"/api/releases/{rid}/similar").json()]
    rel = {x["name"]: x for x in user_client.get("/api/releases").json()["items"]}
    va, b = rel["VA-Big_Mix-2CD-2003-GRP"]["id"], rel["Bicep-Glue-(NT123)-WEB-2017-PWT"]["id"]
    assert names(va) == []                                              # compilation sans série, label ni genre commun
    c = db.connect(settings.data_dir)
    c.execute("UPDATE releases SET title='Global Underground 47 Montreal' WHERE id=?", (va,))
    c.execute("UPDATE releases SET title='Global Underground 12 Ibiza' WHERE id=?", (b,)); c.commit()
    assert names(va) == ["Bicep-Glue-(NT123)-WEB-2017-PWT"]              # même série
    # page de la série : volumes dans l'ordre, numéros absents à partir de trois volumes, autre série écartée
    assert user_client.get(f"/api/releases/{va}").json()["series"] == "Global Underground"
    got = user_client.get("/api/series?name=global underground").json()
    assert [(x["id"], x["volume"]) for x in got["items"]] == [(b, 12), (va, 47)] and got["missing"] == []
    a = rel[A]["id"]
    c.execute("UPDATE releases SET title='Global Underground 010 Athens' WHERE id=?", (a,)); c.commit()
    got = user_client.get("/api/series?name=Global Underground").json()
    assert [x["volume"] for x in got["items"]] == [10, 12, 47] and got["missing"] == [11, *range(13, 47)]
    c.execute("UPDATE releases SET title='Global Underground Nubreed 8' WHERE id=?", (a,)); c.commit()
    assert [x["volume"] for x in user_client.get("/api/series?name=Global Underground").json()["items"]] == [12, 47]
    assert user_client.get("/api/series?name=Ibanez").json()["items"] == []
    c.execute("UPDATE releases SET title='Ibanez' WHERE id=?", (a,)); c.commit()
    c.execute("UPDATE releases SET title='Glue', label='Ninja Tune' WHERE id=?", (b,))
    c.execute("UPDATE releases SET label='Ninja Tune' WHERE id=?", (va,)); c.commit(); c.close()
    assert names(va) == ["Bicep-Glue-(NT123)-WEB-2017-PWT"]              # même label


def test_cover_search_proposes_signed_images_and_saves_the_chosen_one(admin_client, user_client, library, settings, monkeypatch):
    import io
    from PIL import Image
    from app import coversearch
    rid = user_client.get("/api/release-by-name", params={"name": A}).json()["id"]
    asked = []
    def fake(url, headers=None):
        asked.append(url)
        if "deezer" in url:
            return {"data": [{"cover_xl": "https://cdn.example/xl.jpg", "cover_medium": "https://cdn.example/m.jpg", "title": "Ibanez", "artist": {"name": "A-Trak"}}]}
        if "itunes" in url:
            raise OSError("panne")                                        # une source en panne ne bloque pas les autres
        assert headers == {"Authorization": "Discogs token=jeton"}
        if "release_title=Ibanez" not in url:   # titre avec suffixe, titre raccourci : rien ; la référence de catalogue trouve
            return {"results": [{"cover_image": "https://i.example/c.jpg", "thumb": "https://i.example/t"}] if "catno=BL-16188+X" in url else []}
        return {"results": [{"cover_image": "https://i.example/spacer.gif", "thumb": "https://i.example/s"},      # sans image
                            {"cover_image": "http://sans-https.example/a.jpg", "thumb": "https://i.example/t"},
                            {"cover_image": "https://i.example/a.jpg", "thumb": "https://i.example/t", "title": "A-Trak - Ibanez"}]}
    monkeypatch.setattr(coversearch, "_json", fake)
    assert [x["url"] for x in coversearch.candidates("A-Trak", "Ibanez", "jeton")] == ["https://cdn.example/xl.jpg", "https://i.example/a.jpg"]
    assert [x["url"] for x in coversearch.candidates("A-Trak", "Autre EP", "jeton", "A-Trak-Autre_EP-(BL-16188_X)-WEB-2008-GRP")][-1] == "https://i.example/c.jpg"
    assert [x for x in asked if "discogs" in x and "Autre" in x][-1].count("EP") == 0   # second essai sans « EP »
    assert not [x for x in coversearch.candidates("X", "Live", "jeton", "X-Live_(18-11-1995)-TAPE") if x["source"] == "Discogs"]  # une date n'est pas une référence
    asked.clear()
    assert user_client.get(f"/api/admin/releases/{rid}/cover/search").status_code == 403
    got = admin_client.get(f"/api/admin/releases/{rid}/cover/search").json()
    assert got["web"] is False and [x["source"] for x in got["items"]] == ["Deezer"] and len(asked) == 2 and "A-Trak" in asked[0]
    pick = {"url": got["items"][0]["url"], "sig": got["items"][0]["sig"]}
    buf = io.BytesIO(); Image.new("RGB", (40, 40), "red").save(buf, "PNG")
    monkeypatch.setattr(coversearch, "fetch", lambda url: buf.getvalue())
    post = lambda body: admin_client.post(f"/api/admin/releases/{rid}/cover/fetch", json=body).status_code
    assert post({"url": "https://ailleurs.example/x.jpg", "sig": pick["sig"]}) == 400     # adresse jamais proposée
    assert post(pick) == 204 and user_client.get(f"/api/releases/{rid}").json()["custom_cover"] is True
    monkeypatch.undo()
    # téléchargement : https, hôte public, jamais le serveur ni le réseau local
    assert not coversearch.public_host("127.0.0.1") and not coversearch.public_host("192.168.1.10") and not coversearch.public_host("localhost")
    for bad in ("http://example.com/a.jpg", "https://127.0.0.1/a.jpg", "file:///etc/passwd"):
        try:
            coversearch.fetch(bad); raise AssertionError(bad)
        except ValueError:
            pass
    assert admin_client.post(f"/api/admin/releases/{rid}/cover/fetch",
                             json={"url": "https://127.0.0.1/a.jpg", "sig": coversearch.sign(settings.secret_key, "https://127.0.0.1/a.jpg")}).status_code == 502


def test_similar_falls_back_to_the_set_performer_then_the_genre(user_client, library, settings):
    from app import db
    names = lambda rid: [x["name"] for x in user_client.get(f"/api/releases/{rid}/similar").json()]
    rel = {x["name"]: x for x in user_client.get("/api/releases").json()["items"]}
    va, a = rel["VA-Big_Mix-2CD-2003-GRP"]["id"], rel[A]["id"]
    c = db.connect(settings.data_dir)
    # set d'un festival : l'artiste connu est le festival, celui qui joue est dans le nom avant « _Live »
    c.execute("UPDATE releases SET name='Fest_2025-Bicep_Live-STREAM-08-16-2025-GRP', artist='Fest 2025', tag_artist=NULL,"
              " title='STREAM-08-16', genre='Hardcore', year=2025, label=NULL WHERE id=?", (va,)); c.commit()
    assert names(va) == ["Bicep-Glue-(NT123)-WEB-2017-PWT"]              # les releases de celui qui joue
    c.execute("UPDATE releases SET genre='Hardcore', year=1999 WHERE id=?", (a,)); c.commit()
    assert names(va) == ["Bicep-Glue-(NT123)-WEB-2017-PWT", A]           # puis le même genre, quelle que soit l'année


def test_a_meaningless_tag_artist_gives_way_to_the_release_name(user_client, library, settings):
    from app import db
    c = db.connect(settings.data_dir)
    c.execute("UPDATE releases SET tag_artist='[Notag]' WHERE name=?", (A,)); c.commit()
    db.categorize(c); c.commit()
    assert user_client.get("/api/release-by-name", params={"name": A}).json()["artist"] == "A-Trak"   # celui du nom
    assert not [g for g in user_client.get("/api/groups?by=artist").json() if g["name"] == "[Notag]"]


def test_dated_compilations_of_a_known_series_are_filed_like_the_series(user_client, library, settings):
    from app import db
    c = db.connect(settings.data_dir)
    one = lambda rid: user_client.get(f"/api/releases/{rid}").json()
    rel = {x["name"]: x for x in user_client.get("/api/releases").json()["items"]}
    a, b = rel[A]["id"], rel["Bicep-Glue-(NT123)-WEB-2017-PWT"]["id"]
    c.execute("UPDATE releases SET name='1999_-_Hed_kandi_-_Nu_Cool_Vol._2_[2CD]', artist='VA', tag_artist='Artist', title='Hed kandi', year=NULL, label=NULL WHERE id=?", (a,))
    c.execute("UPDATE releases SET name='2019 - Some Artist - An Album [2CD]', tag_artist=NULL WHERE id=?", (b,)); c.commit()
    before = dict(c.execute("SELECT artist, title, year FROM releases WHERE id=?", (b,)).fetchone())
    db.categorize(c); c.commit()
    got = one(a)
    assert (got["artist"], got["title"], got["year"], got["label"]) == ("VA", "Hed Kandi Nu Cool Vol. 2", 1999, "Hed Kandi Records")
    assert got["name"] == "Hed_Kandi_-_Nu_Cool_Vol._2"                     # nom affiché : « série - titre »
    names = lambda letter: [x["name"] for x in user_client.get("/api/releases", params={"letter": letter}).json()["items"]]
    assert names("H") == [got["name"]] and got["name"] not in names("V")   # initiale sans le « VA- »
    assert names("#") == ["2019 - Some Artist - An Album [2CD]"] and user_client.get("/api/releases?letter=ab").status_code == 422
    assert dict(c.execute("SELECT artist, title, year FROM releases WHERE id=?", (b,)).fetchone()) == before   # série inconnue : intacte


def test_a_last_segment_starting_with_an_underscore_is_not_a_group():
    from app.naming import group
    assert group("_Ballroom_Tunes_6") == ("P2P", None)        # fin d'un titre
    assert group("_XDS") == ("XDS", None) and group("AOV_INT") == ("AOV", None)


def test_a_tag_artist_wrapped_in_a_decorative_symbol_is_unwrapped(user_client, library, settings):
    from app import db
    from app.naming import unwrap
    assert unwrap("✖ Tristan Garner ✖") == "Tristan Garner" and unwrap("★★ X ★★") == "X"
    assert [unwrap(x) for x in ("A+", "200°", "Life+", "✖", "✖✖", None)] == ["A+", "200°", "Life+", "✖", "✖✖", None]
    c = db.connect(settings.data_dir)
    rid = user_client.get("/api/release-by-name", params={"name": A}).json()["id"]
    c.execute("UPDATE tracks SET artist='✖ A-Trak ✖' WHERE release_id=?", (rid,))
    c.execute("UPDATE releases SET tag_artist='✖ A-Trak ✖' WHERE id=?", (rid,)); c.commit()
    db.classify(c); c.commit()
    got = user_client.get(f"/api/releases/{rid}").json()
    assert got["artist"] == "A-Trak" and {t["artist"] for t in got["tracks"]} == {"A-Trak"}


def test_search_summary_counts_releases_by_category(user_client, library):
    rows = user_client.get("/api/release-summary").json()
    assert sum(r["releases"] for r in rows) == 3 and all(r["size"] > 0 for r in rows) and {r["name"] for r in rows} == {"Albums", "Singles"}
    one = user_client.get("/api/release-summary", params={"q": "Ibanez"}).json()
    assert len(one) == 1 and one[0]["releases"] == 1
    assert user_client.get("/api/release-summary", params={"q": "Ibanez", "category": "Introuvable"}).json() == []


def test_track_search_summary_counts_tracks_by_category(user_client, library):
    rows = user_client.get("/api/tracks", params={"q": "a", "summary": 1}).json()
    listed = user_client.get("/api/tracks", params={"q": "a", "limit": 500}).json()["items"]
    assert rows and sum(r["tracks"] for r in rows) == len(listed) and all(r["size"] > 0 for r in rows)
    assert user_client.get("/api/tracks", params={"summary": 1}).json() == []


def test_classify_rereads_titles_left_by_the_old_parser(tmp_path):
    import sqlite3
    from app import db
    from app.naming import parse_release_name
    name = "VA-La_Rocca_-_Ballroom_Tunes_6"
    assert parse_release_name(name, legacy=True)["title"] == "La Rocca"
    db.init(tmp_path)
    conn = db.connect(tmp_path)
    for path, title in (("a", "La Rocca"), ("b", "Corrigé à la main")):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, title)"
                     " VALUES (?,?,'','Compilations',0,0,1,0,0,'VA',?)", (path, name, title))
    db.classify(conn)
    assert [r[0] for r in conn.execute("SELECT title FROM releases ORDER BY path")] == ["La Rocca - Ballroom Tunes 6", "Corrigé à la main"]


def test_series_are_listed_from_three_volumes(user_client, settings):
    conn = db.connect(settings.data_dir)
    for i, t in enumerate(["Kontor Top Of The Clubs Vol 1", "Kontor Top Of The Clubs 2", "Kontor Top Of The Clubs Vol. 4",
                           "Other Series 1", "Other Series 2", "Seul"]):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, title)"
                     " VALUES (?,?,'','Compilations',0,0,10,0,0,'VA',?)", (f"s{i}", f"VA-{i}", t))
    conn.commit()
    assert user_client.get("/api/groups", params={"by": "series"}).json() == [{"name": "Kontor Top Of The Clubs", "releases": 3, "size": 30, "series": 1}]


def test_track_versions_share_artist_and_song(user_client, library, settings):
    conn = db.connect(settings.data_dir)
    one = conn.execute("SELECT id FROM tracks WHERE title='Ibanez'").fetchone()[0]
    rel = conn.execute("SELECT release_id FROM tracks WHERE title='Glue'").fetchone()[0]
    for title, artist in (("Ibanez (Club Mix)", "A-Trak feat. Someone"), ("Ibanez (Cover)", "Bicep"), ("Ibanezzz", "A-Trak")):
        conn.execute("INSERT INTO tracks(release_id, relpath, size, title, artist) VALUES (?,?,1,?,?)", (rel, title + ".mp3", title, artist))
    conn.commit()
    assert [t["title"] for t in user_client.get(f"/api/tracks/{one}/versions").json()["items"]] == ["Ibanez (Club Mix)"]
    assert user_client.get("/api/tracks/999999/versions").status_code == 404


def test_artist_info_gives_years_labels_partners_and_top(user_client, library, settings):
    conn = db.connect(settings.data_dir)
    rid, tid = conn.execute("SELECT release_id, id FROM tracks WHERE title='Ibanez'").fetchone()
    conn.execute("UPDATE releases SET label='Fool''s Gold' WHERE id=?", (rid,))
    conn.execute("INSERT INTO tracks(release_id, relpath, size, title, artist) VALUES (?,'x.mp3',1,'X','A-Trak feat. Andrew Wyatt')", (rid,))
    conn.execute("INSERT INTO plays(user_id, track_id, played_at) SELECT id, ?, 1 FROM users WHERE username='user'", (tid,))
    conn.commit()
    info = user_client.get("/api/artist-info", params={"name": "A-Trak"}).json()
    assert info["lists"]["releases"]["n"] == 1 and info["lists"]["releases"]["size"] > 0 and info["lists"]["mixes"] == {"n": 0, "size": 0}
    assert set(info["lists"]) == {"releases", "with", "appears", "mixes", "remixes"} and info["labels"] == [{"name": "Fool's Gold", "releases": 1}]
    assert info["with"] == [{"name": "Andrew Wyatt", "tracks": 1}] and [(x["id"], x["plays"]) for x in info["top"]] == [(rid, 1)]
    # carte des collaborations : A-Trak au centre, ses partenaires, et les liens entre eux
    conn.executemany("INSERT INTO tracks(release_id, relpath, size, title, artist) VALUES (?,'y.mp3',1,'Y',?)",
                     [(rid, "A-Trak & Duck Sauce"), (rid, "Andrew Wyatt vs Duck Sauce")])
    conn.commit()
    g = user_client.get("/api/artist-graph", params={"name": "A-Trak"}).json()
    names = [n["name"] for n in g["nodes"]]
    assert names[0] == "A-Trak" and set(names[1:]) == {"Andrew Wyatt", "Duck Sauce"}
    assert sorted(e[:2] for e in g["edges"]) == [[0, 1], [0, 2], [1, 2]]


def test_tag_that_adds_a_mention_to_the_name_artist_is_dropped():
    from app import artists
    pairs = {1: ("Daft Punk", "Daft Punk - Live"), 2: ("Daft Punk", "Daft Punk [BMi D0MiNAti0N]"), 3: ("Daft Punk", "Daft Punk"),
             4: ("VA", "Bob Sinclar - Live")}  # un autre artiste que celui du nom : gardé
    assert artists._step(pairs, {}) == {1: ("Daft Punk", None), 2: ("Daft Punk", None), 3: ("Daft Punk", "Daft Punk"),
                                         4: ("VA", "Bob Sinclar - Live")}


def test_series_missing_suggest_and_bpm_filter(user_client, library, settings):
    conn = db.connect(settings.data_dir)
    for i, t in enumerate(["Serious Beats 1", "Serious Beats 2", "Serious Beats 5"]):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, title, label)"
                     " VALUES (?,?,'','Compilations',0,0,10,0,0,'VA',?,'Serious Label')", (f"m{i}", f"VA-m{i}", t))
    conn.execute("UPDATE tracks SET bpm=128 WHERE title='Ibanez'")
    conn.commit()
    assert user_client.get("/api/series-missing").json() == [{"name": "Serious Beats", "releases": 3, "missing": [3, 4]}]
    s = user_client.get("/api/suggest", params={"q": "serious"}).json()
    assert s["series"] == [{"name": "Serious Beats", "releases": 3}] and s["labels"] == [{"name": "Serious Label", "releases": 3}]
    assert user_client.get("/api/suggest", params={"q": "trak"}).json()["artists"][0]["name"] == "A-Trak"
    got = user_client.get("/api/tracks", params={"q": "ibanez", "bpm_min": 120, "bpm_max": 130}).json()["items"]
    assert [(t["title"], t["bpm"]) for t in got] == [("Ibanez", 128.0)]


def test_admin_suggests_merges_and_clears_transcode_cache(admin_client, settings):
    conn = db.connect(settings.data_dir)
    for i, (artist, label) in enumerate([("Prodigy", "Yellow Productions"), ("Prodigy", "Yellow Productions"), ("The Prodigy", "Yellow"),
                                         ("Autre", "Bits & Pieces"), ("Autre", "Bits And Pieces"), ("Autre", "Bits & Pieces")]):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, label)"
                     " VALUES (?,?,'','Singles',0,0,1,0,0,?,?)", (f"g{i}", f"g{i}", artist, label))
    conn.commit()
    s = admin_client.get("/api/admin/suggestions").json()
    assert s["artists"] == [{"alias": "The Prodigy", "releases": 1, "target": "Prodigy", "target_releases": 2}]
    assert {(x["alias"], x["target"]) for x in s["labels"]} == {("Yellow", "Yellow Productions"), ("Bits And Pieces", "Bits & Pieces")}
    cache = settings.data_dir / "transcode"
    cache.mkdir()
    (cache / "1-1.mp3").write_bytes(b"x" * 10)
    assert admin_client.get("/api/admin/overview").json()["transcode_size"] == 10
    assert admin_client.delete("/api/admin/transcode", headers={"X-CSRF": "1"}).status_code == 204 and not list(cache.iterdir())


def test_remixes_of_an_artist_and_exact_cover_match(user_client, library, settings):
    from app import artists, coversearch
    assert artists.remixed("Crazy (Axwell Remix)", "Axwell") and artists.remixed("Crazy [Axwell & Ingrosso Dub]", "Axwell")
    assert not artists.remixed("Axwell Mix", "Axwell") and not artists.remixed("Crazy (Maxwell Remix)", "Axwell")
    conn = db.connect(settings.data_dir)
    rel = conn.execute("SELECT release_id FROM tracks WHERE title='Glue'").fetchone()[0]
    conn.execute("INSERT INTO tracks(release_id, relpath, size, title, artist) VALUES (?, 'r.mp3', 7, 'Glue (A-Trak Remix)', 'Bicep')", (rel,))
    conn.commit()
    assert [t["title"] for t in user_client.get("/api/tracks", params={"remixes": "A-Trak"}).json()["items"]] == ["Glue (A-Trak Remix)"]
    assert user_client.get("/api/artist-info", params={"name": "A-Trak"}).json()["lists"]["remixes"] == {"n": 1, "size": 7}
    assert coversearch.exact("Bob Sinclar", "Love Generation", "Bob Sinclar (2) - Love Génération!")
    assert coversearch.exact("VA", "Big Mix", "Various - Big Mix") and not coversearch.exact("VA", "Big Mix", "Someone - Big Mix")
    assert not coversearch.exact("Bob Sinclar", "Love Generation", "Bob Sinclar - Love Generation (Remixes)")


def test_genre_guess_group_info_and_track_artist_case(admin_client, settings):
    conn = db.connect(settings.data_dir)
    rows = [("Bob", "House", "Yellow", "GRP"), ("Bob", "House", "Yellow", "GRP"), ("Bob", "Techno", "Yellow", "XYZ"), ("Bob", None, None, "GRP"),
            ("VA", "Pop", None, "GRP"), ("VA", "Pop", None, "GRP"), ("VA", None, None, "GRP"), ("Seul", None, "Yellow", "GRP")]
    for i, (artist, genre, label, grp) in enumerate(rows):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, genre, label, grp, year)"
                     " VALUES (?,?,'','Singles',0,0,5,1,0,?,?,?,?,?)", (f"q{i}", f"q{i}", artist, genre, label, grp, 2000 + i))
        conn.execute("INSERT INTO tracks(release_id, relpath, size, artist) SELECT id, 'a.mp3', 1, ? FROM releases WHERE path=?",
                     ("AXWELL" if i else "Axwell", f"q{i}"))
    conn.commit()
    assert admin_client.get("/api/admin/quality").json()["no_genre"] == 3
    g = admin_client.get("/api/admin/genres/guess").json()  # Bob : House domine ; Seul : le label Yellow ; VA : rien
    assert g["count"] == 2 and {x["genre"] for x in g["sample"]} == {"House"}
    assert admin_client.post("/api/admin/genres/guess", headers={"X-CSRF": "1"}).status_code == 204
    assert admin_client.get("/api/admin/quality").json()["no_genre"] == 1
    info = admin_client.get("/api/group-info", params={"by": "label", "name": "Yellow"}).json()
    assert (info["n"], info["first"], info["last"]) == (4, 2000, 2007) and info["artists"][0] == {"name": "Bob", "releases": 3}
    assert info["others"] == [{"name": "GRP", "releases": 3}, {"name": "XYZ", "releases": 1}]
    assert sum(c["releases"] for c in info["categories"]) == 4 and sum(c["size"] for c in info["categories"]) == 20
    year = admin_client.get("/api/group-info", params={"by": "year", "name": "2004"}).json()  # page d'une année
    assert year["n"] == 1 and year["others"] == [] and year["categories"][0]["releases"] == 1
    db.merge_track_artists(conn)
    assert [r[0] for r in conn.execute("SELECT DISTINCT artist FROM tracks WHERE artist LIKE 'axwell'")] == ["Axwell"]  # la mixte l'emporte


def test_series_sharing_their_first_words_form_a_family(user_client, settings):
    conn = db.connect(settings.data_dir)
    titles = [f"Hed Kandi Beach House {i}" for i in (1, 2, 4)] + [f"Hed Kandi Nu Cool {i}" for i in (1, 2, 3)] + [f"Serious Beats {i}" for i in (1, 2, 3)]
    for i, t in enumerate(titles):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, title)"
                     " VALUES (?,?,'','Compilations',0,0,10,0,0,'VA',?)", (f"f{i}", f"VA-f{i}", t))
    conn.commit()
    rows = {g["name"]: g for g in user_client.get("/api/groups", params={"by": "series"}).json()}
    assert rows == {"Hed Kandi": {"name": "Hed Kandi", "releases": 6, "size": 60, "series": 2},
                    "Serious Beats": {"name": "Serious Beats", "releases": 3, "size": 30, "series": 1}}
    fam = user_client.get("/api/series", params={"name": "Hed Kandi"}).json()
    assert [(x["series"], x["volume"]) for x in fam["items"]] == [("Hed Kandi Beach House", 1), ("Hed Kandi Beach House", 2),
        ("Hed Kandi Beach House", 4), ("Hed Kandi Nu Cool", 1), ("Hed Kandi Nu Cool", 2), ("Hed Kandi Nu Cool", 3)]
    assert fam["subs"] == [{"name": "Hed Kandi Beach House", "releases": 3, "missing": [3]}, {"name": "Hed Kandi Nu Cool", "releases": 3, "missing": []}]
    one = user_client.get("/api/series", params={"name": "Hed Kandi Beach House"}).json()
    assert len(one["items"]) == 3 and one["missing"] == [3] and one["subs"] == []


def test_series_rules_genre_families_plays_and_nfo_search(admin_client, library, settings):
    from app import scanner
    conn = db.connect(settings.data_dir)
    titles = [f"Hed Kandi Beach House {i}" for i in (1, 2, 3)] + [f"Hed Kandi Nu Cool {i}" for i in (1, 2, 3)] + [f"Serious Beats {i}" for i in (1, 2, 3)]
    for i, t in enumerate(titles):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, title, genre)"
                     " VALUES (?,?,'','Compilations',0,0,10,0,0,'VA',?,?)", (f"r{i}", f"VA-r{i}", t, "Deep House" if i % 2 else "House"))
    conn.commit()
    series = lambda: {g["name"]: g["series"] for g in admin_client.get("/api/groups", params={"by": "series"}).json()}
    put = lambda name, family: admin_client.put("/api/admin/series/rules", json={"name": name, "family": family}, headers={"X-CSRF": "1"}).status_code
    assert series() == {"Hed Kandi": 2, "Serious Beats": 1}
    assert put("Serious Beats", "Hed Kandi") == 204 and series() == {"Hed Kandi": 3}          # rattachée
    assert put("Hed Kandi Nu Cool", "") == 204 and series() == {"Hed Kandi": 2, "Hed Kandi Nu Cool": 1}  # gardée à part
    assert put("Hed Kandi", "") == 204 and len(series()) == 3 and put(" ", "x") == 400         # famille défaite
    # tout ce qui commence par Hed, sauf les séries qui ont leur propre règle (à part, ou rattachée ailleurs)
    assert put("Hed", "Hed") == 204 and series() == {"Hed": 1, "Hed Kandi": 1, "Hed Kandi Nu Cool": 1}
    assert admin_client.delete("/api/admin/series/rules", params={"name": "Hed"}, headers={"X-CSRF": "1"}).status_code == 204
    assert admin_client.delete("/api/admin/series/rules", params={"name": "Hed Kandi"}, headers={"X-CSRF": "1"}).status_code == 204
    # genres : « Deep House » rejoint « House », la page du genre donne les deux
    genres = {g["name"]: g for g in admin_client.get("/api/groups", params={"by": "genre"}).json()}
    assert genres["House"]["genres"] == 2 and "Deep House" not in genres
    info = admin_client.get("/api/group-info", params={"by": "genre", "name": "House"}).json()
    assert [m["name"] for m in info["members"]] == ["House", "Deep House"] and info["n"] == sum(m["releases"] for m in info["members"])
    assert admin_client.get("/api/group-info", params={"by": "genre", "name": "House", "sub": "Deep House"}).json()["n"] == 4
    # écoutes : compteur de la fiche, tri par écoutes, tri d'un artiste par catégorie
    rid, tid = conn.execute("SELECT release_id, id FROM tracks WHERE title='Glue'").fetchone()
    conn.execute("INSERT INTO plays(user_id, track_id, played_at) SELECT id, ?, 50 FROM users", (tid,))
    conn.commit()
    d = admin_client.get(f"/api/releases/{rid}").json()
    assert (d["plays"], d["last_played"]) == (1, 50)
    assert admin_client.get("/api/releases", params={"sort": "plays", "dir": "desc"}).json()["items"][0]["id"] == rid
    kinds = [x["category"] for x in admin_client.get("/api/releases", params={"sort": "kind", "limit": 100}).json()["items"]]
    assert kinds == sorted(kinds, key=lambda c: ("album" not in c.lower(), "single" not in c.lower(), "compil" not in c.lower()))
    # NFO : le texte est indexé au scan, la recherche nfo=1 le trouve, la recherche par nom non
    nfo_rid = conn.execute("SELECT id FROM releases WHERE has_nfo=1").fetchone()[0]
    scanner._scan_nfo_text(conn, settings.music_root, lambda: False)
    assert [x["id"] for x in admin_client.get("/api/releases", params={"q": "ascii", "nfo": 1}).json()["items"]] == [nfo_rid]
    assert admin_client.get("/api/releases", params={"q": "ascii"}).json()["items"] == []
    assert admin_client.get("/api/release-summary", params={"q": "ascii", "nfo": 1}).json()[0]["releases"] == 1


def test_appearances_list_names_the_artist_tracks(user_client, library, settings):
    conn = db.connect(settings.data_dir)
    rid = conn.execute("SELECT release_id FROM tracks WHERE title='Glue'").fetchone()[0]
    conn.execute("INSERT INTO tracks(release_id, relpath, size, title, artist) VALUES (?, 'g.mp3', 1, 'Guest Track', 'A-Trak')", (rid,))
    conn.commit()
    items = user_client.get("/api/releases", params={"appears": "A-Trak"}).json()["items"]
    assert [(x["id"], x["by_artist"], x["by"]) for x in items] == [(rid, "A-Trak", ["Guest Track"])]
    assert "by" not in user_client.get("/api/releases").json()["items"][0]


def test_search_title_drops_disc_count_and_nfo_tracklist_gives_chapters(app, settings):
    from app import coversearch, nfo, scanner
    assert [coversearch.clean_title(t) for t in ("Mystery Land 2010-2CD", "Best Of (3CD)", "Album CD1", "CD", "Plain")] == \
        ["Mystery Land 2010", "Best Of", "Album", "CD", "Plain"]
    assert coversearch.exact("VA", "Mystery Land 2010-2CD", "Various - Mystery Land 2010")
    text = """[ Tracklist ]
CD 1/2
1.  An21 & MaxVangeli - Swedish Beauty          4:00
2.  Sander van Doorn - Reach Out                4:02
4.  Tommyboy & Agebeat Pres. Crazibiza - Spinning Around   3:37
    (Tommyboy Remix)
CD 2/2
1.  A - B    5:00
2.  C - D    6:00
"""
    d1, d2 = nfo.tracklist(text)
    assert [(c["artist"], c["start"]) for c in d1] == [("An21 & MaxVangeli", 0), ("Sander van Doorn", 240), ("Tommyboy & Agebeat Pres. Crazibiza", 482)]
    assert d1[2]["title"] == "Spinning Around (Tommyboy Remix)" and [c["start"] for c in d2] == [0, 300]
    assert [c["start"] for c in nfo.tracklist("[00:00] A - B\n[03:30] C - D\n[10:05] E - F")[0]] == [0, 210, 605]
    # formats des .txt de mixes : numéro puis début, début suivi d'un tiret
    assert [c["start"] for c in nfo.tracklist("01. [00:00] A - B\n02. [05:30] C - D")[0]] == [0, 330]
    assert [(c["artist"], c["start"]) for c in nfo.tracklist("00:00 - A - B\n1:02:10 - C - D")[0]] == [("A", 0), ("C", 3730)]
    assert nfo.release_date("Diffusé le 12/03/2010") == nfo.release_date("Date : 12/03/2010") == nfo.release_date("Rel date: 2010-03-12") is not None
    conn = db.connect(settings.data_dir)
    rid = conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo)"
                       " VALUES ('m', 'm', '', 'Compilations', 0, 0, 1, 2, 1)").lastrowid
    for disc, length in ((1, 720), (2, 660)):
        conn.execute("INSERT INTO tracks(release_id, relpath, disc, size, duration) VALUES (?, ?, ?, 1, ?)", (rid, f"cd{disc}.mp3", disc, length))
    scanner._nfo_chapters(conn, rid, text)
    assert conn.execute("SELECT COUNT(*) FROM chapters").fetchone()[0] == 5
    scanner._nfo_chapters(conn, rid, text)  # déjà des chapitres : rien de plus
    assert conn.execute("SELECT COUNT(*) FROM chapters").fetchone()[0] == 5


def test_artist_photo_is_taken_from_the_first_matching_result(app, user_client, admin_client, settings, monkeypatch):
    import io
    from PIL import Image
    from app import coversearch
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "red").save(buf, "JPEG")
    monkeypatch.setattr(coversearch, "artist_photos", lambda name: [{"url": "https://x/a.jpg", "thumb": "t", "title": "Bob Sinclar & Co"},
                                                                    {"url": "https://x/b.jpg", "thumb": "t", "title": "bob sinclar"}])
    got = []
    monkeypatch.setattr(coversearch, "fetch", lambda url: got.append(url) or buf.getvalue())
    c = db.connect(settings.data_dir)
    for i, (artist, label) in enumerate([("Bob Sinclar", None), ("Personne", None), ("X", "Defected Records")]):
        c.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, label)"
                  " VALUES (?,?,'','Singles',0,0,1,0,0,?,?)", (f"p{i}", f"p{i}", artist, label))
    c.commit()
    photo = lambda name, kind="artist": user_client.get("/api/photo", params={"kind": kind, "name": name}).status_code
    assert photo("Inconnu Absolu") == 404 and photo("Label Absent", "label") == 404  # absent de la base : rien n'est cherché
    assert photo("Bob Sinclar") == 200 and got == ["https://x/b.jpg"]
    assert photo("VA") == 404 and len(got) == 1
    assert photo("Personne") == 200 and got[-1] == "https://x/a.jpg"  # aucun au même nom : la première proposée
    # rien de proposé (panne passagère, nom inconnu) : fichier vide, nouvel essai au bout d'une semaine
    import os, time as _t
    from app.routes_library import photo_path
    monkeypatch.setattr(coversearch, "artist_photos", lambda name: [])
    c.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist)"
              " VALUES ('p9','p9','','Singles',0,0,1,0,0,'Plus Tard')"); c.commit()
    assert photo("Plus Tard") == 404
    monkeypatch.setattr(coversearch, "artist_photos", lambda name: [{"url": "https://x/c.jpg", "thumb": "t", "title": "Plus Tard"}])
    assert photo("Plus Tard") == 404  # moins d'une semaine : pas de nouvelle recherche
    old = _t.time() - 8 * 86400
    os.utime(photo_path(settings.data_dir, "artist", "Plus Tard"), (old, old))
    assert photo("Plus Tard") == 200 and got[-1] == "https://x/c.jpg"
    monkeypatch.setattr(coversearch, "artist_photos", lambda name: [{"url": "https://x/a.jpg", "thumb": "t", "title": "Bob Sinclar & Co"},
                                                                    {"url": "https://x/b.jpg", "thumb": "t", "title": "bob sinclar"}])
    n = len(got)
    assert admin_client.delete("/api/admin/photo", params={"kind": "artist", "name": "Bob Sinclar"}, headers={"X-CSRF": "1"}).status_code == 204
    p = photo_path(settings.data_dir, "artist", "Bob Sinclar"); os.utime(p, (old, old))
    assert photo("Bob Sinclar") == 404 and len(got) == n  # retirée : pas remise, même au bout d'une semaine
    # label : Discogs, avec un jeton ; « Defected Records » et « Defected (2) » désignent le même label
    monkeypatch.setattr(coversearch, "label_photos", lambda name, token: [{"url": "https://x/l.jpg", "thumb": "t", "title": "Defected"}])
    assert photo("Defected Records", "label") == 404  # sans jeton : pas de recherche
    app.state.settings = app.state.settings.__class__(**{**app.state.settings.__dict__, "discogs_token": "t"})
    assert photo("Defected Records", "label") == 200 and got[-1] == "https://x/l.jpg"


def test_artist_page_ignores_case_and_caps_lock_spellings_merge(user_client, library, settings):
    from app import artists
    rid = user_client.get("/api/releases", params={"artist": "A-TRAK"}).json()["items"]
    assert len(rid) == 1 and user_client.get("/api/artist-info", params={"name": "a-trak"}).json()["name"] == "A-Trak"
    pairs = {1: ("BOB SINCLAR", None), 2: ("BOB SINCLAR", None), 3: ("Bob Sinclar", None)}
    assert {v[0] for v in artists._step(pairs, {}).values()} == {"Bob Sinclar"}
    conn = db.connect(settings.data_dir)
    rel = conn.execute("SELECT release_id FROM tracks LIMIT 1").fetchone()[0]
    for a in ("CUTEE B.", "CUTEE B.", "Cutee B."):
        conn.execute("INSERT INTO tracks(release_id, relpath, size, artist) VALUES (?, 'c.mp3', 1, ?)", (rel, a))
    db.merge_track_artists(conn)
    assert [r[0] for r in conn.execute("SELECT DISTINCT artist FROM tracks WHERE artist LIKE 'cutee b.'")] == ["Cutee B."]


def test_category_counts_of_a_label_or_a_group(user_client, library, settings):
    conn = db.connect(settings.data_dir)
    conn.execute("UPDATE releases SET label='Tiger Records'")
    conn.commit()
    rows = user_client.get("/api/groups", params={"by": "category", "label": "Tiger Records"}).json()
    assert sum(r["releases"] for r in rows) == 3
    assert user_client.get("/api/groups", params={"by": "category", "grp": "WUS"}).json()[0]["releases"] == 1


def test_lowercase_only_artist_gets_capitals(user_client, library, settings):
    conn = db.connect(settings.data_dir)
    rel = conn.execute("SELECT release_id FROM tracks LIMIT 1").fetchone()[0]
    conn.execute("INSERT INTO tracks(release_id, relpath, size, artist) VALUES (?, 's.mp3', 1, 'soul vision')", (rel,))
    db.merge_track_artists(conn)
    assert conn.execute("SELECT COUNT(*) FROM tracks WHERE artist='Soul Vision'").fetchone()[0] == 1
    assert user_client.get("/api/artist-info", params={"name": "soul vision"}).json()["name"] == "Soul Vision"


def test_titles_gather_every_version_of_a_song(user_client, library, settings):
    conn = db.connect(settings.data_dir)
    rel = conn.execute("SELECT release_id FROM tracks WHERE title='Glue'").fetchone()[0]
    conn.execute("INSERT INTO tracks(release_id, relpath, size, title, artist) VALUES (?, 'g2.mp3', 5, 'Glue (Dub)', 'Bicep')", (rel,))
    conn.commit()
    rows = {r["name"]: r for r in user_client.get("/api/titles").json()}
    assert rows["Glue"]["releases"] == 2 and "Ibanez Dub" not in rows
    assert user_client.get("/api/titles", params={"song": "glue"}).json()[0]["releases"] == 2
    assert sorted(t["title"] for t in user_client.get("/api/tracks", params={"song": "Glue"}).json()["items"]) == ["Glue", "Glue (Dub)"]
    assert user_client.get("/api/titles", params={"category": "Albums"}).json() == []


def test_titles_join_after_a_dash_strip_leading_signs_merge_by_hand_and_shuffle(admin_client, library, settings):
    conn = db.connect(settings.data_dir)
    rel = conn.execute("SELECT release_id FROM tracks WHERE title='Glue'").fetchone()[0]
    for t in ("Glue - Club Mix", "_Glue", "....Glue (Dub)", "Glue 2009", "Glue 2009"):
        conn.execute("INSERT INTO tracks(release_id, relpath, size, title, artist) VALUES (?, 'x.mp3', 1, ?, 'Bicep')", (rel, t))
    conn.commit()
    rows = {r["name"]: r["releases"] for r in admin_client.get("/api/titles").json()}
    assert rows["Glue"] == 4 and rows["Glue 2009"] == 2
    assert admin_client.put("/api/admin/titles/aliases", json={"alias": "Glue 2009", "target": "Glue"}, headers={"X-CSRF": "1"}).status_code == 204
    rows = {r["name"]: r["releases"] for r in admin_client.get("/api/titles").json()}
    assert rows == {**{k: v for k, v in rows.items() if k != "Glue"}, "Glue": 6} and "Glue 2009" not in rows
    assert len(admin_client.get("/api/tracks", params={"song": "Glue"}).json()["items"]) == 6
    assert {t["title"] for t in admin_client.get("/api/mix", params={"song": "glue", "limit": 50}).json()["items"]} >= {"Glue", "Glue 2009"}
    assert admin_client.delete("/api/admin/titles/aliases", params={"alias": "Glue 2009"}, headers={"X-CSRF": "1"}).status_code == 204
    ids = [rel]
    assert {t["release_id"] for t in admin_client.get("/api/mix", params={"release": ids}).json()["items"]} == {rel}


def test_nfo_tracklist_names_tracks_without_tags(app, settings):
    from app import nfo, scanner
    text = "01. Alpha - One\n02. Beta - Two\n    (Club Mix)\n05. Stray - Line\n"
    assert nfo.track_names(text) == [{"artist": "Alpha", "title": "One"}, {"artist": "Beta", "title": "Two (Club Mix)"}]
    conn = db.connect(settings.data_dir)
    rid = conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo)"
                       " VALUES ('n', 'n', '', 'Singles', 0, 0, 1, 2, 1)").lastrowid
    for i in (1, 2):
        conn.execute("INSERT INTO tracks(release_id, relpath, size) VALUES (?, ?, 1)", (rid, f"0{i}.mp3"))
    scanner._nfo_titles(conn, rid, text)
    assert [tuple(r) for r in conn.execute("SELECT artist, title FROM tracks WHERE release_id=? ORDER BY relpath", (rid,))] == \
        [("Alpha", "One"), ("Beta", "Two (Club Mix)")]


def test_tracks_of_a_title_are_grouped_by_artist_and_sortable(user_client, library, settings):
    from app import artists
    assert artists.group_key("Axwell /\\ Ingrosso") == artists.group_key("Axwell and Ingrosso") == artists.group_key("Axwell & Ingrosso") == "axwellingrosso"
    assert artists.group_key("Funkstar De Luxe") == artists.group_key("Funkstar Deluxe")
    conn = db.connect(settings.data_dir)
    rel = conn.execute("SELECT release_id FROM tracks WHERE title='Glue'").fetchone()[0]
    for a, br in (("Zed", 128000), ("Axwell and Ingrosso", 320000), ("Axwell /\\ Ingrosso", 192000)):
        conn.execute("INSERT INTO tracks(release_id, relpath, size, title, artist, bitrate) VALUES (?, 'g.mp3', 1, 'Glue', ?, ?)", (rel, a, br))
    conn.commit()
    got = lambda **p: [t["artist"] for t in user_client.get("/api/tracks", params={"song": "Glue", **p}).json()["items"]]
    assert got()[:2] == ["Axwell /\\ Ingrosso", "Axwell and Ingrosso"] or got()[:2] == ["Axwell and Ingrosso", "Axwell /\\ Ingrosso"]
    assert got()[-1] == "Zed" and got(sort="bitrate", dir="desc")[0] == "Axwell and Ingrosso"


def test_library_extras_counts_enrichments(admin_client, library, settings):
    conn = db.connect(settings.data_dir)
    conn.execute("UPDATE tracks SET bpm=124 WHERE title='Glue'")
    conn.commit()
    x = admin_client.get("/api/admin/library/extras").json()
    assert x["bpm"] == 1 and x["tracks"] >= 3 and x["bpm_ranges"] == [{"name": 120, "n": 1}]
    assert {"titles", "series", "families", "artist_photos", "label_logos", "top_titles", "top_series"} <= set(x)



def test_audit_fixes_body_limit_cross_site_busy_superscript_and_signatures(admin_client, user_client, library, settings, monkeypatch):
    from app import artists, coversearch, routes_media
    # SEC-05 : corps trop gros refusé avant lecture, longueur invalide refusée
    r = admin_client.post("/api/login", content=b"x" * (1024 * 1024 + 10), headers={"X-CSRF": "1", "Content-Type": "application/json"})
    assert r.status_code == 413
    rid = db.connect(settings.data_dir).execute("SELECT id FROM releases LIMIT 1").fetchone()[0]
    assert admin_client.put(f"/api/admin/releases/{rid}/cover", content=b"x", headers={"X-CSRF": "1", "Content-Length": "abc"}).status_code == 400
    # SEC-07 : requête venue d'un autre site refusée, même en GET
    assert user_client.get("/api/me", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert user_client.get("/api/me", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    # SEC-02 : calcul déjà en cours -> 503 rapide, la santé répond toujours
    monkeypatch.setattr(routes_media, "LOCK_WAIT", 0.05)
    routes_media._wave_lock.acquire()
    try:
        tid = db.connect(settings.data_dir).execute("SELECT id FROM tracks LIMIT 1").fetchone()[0]
        assert user_client.get(f"/api/tracks/{tid}/waveform").status_code == 503
        assert user_client.get("/api/health").status_code == 200
    finally:
        routes_media._wave_lock.release()
    # SEC-09 : signature d'une proposition à durée limitée, port autre que 443 refusé
    sig = coversearch.sign("k" * 40, "https://a/b.jpg", now=1000)
    assert coversearch.check("k" * 40, "https://a/b.jpg", sig, now=1500) and not coversearch.check("k" * 40, "https://a/b.jpg", sig, now=5000)
    assert not coversearch.check("k" * 40, "https://a/c.jpg", sig, now=1500)
    for bad in ("https://example.com:8443/a.jpg", "http://example.com/a.jpg", "https://127.0.0.1/a.jpg"):
        try:
            coversearch.fetch(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    # BUG-01 : « ² » n'est pas un numéro, ponctuation seule sans parcours complet
    c = db.connect(settings.data_dir)
    for i in range(3):
        c.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, title)"
                  " VALUES (?,?,'','Compilations',0,0,1,0,0,'VA','Pure Trance ²')", (f"t{i}", f"t{i}"))
    c.commit()
    assert user_client.get("/api/groups", params={"by": "series"}).status_code == 200
    assert user_client.get("/api/series", params={"name": "Pure Trance"}).status_code == 200
    assert user_client.get("/api/tracks", params={"remixes": "!!!"}).json()["items"] == []
    assert not artists.remixed("Crazy (!!! Remix)", "!!!") and not artists.collab("A_Feat_B", "...")


def test_festivals_group_live_sets_by_festival_then_year(user_client, settings):
    conn = db.connect(settings.data_dir)
    sets = [("Tomorrowland_2013-Armin-SAT-2013-G", 2013, "Live And Radio"), ("Hardwell-Live_at_Tomorrowland_2014-STREAM-2014-G", 2014, "Live And Radio"),
            ("Afrojack-Live_at_Ultra_Music_Festival_2015_(Miami)-STREAM-2015-G", 2015, "Live And Radio"),
            ("Bob-Live_at_INOX_Electronique_Festival_(Fun_Radio)-FM-2007-G", 2007, "Live And Radio"),
            ("Guetta-Live_at_INOX_Electronic_Festival_(Toulouse)-FM-2009-G", 2009, "Live And Radio"),
            ("Armin-A_State_of_Trance_1100-SAT-2022-G", 2022, "Live And Radio"),
            ("VA-Tomorrowland_2013-2CD-2013-G", 2013, "Compilations")]  # hors Live & Radio : ignorée
    for i, (name, year, cat) in enumerate(sets):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, year)"
                     " VALUES (?,?,'',?,0,0,10,0,0,?)", (f"f{i}", name, cat, year))
    conn.commit()
    got = {f["name"]: (f["sets"], f["first"], f["last"]) for f in user_client.get("/api/festivals").json()}
    assert got == {"Tomorrowland": (2, 2013, 2014), "Ultra Music Festival": (1, 2015, 2015),
                   "INOX Electronique Festival": (2, 2007, 2009)}  # à égalité, la graphie la plus longue
    page = user_client.get("/api/festival", params={"name": "inox electronic festival"}).json()
    assert [x["fyear"] for x in page["items"]] == [2009, 2007]  # année de la release quand le nom n'en donne pas
    assert user_client.get("/api/festival", params={"name": "Inconnu"}).status_code == 404
    # dossier d'événement aux sets en vrac, un fichier par set : chacun compte, au même niveau que les autres
    conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, year)"
                 " VALUES ('bulk','-=_INOX_Electronique_Festival_2012_=-','','Live And Radio',0,0,30,2,0,2012)")
    rid = conn.execute("SELECT id FROM releases WHERE path='bulk'").fetchone()[0]
    conn.executemany("INSERT INTO tracks(release_id, relpath, size, title) VALUES (?,?,15,?)", [(rid, "b.mp3", "B"), (rid, "a.mp3", "A")])
    conn.commit()
    got = {f["name"]: f["sets"] for f in user_client.get("/api/festivals").json()}
    assert got["INOX Electronique Festival"] == 4
    page = user_client.get("/api/festival", params={"name": "INOX Electronique Festival"}).json()
    assert page["items"][0]["fyear"] == 2012 and [t["title"] for t in page["items"][0]["sets"]] == ["A", "B"]
    assert "sets" not in page["items"][1]
    # depuis la page d'un artiste : ses sets seulement, y compris sa piste dans le dossier en vrac
    conn.execute("UPDATE tracks SET artist='Bob' WHERE release_id=? AND title='A'", (rid,))
    conn.commit()
    mine = user_client.get("/api/festival", params={"name": "INOX Electronique Festival", "artist": "bob"}).json()["items"]
    assert [x["fyear"] for x in mine] == [2012, 2007] and [t["title"] for t in mine[0]["sets"]] == ["A"]
    assert {l["name"]: l["sets"] for l in user_client.get("/api/artist-info", params={"name": "Bob"}).json()["lives"]} == {"INOX Electronique Festival": 2}
    assert user_client.get("/api/festival", params={"name": "INOX Electronique Festival", "artist": "Personne"}).json()["items"] == []


def test_live_sets_split_into_festivals_radio_shows_and_artists(user_client, settings, monkeypatch):
    import io
    from PIL import Image
    from app import coversearch
    conn = db.connect(settings.data_dir)
    sets = [("Tomorrowland_2013-Armin-SAT-2013-G", 2013, None, 0), ("Armin-A_State_of_Trance_1100-SAT-2022-G", 2022, "Armin", 0),
            ("Ferry-ASOT_900-SAT-2019-G", 2019, "Ferry", 1), ("Paul_van_Dyk-Vonyc_Sessions_512-SAT-06-14-2016-G", 2016, None, 0),
            ("Carl_Cox-Live_at_Space_Ibiza-SBD-07-23-2008-G", 2008, "Carl Cox", 0), ("Carl_Cox-Live_at_Fabric-LINE-2010-G", 2010, "CARL COX", 0),
            ("Carl_Cox-Kites-SAT-2012-G", 2012, "Carl Cox", 0)]  # source radio, un seul épisode : reste à l'artiste
    for i, (name, year, artist, cover) in enumerate(sets):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, year, artist, has_cover)"
                     " VALUES (?,?,'','Live And Radio',0,0,10,0,0,?,?,?)", (f"f{i}", name, year, artist, cover))
    conn.commit()
    get = lambda t: {f["name"]: (f["sets"], f["cover"]) for f in user_client.get("/api/festivals", params={"type": t}).json()}
    assert get("festival") == {"Tomorrowland": (1, None)}
    assert get("radio") == {"A State of Trance": (2, 3), "Vonyc Sessions": (1, None)}  # pochette : le set qui en a une
    assert get("artist") == {"Carl Cox": (3, None)}  # club ou autre : par artiste, casse confondue
    rid = conn.execute("SELECT id FROM releases WHERE name LIKE 'Ferry-ASOT_900%'").fetchone()[0]
    assert user_client.get(f"/api/releases/{rid}").json()["live"] == {"type": "radio", "name": "A State of Trance"}  # titre cliquable
    # même artiste et même titre, autre année : un autre épisode, pas une autre version
    conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, year, artist, title)"
                 " VALUES ('em1','Darren_Emerson-Essential_Mix-1994-07-09','','Live And Radio',0,0,1,1,0,1994,'Darren Emerson','Essential Mix'),"
                 " ('em2','Darren_Emerson-Essential_Mix-1999-07-11','','Live And Radio',0,0,1,1,0,1999,'Darren Emerson','Essential Mix')"); conn.commit()
    em = conn.execute("SELECT id FROM releases WHERE path='em1'").fetchone()[0]
    assert user_client.get(f"/api/releases/{em}/versions").json() == []
    # dossier orné sans artiste ni festival reconnu : son nom, jamais un nom vide (page refusée)
    conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, year)"
                 " VALUES ('orn','-= Sosumi Pool Party 2010 =-','','Live And Radio',0,0,10,0,0,2010)"); conn.commit()
    assert "Sosumi Pool Party 2010" in get("artist")
    conn.execute("DELETE FROM releases WHERE path='orn'"); conn.commit()
    page = user_client.get("/api/festival", params={"name": "carl cox", "type": "artist"}).json()
    assert [x["fyear"] for x in page["items"]] == [2012, 2010, 2008]
    # page d'un artiste : où il joue, lu dans l'artiste de la release ou dans un morceau du nom
    lives = lambda who: [(x["type"], x["name"], x["sets"]) for x in user_client.get("/api/artist-info", params={"name": who}).json()["lives"]]
    assert lives("Carl Cox") == [("artist", "Carl Cox", 3)]
    assert lives("Armin") == [("radio", "A State of Trance", 1), ("festival", "Tomorrowland", 1)]
    # photo d'un festival ou d'une émission : première pochette d'album dont le titre commence par son nom
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "red").save(buf, "JPEG")
    monkeypatch.setattr(coversearch, "event_photos", lambda name: [{"url": "https://x/film.jpg", "thumb": "t", "title": "Tomorrowland (Soundtrack) by Film"},
                                                                    {"url": "https://x/a.jpg", "thumb": "t", "title": "A State of Trance 2022"}])
    got = []
    monkeypatch.setattr(coversearch, "fetch", lambda url: got.append(url) or buf.getvalue())
    photo = lambda name: user_client.get("/api/photo", params={"kind": "event", "name": name}).status_code
    assert photo("Ultra Music Festival") == 404 and got == []  # absent de la bibliothèque : rien n'est cherché
    assert photo("A State of Trance") == 200 and got == ["https://x/a.jpg"]
    assert user_client.get("/api/festivals", params={"type": "radio"}).json()[0]["photo"] is True



def test_admin_sets_own_photo_by_upload_or_address(admin_client, user_client, monkeypatch):
    import io
    from PIL import Image
    from app import coversearch
    buf = io.BytesIO()
    Image.new("RGB", (900, 500), "blue").save(buf, "PNG")
    q = {"kind": "event", "name": "The Essential Selection"}
    h = {"X-CSRF": "1"}
    assert admin_client.put("/api/admin/photo", params=q, content=b"pas une image", headers=h).status_code == 400
    assert user_client.put("/api/admin/photo", params=q, content=buf.getvalue(), headers=h).status_code == 403
    assert admin_client.put("/api/admin/photo", params=q, content=buf.getvalue(), headers=h).status_code == 204
    got = admin_client.get("/api/photo", params=q)
    assert got.status_code == 200 and Image.open(io.BytesIO(got.content)).size == (600, 333)  # réduite, en JPEG
    # image glissée depuis une page web : téléchargée par le serveur, avec ses garde-fous
    seen = []
    monkeypatch.setattr(coversearch, "fetch", lambda url: seen.append(url) or buf.getvalue())
    body = {**q, "url": "https://encrypted-tbn0.gstatic.com/images?q=x"}
    assert admin_client.post("/api/admin/photo/url", json=body, headers=h).status_code == 204 and seen == [body["url"]]


def test_lyrics_are_fetched_once_per_song_and_skipped_for_long_mixes(user_client, library, settings, monkeypatch):
    from app import lyrics
    calls = []
    monkeypatch.setattr(lyrics, "find", lambda artist, title: calls.append((artist, title)) or
                        {"synced": "[00:01.00] Show me love", "plain": "Show me love", "duration": 271.0, "instrumental": False})
    c = db.connect(settings.data_dir)
    rid = c.execute("SELECT id FROM releases LIMIT 1").fetchone()[0]
    ids = []
    for i, (title, dur) in enumerate([("Show Me Love (Club Mix)", 400), ("Show Me Love - Radio Edit", 210), ("Live Set", 3600)]):
        ids.append(c.execute("INSERT INTO tracks(release_id, relpath, size, title, artist, duration) VALUES (?,?,1,?,?,?)",
                             (rid, f"ly{i}.mp3", title, "Robin S feat. X", dur)).lastrowid)
    c.commit()
    get = lambda tid: user_client.get(f"/api/tracks/{tid}/lyrics").json()
    assert get(ids[0])["synced"].endswith("Show me love") and calls == [("Robin S", "Show Me Love (Club Mix)")]
    assert get(ids[1])["plain"] == "Show me love" and len(calls) == 1  # autre version du même morceau : en base
    assert get(ids[2])["plain"] is None and len(calls) == 1             # long mix : pas de recherche
    assert lyrics.clean_title("Crazy [Dub] (Edit)") == "Crazy"


def test_labels_join_their_parent_label_family(user_client, admin_client, settings):
    from app.routes_library import label_base
    conn = db.connect(settings.data_dir)
    labels = ["Toolroom Records", "Toolroom Records [UK]", "Toolroom Productions Ltd", "Toolroom Trax", "Toolroom Longplayer",
              "Toolroom Presents Leaders Of The New School", "Leaders of the New School/Toolroom", "Defected", "Big Beat Records", "Big Life"]
    for i, lab in enumerate(labels):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, label)"
                     " VALUES (?,?,'','Singles',0,0,10,0,0,?)", (f"l{i}", f"l{i}", lab))
    conn.commit()
    assert label_base("Toolroom Records [UK]") == "Toolroom" and label_base("Toolroom Productions Ltd") == "Toolroom"
    rows = {g["name"]: (g["releases"], g.get("labels")) for g in user_client.get("/api/groups", params={"by": "label"}).json()}
    assert rows["Toolroom"] == (7, 7)                                   # la famille réunit les sept
    assert rows["Big Beat Records"] == (1, 1) and rows["Big Life"] == (1, 1)  # « Big » n'est pas une maison mère
    info = user_client.get("/api/group-info", params={"by": "label", "name": "Toolroom"}).json()
    assert info["n"] == 7 and len(info["members"]) == 7
    assert user_client.get("/api/group-info", params={"by": "label", "name": "Toolroom", "sub": "Toolroom Trax"}).json()["n"] == 1
    # liste d'une famille : plusieurs labels dans la même requête
    got = user_client.get("/api/releases", params=[("label", "Toolroom Trax"), ("label", "Toolroom Longplayer")]).json()["items"]
    assert len(got) == 2
    # règles : un label gardé à part, puis la famille défaite
    h = {"X-CSRF": "1"}
    assert admin_client.put("/api/admin/labels/rules", json={"name": "Toolroom Longplayer", "family": ""}, headers=h).status_code == 204
    rows = {g["name"]: g["releases"] for g in user_client.get("/api/groups", params={"by": "label"}).json()}
    assert rows["Toolroom"] == 6 and rows["Toolroom Longplayer"] == 1
    assert admin_client.put("/api/admin/labels/rules", json={"name": "Toolroom", "family": ""}, headers=h).status_code == 204
    assert "Toolroom" not in {g["name"] for g in user_client.get("/api/groups", params={"by": "label"}).json()}


def test_overview_reports_disk_space_and_collection_growth(admin_client, settings):
    conn = db.connect(settings.data_dir)
    for i, (when, size) in enumerate([(1700000000, 100), (1702700000, 50), (1702800000, 25)]):  # nov. 2023, déc. 2023 ×2
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo)"
                     " VALUES (?,?,'','Singles',0,?,?,0,0)", (f"g{i}", f"g{i}", when, size))
    conn.commit()
    o = admin_client.get("/api/admin/overview").json()
    assert o["data_disk"]["total"] > 0 and o["data_disk"]["free"] <= o["data_disk"]["total"]
    sizes = [g["size"] for g in o["growth"]]
    assert sizes == sorted(sizes) and sizes[-1] >= 175  # taille cumulée, croissante


def test_kind_sort_puts_newest_first_within_each_category(user_client, settings):
    conn = db.connect(settings.data_dir)
    for i, (name, cat, year) in enumerate([("Moby-Ambient-1993-SW", "Albums", 1993), ("Moby-Innocents-2013-gnvr", "Albums", 2013),
                                           ("Moby-Destroyed-2011-CaHeSo", "Albums", 2011), ("Moby-Porcelain-CDM-2000-X", "Singles", 2000)]):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, year)"
                     " VALUES (?,?,'',?,0,0,1,1,0,'Moby',?)", (f"k{i}", name, cat, year))
    conn.commit()
    items = user_client.get("/api/releases", params={"artist": "Moby", "sort": "kind", "dir": "asc"}).json()["items"]
    assert [x["year"] for x in items] == [2013, 2011, 1993, 2000]  # albums du plus récent au plus ancien, puis singles


def test_txt_stands_in_for_a_missing_nfo(user_client, library, settings, tmp_path):
    import os
    from app import nfo, scanner
    bid = user_client.get("/api/releases", params={"q": "bicep"}).json()["items"][0]["id"]
    folder = settings.music_root / user_client.get(f"/api/releases/{bid}").json()["path"]
    (folder / "tracklist.txt").write_text("Mixé par Bicep\n1. A - B 4:00\n", encoding="utf-8")
    assert "Mixé par Bicep" in user_client.get(f"/api/releases/{bid}/nfo").text  # un mix sans NFO, avec un .txt
    with os.scandir(folder) as it:
        assert scanner._files(list(it))[2] is True  # compté comme un NFO au scan
    (tmp_path / "a.txt").write_bytes("Café".encode("cp1252"))
    assert nfo.read(tmp_path, tmp_path, 100) == "Café"  # pas de l'UTF-8 : Windows-1252
    (tmp_path / "z.nfo").write_bytes("█".encode("cp437"))
    assert nfo.read(tmp_path, tmp_path, 100) == "█"  # un .nfo passe avant le .txt
    (tmp_path / "vide").mkdir()
    assert nfo.read(tmp_path / "vide", tmp_path, 100) is None
    # dossier aux sets en vrac : à chaque set son .txt, du même nom que son fichier
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    (bulk / "Clamaran - Live 2012.txt").write_text("Clamaran", encoding="utf-8")
    (bulk / "Guetta - Live 2012.txt").write_text("Guetta", encoding="utf-8")
    assert nfo.read(bulk, tmp_path, 100, "clamaran - live 2012") == "Clamaran"
    assert nfo.read(bulk, tmp_path, 100, "Dada Life - Live 2012") is None  # pas le sien : rien plutôt qu'un autre
    tid = user_client.get(f"/api/releases/{bid}").json()["tracks"][0]["id"]
    assert "Mixé par Bicep" in user_client.get(f"/api/releases/{bid}/nfo", params={"track": tid}).text  # seul .txt du dossier
    assert user_client.get(f"/api/releases/{bid}/nfo", params={"track": 99999}).status_code == 404


def test_lives_in_the_singles_folder_go_to_live_and_radio(admin_client, settings):
    from app.naming import looks_live
    assert looks_live("Hardwell-Live_at_Tomorrowland_2014-WEB-2014-GRP") and looks_live("Carl_Cox-Essential_Mix-WEB-2010-X")
    assert not looks_live("Martin_Garrix-Tomorrowland_Anthem-WEB-2014-X")          # un morceau, pas un set
    assert not looks_live("Moby-Almost_Home__Live_At_The_Fonda_LA-2CD-2014-DLiTE")  # en CD : un album
    conn = db.connect(settings.data_dir)
    for path in ("Singles/H/Hardwell-Live_at_Tomorrowland_2014-WEB-2014-GRP", "Singles/M/Martin_Garrix-Tomorrowland_Anthem-WEB-2014-X",
                 "Live And Radio/Carl_Cox-Live-SAT-2010-X"):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo)"
                     " VALUES (?,?,?,?,0,0,1,1,0)", (path, path.rsplit("/", 1)[1], path.rsplit("/", 1)[0], path.split("/")[0]))
    db.categorize(conn)
    conn.commit()
    cats = dict(conn.execute("SELECT name, category FROM releases"))
    assert cats["Hardwell-Live_at_Tomorrowland_2014-WEB-2014-GRP"] == "Live And Radio"
    assert cats["Martin_Garrix-Tomorrowland_Anthem-WEB-2014-X"] == "Singles"
    q = admin_client.get("/api/admin/quality").json()
    assert q["live_in_singles"] == 1  # à déplacer sur le NAS : son dossier est encore parmi les singles
    names = [r["name"] for r in admin_client.get("/api/admin/quality", params={"kind": "live_in_singles"}).json()["items"]]
    assert names == ["Hardwell-Live_at_Tomorrowland_2014-WEB-2014-GRP"]


def test_essential_mix_year_collection_lists_each_mix_as_a_set(user_client, settings):
    conn = db.connect(settings.data_dir)
    rid = conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo)"
                       " VALUES ('Live And Radio/-= Essential Mix =-/Essential Mix Collection 2005', 'Essential Mix Collection 2005',"
                       " '', 'Live And Radio', 0, 0, 2, 2, 0)").lastrowid
    conn.executemany("INSERT INTO tracks(release_id, relpath, size, artist, title) VALUES (?,?,1,?,?)",
                     [(rid, "Essential Mix - 2005-01-02 - Radio Soulwax.mp3", "Essential Mix", ""),
                      (rid, "Radio_1s_Essential_Mix_2005 Week 03_Skream.mp3", "BBC Radio 1", "Skream")])
    conn.commit()
    page = user_client.get("/api/festival", params={"name": "Essential Mix", "type": "radio"}).json()
    assert [t["label"] for t in page["items"][0]["sets"]] == ["Radio_Soulwax-Essential_Mix-2005-01-02", "Skream-Essential_Mix-2005-S03"]


def test_label_gaps_lists_discogs_releases_missing_from_the_library(user_client, library, settings, monkeypatch):
    from app import coversearch, routes_library
    assert user_client.get("/api/label-gaps", params={"name": "Ninja Tune"}).status_code == 404  # sans jeton
    c = db.connect(settings.data_dir)
    c.execute("UPDATE releases SET label='Ninja Tune Records', title='Glue' WHERE name LIKE 'Bicep-%'"); c.commit(); c.close()
    asked = []
    def fake(url, headers=None):
        asked.append(url)
        assert headers == {"Authorization": "Discogs token=jeton"}
        if "type=label" in url:
            return {"results": [{"id": 9, "title": "Ninja Tunes (2)", "uri": "/label/9-x"}, {"id": 7, "title": "Ninja Tune", "uri": "/label/7-Ninja-Tune"}]}
        assert "/labels/7/releases" in url
        page = int(url.rsplit("page=", 1)[1])
        rel = lambda i, a, t, cat, y=2017: {"id": i, "artist": a, "title": t, "catno": cat, "year": y, "format": "File, MP3", "thumb": "https://i.example/t"}
        return {"pagination": {"pages": 2}, "releases": [
            rel(1, "Bicep", "Glue", "ZEN123"),            # titre parmi les releases du label
            rel(2, "Bicep (2)", "Glue", "NT123V"),          # autre édition du même disque : fusionnée
            rel(3, "Autre", "Inconnu", "NT999", 2019)] if page == 1 else [
            rel(4, "A-Trak*", "Ibanez", "SP983"),            # référence lue dans le nom du dossier
            rel(5, "Personne", "Rien", "none", None)]}
    monkeypatch.setattr(coversearch, "_json", fake)
    monkeypatch.setattr(settings, "discogs_token", "jeton")
    routes_library._GAPS.clear()
    got = user_client.get("/api/label-gaps", params={"name": "Ninja Tune"}).json()
    assert (got["name"], got["url"], got["total"], got["owned"], got["truncated"]) == ("Ninja Tune", "https://www.discogs.com/label/7-Ninja-Tune", 4, 2, False)
    assert [(m["artist"], m["title"], m["catno"]) for m in got["missing"]] == [("Autre", "Inconnu", "NT999"), ("Personne", "Rien", None)]
    assert got["missing"][0]["url"] == "https://www.discogs.com/release/3"
    n = len(asked)
    user_client.get("/api/label-gaps", params={"name": "ninja tune"})
    assert len(asked) == n  # gardé en mémoire
    assert user_client.get("/api/group-info", params={"by": "label", "name": "Ninja Tune Records"}).json()["discogs"] is True
    monkeypatch.setattr(coversearch, "_json", lambda url, headers=None: {"results": []})
    assert user_client.get("/api/label-gaps", params={"name": "Inconnu"}).status_code == 404
    def down(url, headers=None):
        raise OSError("panne")
    monkeypatch.setattr(coversearch, "_json", down)
    assert user_client.get("/api/label-gaps", params={"name": "Autre label"}).status_code == 502


def test_artist_bio_in_english_from_discogs_and_french_from_wikipedia(user_client, library, settings, monkeypatch):
    from app import coversearch
    assert user_client.get("/api/artist-bio", params={"name": "Bicep"}).status_code == 404  # sans jeton
    monkeypatch.setattr(settings, "discogs_token", "jeton")
    asked = []
    def fake(url, headers=None):
        asked.append(url)
        if "database/search" in url:
            return {"results": [{"id": 5, "title": "Bicep (2)"}, {"id": 4, "title": "Bicep"}]}
        if "/artists/" in url:
            assert url.endswith("/artists/4")  # le nom exact, pas l'homonyme « (2) »
            return {"profile": "Duo from [a=Belfast Crew], signed to [l=Ninja Tune] [a123]. [url=http://x]Site[/url] [b]Live[/b].",
                    "uri": "https://www.discogs.com/artist/5-Bicep", "urls": ["https://en.wikipedia.org/wiki/Bicep_(duo)"]}
        if "langlinks" in url:
            return {"query": {"pages": [{"langlinks": [{"lang": "fr", "title": "Bicep (groupe)"}]}]}}
        assert "fr.wikipedia.org/api/rest_v1/page/summary/Bicep_%28groupe%29" in url
        return {"type": "standard", "extract": "Bicep est un duo nord-irlandais."}
    monkeypatch.setattr(coversearch, "_json", fake)
    got = user_client.get("/api/artist-bio", params={"name": "Bicep"}).json()
    assert got["en"] == "Duo from Belfast Crew, signed to Ninja Tune . Site Live."
    assert got["fr"] == "Bicep est un duo nord-irlandais." and got["wiki_fr"] == "https://fr.wikipedia.org/wiki/Bicep_%28groupe%29"
    assert got["discogs"] == "https://www.discogs.com/artist/5-Bicep"
    n = len(asked)
    assert user_client.get("/api/artist-bio", params={"name": "bicep"}).json()["fr"] and len(asked) == n  # gardée un mois
    assert user_client.get("/api/artist-bio", params={"name": "Inconnu au bataillon"}).status_code == 404  # hors bibliothèque
    monkeypatch.setattr(coversearch, "_json", lambda url, headers=None: (_ for _ in ()).throw(OSError("panne")))
    assert user_client.get("/api/artist-bio", params={"name": "A-Trak"}).status_code == 502


def test_disc_subfolders_take_the_release_name_and_their_cd(user_client, settings):
    conn = db.connect(settings.data_dir)
    C = "02.Various Artists - Compilations"
    paths = [f"{C}/L-Z/VA-La_Boite_Noire_Radio_Nova_(1956-1980)-25CD-2010/25 Avant Nova - {y}" for y in (1957, 1956)]
    paths += [f"{C}/-=Kontor=-/VA-Kontor_Top_of_The_Clubs_Vol_41-3CD-2008", f"{C}/-=Kontor=-/VA-Kontor_Top_of_The_Clubs_Vol_41-3CD-2008/Als Mixe CD1",
              f"{C}/A/VA-The_Salsoul_Acapellas-2CD-2005/SALSOUL_CD2", f"{C}/A/VA-Ministry_Of_Sound_Uncovered-2CD-Unimixed-2009/Uncovered_1",
              f"{C}/A/VA-God_Save_The_Groove_Vol.1_(Presented_by_Kryder)-WEB-2018-P2P/Mix_Cut",
              f"{C}/A/VA-Ministry_Of_Sound_The_House_That_Garage_Built-3CD-2014/The_House_That_Garage_Built_M.O.S_[Disc_3]",
              f"{C}/L-Z/VA-Sunshine_Live_House_Edition_Vol._1-3CD-2006-JiM/Axer-123__321-Promo_Vinyl-2006-TGX",
              f"{C}/L-Z/VA-Les_pianos_en_Or-2001-FSP/Matt-RB_2_Rue-2001-FSP",
              "01.Singles/A/Ignored_Letter_Folder_Child",
              f"{C}/-=DMC Commercial=-/Dmc Commercial Collection 047", f"{C}/-=DMC Commercial=-/DMC Commercial Collection 001 (2020)",
              "01.Singles/J/Jean_Michel_Jarre-Discography_1976-2007-CD-2013/Jean Michel Jarre/Albums/(1997) - Oxygene 7-13", "01.Singles/J/Jean_Michel_Jarre-Discography_1976-2007-CD-2013/Jean Michel Jarre/Concerts/(1994) - Hong Kong", "01.Singles/J/Jean_Michel_Jarre-Discography_1976-2007-CD-2013/Jean Michel Jarre/Singles, Maxis, Promos/(1997) - Oxygene 8",
              "01.Singles/A/Alcazar - Dancefloor Deluxe/Dancefloor Deluxe Disc 2", "01.Singles/D/DJMAX Portable 2 Audio Trinity O.S.T/-Black-",
              "03.Various Artists - Live And Radio/x", "03.Various Artists - Live And Radio/Toni_Braxton-Make_My_Heart_(Part_1)_(MuthaFunkaz_Remixes)-(CODE47)-WEB-2010-HFT",
              "03.Various Artists - Live And Radio/Bonkers_Beats_2_On_Beat_106_Scotland-With_Scott_Brown-WEB-2021-XTC_iNT"]
    for i, p in enumerate(paths):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo)"
                     " VALUES (?,?,'',?,0,0,10,2,0)", (p, p.rsplit("/", 1)[1], p.split("/")[0]))
    conn.execute("UPDATE releases SET year=1986 WHERE path LIKE '%Collection 047'")
    conn.commit()
    db.categorize(conn)
    conn.commit()
    got = {r["path"].rsplit("/", 1)[1]: (r["name"], r["artist"], r["year"], r["category"]) for r in conn.execute("SELECT * FROM releases")}
    # release d'une série sans nom de release : « Titre-année-P2P », artiste VA (année du dossier, sinon des tags)
    assert got["Dmc Commercial Collection 047"][:3] == ("VA-DMC_Commercial_Collection_047-1986-P2P", "VA", 1986)  # graphie de la série
    assert got["DMC Commercial Collection 001 (2020)"][:3] == ("VA-DMC_Commercial_Collection_001-2020-P2P", "VA", 2020)
    assert got["25 Avant Nova - 1956"][:3] == ("VA-La_Boite_Noire_Radio_Nova_(1956-1980)-25CD-2010_(CD1_-_1956)", "VA", 2010)
    assert got["25 Avant Nova - 1957"][0].endswith("_(CD2_-_1957)")
    assert got["Als Mixe CD1"][0] == "VA-Kontor_Top_of_The_Clubs_Vol_41-3CD-2008_(CD1_-_Als_Mixe)"
    assert got["VA-Kontor_Top_of_The_Clubs_Vol_41-3CD-2008"][0] == "VA-Kontor_Top_of_The_Clubs_Vol_41-3CD-2008-P2P"  # sans groupe
    assert got["SALSOUL_CD2"][0] == "VA-The_Salsoul_Acapellas-2CD-2005_(CD2)"
    assert got["Uncovered_1"][0] == "VA-Ministry_Of_Sound_Uncovered-2CD-Unimixed-2009_(CD1)"
    assert got["Mix_Cut"][0] == "VA-God_Save_The_Groove_Vol.1_(Presented_by_Kryder)-WEB-2018-P2P_(Mix_Cut)"
    assert got["The_House_That_Garage_Built_M.O.S_[Disc_3]"][0] == "VA-Ministry_Of_Sound_The_House_That_Garage_Built-3CD-2014_(CD3)"
    assert got["Axer-123__321-Promo_Vinyl-2006-TGX"][0] == "Axer-123__321-Promo_Vinyl-2006-TGX"   # nom de release : gardé
    assert got["Axer-123__321-Promo_Vinyl-2006-TGX"][3] == "01.Singles"                            # release d'artiste : un single
    conn.execute("UPDATE releases SET track_count=13 WHERE name='Matt-RB_2_Rue-2001-FSP'"); db.categorize(conn)
    assert conn.execute("SELECT category FROM releases WHERE name='Matt-RB_2_Rue-2001-FSP'").fetchone()[0] == "Albums"  # ou un album
    assert got["Ignored_Letter_Folder_Child"][0] == "Ignored_Letter_Folder_Child-P2P"
    assert conn.execute("SELECT grp FROM releases WHERE path LIKE '%Ignored_Letter_Folder_Child'").fetchone()[0] == "P2P"  # sans groupe
    assert {v[3] for k, v in got.items() if "Avant" in k or "Mix" in k} == {C}
    assert got["(1997) - Oxygene 7-13"] == ("Jean_Michel_Jarre-Oxygene_7-13-1997-P2P", "Jean Michel Jarre", 1997, "Albums")  # 7 pistes : le dossier décide
    assert got["(1994) - Hong Kong"][3] == "03.Various Artists - Live And Radio" and got["(1997) - Oxygene 8"][3] == "01.Singles"
    assert got["Dancefloor Deluxe Disc 2"][0] == "Alcazar_-_Dancefloor_Deluxe_(CD2)"
    assert got["-Black-"][0] == "DJMAX_Portable_2_Audio_Trinity_O.S.T_(Black)"
    assert got["Toni_Braxton-Make_My_Heart_(Part_1)_(MuthaFunkaz_Remixes)-(CODE47)-WEB-2010-HFT"][3] == "01.Singles"  # rangé chez les lives
    assert got["Bonkers_Beats_2_On_Beat_106_Scotland-With_Scott_Brown-WEB-2021-XTC_iNT"][3] == "03.Various Artists - Live And Radio"
    db.categorize(conn)  # relu sur le dossier : rien ne s'empile
    assert conn.execute("SELECT name FROM releases WHERE path LIKE '%SALSOUL_CD2'").fetchone()[0] == "VA-The_Salsoul_Acapellas-2CD-2005_(CD2)"


def test_bulk_live_folders_become_one_release_per_set(app, user_client, settings, make_mp3):
    import io, zipfile
    from app.scanner import scan_structure, scan_tags
    root = settings.music_root
    bulk = root / "Live And Radio/-= Tomorrowland =-/-= Tomorrowland 2013 =-"
    em = root / "Live And Radio/-= Essential Mix =-/Essential Mix Collection 2005"
    single = root / "Singles/B/Bicep-Glue-(NT123)-WEB-2017-PWT"
    for d in (bulk, em, single):
        d.mkdir(parents=True)
    make_mp3(bulk / "Hardwell.mp3", title="Live at Tomorrowland", artist="Hardwell")
    make_mp3(bulk / "Armin van Buuren.mp3", title="Live at Tomorrowland", artist="Armin van Buuren")
    (bulk / "Hardwell.txt").write_text("Tracklist :\n1. Hardwell - Spaceman")
    make_mp3(em / "Essential Mix - 2005-01-02 - Radio Soulwax.mp3")
    make_mp3(em / "Essential Mix - 2005-01-16 - Jon O Bir.mp3")
    make_mp3(single / "01-bicep-glue.mp3", title="Glue", artist="Bicep")
    c = db.connect(settings.data_dir)
    scan_structure(c, root, now=1000.0); scan_tags(c, root)
    rows = {r["path"]: r for r in c.execute("SELECT * FROM releases")}
    assert "Live And Radio/-= Tomorrowland =-/-= Tomorrowland 2013 =-" not in rows       # le dossier n'est pas une release
    h = rows["Live And Radio/-= Tomorrowland =-/-= Tomorrowland 2013 =-/Hardwell.mp3"]
    assert (h["name"], h["track_count"], h["year"]) == ("Hardwell-2013-P2P", 1, 2013)  # année de son dossier
    names = {r["name"] for r in rows.values()}
    assert {"Radio_Soulwax-Essential_Mix-2005-01-02-P2P", "Jon_O_Bir-Essential_Mix-2005-01-16-P2P"} <= names
    # festival et émission retrouvés par le dossier ; un set par release
    fest = {f["name"]: f["sets"] for f in user_client.get("/api/festivals").json()}
    assert fest == {"Tomorrowland": 2}
    assert {f["name"]: f["sets"] for f in user_client.get("/api/festivals", params={"type": "radio"}).json()} == {"Essential Mix": 2}
    # lecture, NFO (son .txt), zip (son seul fichier)
    tid = c.execute("SELECT id FROM tracks WHERE release_id=?", (h["id"],)).fetchone()[0]
    assert user_client.get(f"/api/tracks/{tid}/stream", params={"original": 1}).status_code == 200
    assert "Spaceman" in user_client.get(f"/api/releases/{h['id']}/nfo").text
    z = zipfile.ZipFile(io.BytesIO(user_client.get(f"/api/releases/{h['id']}/zip").content))
    assert sorted(n.split("/", 1)[1] for n in z.namelist()) == ["Hardwell.mp3", "Hardwell.txt"]
    # second scan : rien ne bouge (sets inchangés)
    before = {r["id"] for r in c.execute("SELECT id FROM releases")}
    scan_structure(c, root, now=2000.0)
    assert {r["id"] for r in c.execute("SELECT id FROM releases")} == before
    c.close()


def test_defected_in_the_house_spellings_are_one_label(conn):
    c = conn
    for i, lab in enumerate(["ITH Ltd.", "In The House/Defected", "Defected/ITH", "Defected (In The House)", "Sex In The House Digital", "Defected"]):
        c.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, label)"
                  " VALUES (?,?,'','Singles',0,0,1,1,0,?)", (f"p{i}", f"p{i}", lab))
    db.merge_labels(c)
    got = {r[0]: r[1] for r in c.execute("SELECT name, label FROM releases")}
    assert {got[f"p{i}"] for i in range(4)} == {"Defected In The House"}
    assert (got["p4"], got["p5"]) == ("Sex In The House Digital", "Defected")


def test_essential_mix_artists_are_split_spelled_and_named_with_their_group(user_client, settings):
    conn = db.connect(settings.data_dir)
    L = "03.Various Artists - Live And Radio/-= Essential Mix =-"
    rows = [(f"{L}/2008-07-19 - Essential Mix - deadmau5", 1), ("01.Singles/D/Deadmau5-Ghosts-WEB-2008-GRP", 2),
            ("01.Singles/D/Deadmau5-Strobe-WEB-2009-GRP", 3), (f"{L}/Carl_Cox_-_Essential_Mix-SAT-10-09-1994-TALiON", 4),
            (f"{L}/2007-12-29 - Essential Mix - Axwell, Pete Tong and David Guetta, The Warehouse Project", 5),
            ("01.Singles/P/Pete_Tong-X-WEB-2007-GRP", 6), ("01.Singles/D/David_Guetta-Y-WEB-2007-GRP", 7),
            ("01.Singles/C/Cass_and_Slide-Z-WEB-2007-GRP", 8)]
    for p, i in rows:
        name = p.rsplit("/", 1)[1]
        from app.naming import parse_release_name
        f = parse_release_name(name)
        conn.execute("INSERT INTO releases(id, path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, grp)"
                     " VALUES (?,?,?,'',?,0,0,10,1,0,?,?)", (i, p, name, p.split("/")[0], f["artist"], f["grp"]))
    conn.commit()
    db.categorize(conn)
    conn.commit()
    got = {r["id"]: (r["name"], r["artist"]) for r in conn.execute("SELECT * FROM releases")}
    assert got[1] == ("deadmau5-Essential_Mix-2008-07-19-P2P", "Deadmau5")  # graphie la plus répandue, groupe P2P
    assert got[4][0] == "Carl_Cox-Essential_Mix-1994-10-09-TALiON"
    d = user_client.get("/api/releases/5").json()
    assert d["artists"] == ["Axwell", "Pete Tong", "David Guetta", "The Warehouse Project"]
    assert user_client.get("/api/releases/8").json()["artists"] == ["Cass and Slide"]  # duo : pas coupé
    with_tong = user_client.get("/api/releases", params={"collab": "Axwell"}).json()
    assert 5 in [r["id"] for r in (with_tong["items"] if isinstance(with_tong, dict) else with_tong)]


def test_numbered_set_files_lose_their_track_number(conn):
    L = "03.Various Artists - Live And Radio/-= White Sensation =-/-= White Sensation 2008 - Prague =-"
    for i, n in enumerate(("01.Michael_Burian_-_Sensation_White_Prague_31-05-2008", "01-dave_clarke_-_live_at_inox-sat-05-16-2009-talion")):
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist)"
                     " VALUES (?,?,'',?,0,0,10,1,0,?)", (f"{L}/{n}.mp3", n, L.split("/")[0], n.split("_")[0]))
    db.categorize(conn)
    got = {r["name"]: r["artist"] for r in conn.execute("SELECT name, artist FROM releases")}
    assert got == {"Michael_Burian-Sensation_White_Prague_31-05-2008-P2P": "Michael Burian",
                   "dave_clarke_-_live_at_inox-sat-05-16-2009-talion": "Dave Clarke"}


def test_release_without_genre_takes_its_artist_most_common_genre(conn):
    rows = [("01.Singles/A/Axwell-One-WEB-2010-GRP", "Axwell", "Progressive House"), ("01.Singles/A/Axwell-Two-WEB-2011-GRP", "Axwell", "Progressive House"),
            ("01.Singles/A/Axwell-Three-WEB-2012-GRP", "Axwell", "House"), ("03.Live/Axwell_@_Tomorrowland_2018.mp3", "axwell", None),
            ("03.Live/Nobody_@_Tomorrowland_2018.mp3", "Nobody", None), ("02.Compilations/VA-X-2010-GRP", "VA", None)]
    for p, a, g in rows:
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, genre)"
                     " VALUES (?,?,'',?,0,0,10,1,0,?,?)", (p, p.rsplit("/", 1)[1], p.split("/")[0], a, g))
    db.categorize(conn)
    got = {r["path"].rsplit("/", 1)[1]: r["genre"] for r in conn.execute("SELECT path, genre FROM releases")}
    assert got["Axwell_@_Tomorrowland_2018.mp3"] == "Progressive House"
    assert got["Nobody_@_Tomorrowland_2018.mp3"] is None and got["VA-X-2010-GRP"] is None


def test_release_without_group_or_year_is_named_like_a_p2p_release(conn):
    rows = [("Albums/Air_-_Moon_Safari", 1998), ("Albums/Air_-_Talkie_Walkie", None), ("Singles/A/Axer-One-WEB-2006-TGX", 2006),
            ("Live/Carl_Cox_-_Inox_Festival_2013_(11-05-2013)", 2013), ("Compils/VA-Hed_Kandi_Miami_-_America-WEB-2011", 2011)]
    for p, y in rows:
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, year)"
                     " VALUES (?,?,'',?,0,0,10,1,0,?)", (p, p.rsplit("/", 1)[1], p.split("/")[0], y))
    db.categorize(conn)
    names = lambda: {r[0] for r in conn.execute("SELECT name FROM releases")}
    # tiret d'une date ou d'un sous-titre après « Artiste_-_ » ; « VA- » a déjà son séparateur
    assert names() == {"Air-Moon_Safari-1998-P2P", "Air-Talkie_Walkie-P2P", "Axer-One-WEB-2006-TGX",
                       "Carl_Cox-Inox_Festival_2013_(11-05-2013)-P2P", "VA-Hed_Kandi_Miami_-_America-WEB-2011-P2P"}
    conn.execute("UPDATE releases SET year=2004 WHERE name='Air-Talkie_Walkie-P2P'")  # année connue plus tard (tags)
    db.categorize(conn)
    db.categorize(conn)  # rien ne s'empile
    assert names() == {"Air-Moon_Safari-1998-P2P", "Air-Talkie_Walkie-2004-P2P", "Axer-One-WEB-2006-TGX",
                       "Carl_Cox-Inox_Festival_2013_(11-05-2013)-P2P", "VA-Hed_Kandi_Miami_-_America-WEB-2011-P2P"}


def test_compilation_names_start_with_va_dash(conn):
    rows = ["Compils/VA_-_Best_Of_Toolroom_2026-(TOOL1470-01Z)-WEB-2026-FMC", "Singles/V/Various-El_Baile_Aleman-(LD027)-WEB-2009-dh",
            "Compils/Various Artists - Fresh House Music Vol.9", "Compils/Va-Ultimate Bootleg Pack 2", "Singles/V/Vanilla_Ice-Ice-WEB-1990-GRP"]
    for p in rows:
        conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, year)"
                     " VALUES (?,?,'',?,0,0,10,1,0,2003)", (p, p.rsplit("/", 1)[1].replace(" ", "_"), p.split("/")[0]))
    db.categorize(conn)
    db.categorize(conn)  # rien ne s'empile
    assert {r[0] for r in conn.execute("SELECT name FROM releases")} == {
        "VA-Best_Of_Toolroom_2026-(TOOL1470-01Z)-WEB-2026-FMC", "VA-El_Baile_Aleman-(LD027)-WEB-2009-dh",
        "VA-Fresh_House_Music_Vol.9-2003-P2P", "VA-Ultimate_Bootleg_Pack_2-2003-P2P", "Vanilla_Ice-Ice-WEB-1990-GRP"}


def test_suggest_did_you_mean(user_client, library, settings):
    conn = db.connect(settings.data_dir)
    conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo, artist, title, label)"
                 " VALUES ('dp','Daft_Punk-Discovery','','Albums',0,0,10,0,0,'Daft Punk','Discovery','Virgin')")
    conn.commit()
    assert user_client.get("/api/suggest", params={"q": "daft pnuk"}).json()["didyoumean"] == "Daft Punk"
    assert user_client.get("/api/suggest", params={"q": "daft"}).json()["didyoumean"] is None  # trouvé : pas de proposition
    assert user_client.get("/api/suggest", params={"q": "zzzzqqq"}).json()["didyoumean"] is None


def test_play_error_listed_until_a_good_play(user_client, admin_client, library):
    tid = user_client.get("/api/tracks", params={"q": "ibanez"}).json()["items"][0]["id"]
    before = admin_client.get("/api/admin/quality").json()["unreadable"]
    assert user_client.post(f"/api/tracks/{tid}/error?code=3").status_code == 204
    assert user_client.post(f"/api/tracks/{tid}/error?code=4").status_code == 204  # une ligne par piste
    assert admin_client.get("/api/admin/quality").json()["unreadable"] == before + 1
    assert [r["name"] for r in admin_client.get("/api/admin/quality?kind=unreadable").json()["items"]] == [A]
    assert user_client.post("/api/tracks/999999/error?code=3").status_code == 404
    assert user_client.post(f"/api/tracks/{tid}/error?code=42").status_code == 422
    user_client.post(f"/api/history/{tid}")  # lue jusqu'au bout : retirée
    assert admin_client.get("/api/admin/quality").json()["unreadable"] == before


def test_unreadable_tracks_reason_and_dismiss(user_client, admin_client, library):
    ids = [t["id"] for t in user_client.get("/api/tracks", params={"q": "ibanez"}).json()["items"]][:2]
    admin_client.delete("/api/admin/unreadable")  # table rase
    listed = lambda: admin_client.get("/api/admin/unreadable").json()
    assert listed() == {"items": [], "total": 0, "has_more": False}
    for tid, code in zip(ids, (3, 4)):
        user_client.post(f"/api/tracks/{tid}/error?code={code}")
    page = listed()
    assert [x["id"] for x in page["items"]] == ids[::-1] and page["total"] == 2
    assert all(x["reason"] in ("missing", "damaged", "refused") and x["release_name"] == A for x in page["items"])
    assert admin_client.get("/api/admin/unreadable?limit=1").json()["has_more"] is True
    assert admin_client.delete(f"/api/admin/unreadable?track_id={ids[0]}").status_code == 204
    assert [x["id"] for x in listed()["items"]] == [ids[1]]
    user_client.post(f"/api/history/{ids[0]}")  # retirée : une écoute ne change rien
    assert listed()["total"] == 1
    user_client.post(f"/api/tracks/{ids[0]}/error?code=3")  # nouvel échec : de retour
    assert listed()["total"] == 2
    admin_client.delete("/api/admin/unreadable")
    assert listed()["total"] == 0 and admin_client.get("/api/admin/quality").json()["unreadable"] == 0
    assert user_client.get("/api/admin/unreadable").status_code == 403
    assert user_client.delete("/api/admin/unreadable").status_code == 403


def test_lossless_filter_in_lists_and_smart_playlists(user_client, library, conn):
    conn.execute("UPDATE releases SET lossless=1 WHERE name=?", (A,))
    conn.commit()
    assert [r["name"] for r in user_client.get("/api/releases?lossless=1").json()["items"]] == [A]
    assert sum(c["releases"] for c in user_client.get("/api/release-summary?lossless=1").json()) == 1
    pid = user_client.post("/api/playlists", json={"name": "Sans perte", "rules": {"lossless": True}}).json()["id"]
    tracks = user_client.get(f"/api/playlists/{pid}").json()["items"]
    assert tracks and {t["release_name"] for t in tracks} == {A}


def test_mix_tracklist_is_read_from_the_tags_comment(app, settings, make_mp3):
    from mutagen.id3 import COMM, ID3
    from app import scanner
    d = settings.music_root / "Live/Mix-Essential_Mix-2023-GRP"
    d.mkdir(parents=True)
    p = make_mp3(d / "01-mix.mp3", title="Essential Mix", artist="DJ")
    id3 = ID3(p)
    id3.add(COMM(encoding=3, lang="eng", desc="", text="Tracklist :\n[00:00] A - Intro\n[12:30] B - Middle\n[45:00] C - End"))
    id3.save(p)
    make_mp3(d / "02-short.mp3", title="Court", artist="DJ")
    c = db.connect(settings.data_dir)
    scanner.scan_structure(c, settings.music_root, now=1000.0)
    scanner.scan_tags(c, settings.music_root)
    assert c.execute("SELECT COUNT(*) FROM chapters").fetchone()[0] == 0     # piste de test trop courte : pas lue
    c.execute("UPDATE tracks SET duration=3600, comment_read=NULL"); c.commit()  # comme un mix d'une heure
    scanner._scan_comments(c, settings.music_root, lambda: False)
    rows = c.execute("SELECT t.relpath, ch.start, ch.artist FROM chapters ch JOIN tracks t ON t.id=ch.track_id ORDER BY ch.start").fetchall()
    assert [tuple(r) for r in rows] == [("01-mix.mp3", 0, "A"), ("01-mix.mp3", 750, "B"), ("01-mix.mp3", 2700, "C")]
    assert c.execute("SELECT COUNT(*) FROM tracks WHERE comment_read=1").fetchone()[0] == 2  # la piste sans commentaire aussi
    scanner._scan_comments(c, settings.music_root, lambda: False)               # une seule fois
    assert c.execute("SELECT COUNT(*) FROM chapters").fetchone()[0] == 3
    assert scanner.comment_chapters("[00:00] A - B\n[1:20:00] C - D", 3600) == []  # tracklist d'un mix plus long
    c.close()


def test_mix_tracklists_are_fetched_from_discogs(app, settings, user_client, admin_client):
    from app import discogs
    c = db.connect(settings.data_dir)
    def release(name, cat, lengths, category="02.Various Artists - Compilations"):
        rid = c.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, title, artist, catalog, cue_done, has_nfo)"
                        " VALUES (?, ?, '', ?, 0, 0, 1, ?, ?, 'VA', ?, 1, 0)", (name, name, category, len(lengths), name.split("-")[1], cat)).lastrowid
        return rid, [c.execute("INSERT INTO tracks(release_id, relpath, disc, size, duration) VALUES (?, ?, ?, 1, ?)",
                               (rid, f"0{i + 1}.mp3", i + 1, d)).lastrowid for i, d in enumerate(lengths)]
    timed, (t1, t2) = release("VA-Timed_Mix-2CD-2013-GRP", "TM01", [1800, 1500])
    plain, (p1,) = release("VA-Defected_MK_In_The_House-2013-BF", None, [3600])
    wrong, _ = release("VA-Mastermix_Grandmaster_Indie-2009-WRE", None, [3000])
    radio, _ = release("VA-Radio_Show-2020-GRP", None, [3600], "03.Various Artists - Live And Radio")
    c.commit()
    pages = {
        "TM01": [{"id": 1, "resource_url": "R1"}],
        "R1": {"title": "Other", "artists": [{"name": "Various"}], "tracklist": [
            {"position": "1-1", "type_": "track", "title": "Intro", "duration": "10:00", "artists": [{"name": "MK*", "join": "Feat."}, {"name": "Alana (2)"}]},
            {"position": "1-2", "type_": "track", "title": "Next", "duration": "20:00", "artists": [{"name": "B"}]},
            {"position": "", "type_": "heading", "title": "CD 2"},
            {"position": "2-1", "type_": "track", "title": "Last", "duration": "25:00"}]},
        "Defected MK In The House": [{"id": 2, "resource_url": "R2"}],
        "R2": {"title": "MK In The House", "tracklist": [{"position": "1", "title": "Love Changes", "artists": [{"name": "MK"}]},
                                                        {"position": "2", "title": "Only One"}]},
        "Mastermix Grandmaster Indie": [{"id": 3, "resource_url": "R3"}],
        "R3": {"title": "Mastermix Issue 365", "tracklist": [{"position": "1", "title": "X"}]},
    }
    calls = []
    def get(url, headers):
        calls.append(url)
        assert headers == {"Authorization": "Discogs token=tok"}
        if url.startswith(discogs.SEARCH):
            q = dict(__import__("urllib.parse").parse.parse_qsl(url.split("?", 1)[1]))
            return {"results": pages.get(q.get("catno") or q.get("q"), [])}
        return pages[url]
    assert discogs.fetch(c, "tok", get, pause=0) == 2
    ch = lambda t: [tuple(r) for r in c.execute("SELECT start, artist, title FROM chapters WHERE track_id=? ORDER BY pos", (t,))]
    assert ch(t1) == [(0, "MK Feat. Alana", "Intro"), (600, "B", "Next")] and ch(t2) == [(0, "", "Last")]
    assert user_client.get(f"/api/releases/{plain}/tracklist").json() == {
        str(p1): [{"artist": "MK", "title": "Love Changes"}, {"artist": "", "title": "Only One"}]}
    assert user_client.get(f"/api/releases/{wrong}/tracklist").json() == {}       # titre différent : écarté
    assert dict(c.execute("SELECT id, discogs_done FROM releases").fetchall()) == {timed: 2, plain: 2, wrong: 1, radio: None}
    n = len(calls)
    assert discogs.fetch(c, "tok", get, pause=0) == 0 and len(calls) == n         # une seule fois par release
    # durées qui ne tiennent pas dans la piste : autre édition, écartée
    assert discogs.fit(pages["R1"], [1800, 3000]) is None and discogs.fit(pages["R1"], [1800]) is None
    assert discogs.query("Defected_MK_In_The_House_Mixed_By_MK-2CD") == "Defected MK In The House MK"
    # page 1001Tracklists sans temps de passage, collée : liste sans chapitres, morceaux joués par-dessus marqués « w/ »
    page = "01\nSIX40TWO - ID\nrwsantos\nSIX40TWO Alarma Artwork\n02\nSIX40TWO - Alarma NUMANA\n37\nw/\n" \
           "Swedish House Mafia ft. Tinie Tempah - Miami 2 Ibiza POPHOUSE/EMI\ncorrect cue time is\n45:36\nartemytoff\n"
    assert admin_client.put(f"/api/admin/tracks/{t1}/chapters", json={"text": page}).json() == {"count": 0, "ignored": 0, "listed": 3}
    assert ch(t1) == [] and user_client.get(f"/api/releases/{timed}/tracklist").json()[str(t1)][2] == \
        {"artist": "w/ Swedish House Mafia ft. Tinie Tempah", "title": "Miami 2 Ibiza"}
    assert admin_client.put(f"/api/admin/tracks/{t1}/chapters", json={"text": ""}).status_code == 200
    assert user_client.get(f"/api/releases/{timed}/tracklist").json() == {}
    assert discogs.query("USA_And_Canada_Tour_Mixtape-FREEWEB") == "USA And Canada Tour Mixtape" and discogs.query("DJ-Kicks") == "DJ-Kicks"
    c.close()


def test_discogs_styles_are_stored_shown_and_filterable(app, settings, user_client):
    from app import discogs
    c = db.connect(settings.data_dir)
    def release(name, artist, title, cat=None, category="01.Singles"):
        return c.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, title, artist, catalog, has_nfo)"
                         " VALUES (?, ?, '', ?, 0, 0, 1, 1, ?, ?, ?, 0)", (name, name, category, title, artist, cat)).lastrowid
    single = release("Mk-Piece_Of_Me-WEB-2023-GRP", "Mk", "Piece_Of_Me")
    comp = release("VA-Ministry_Of_Sound_The_2004_Annual-2CD-2003-OTTS", "VA", "Ministry_Of_Sound_The_2004_Annual", "MOSA033")
    other = release("Abc-Unknown_Track-WEB-2020-GRP", "Abc", "Unknown_Track")  # Discogs ne donne qu'un autre titre
    live = release("Dj-Live_At_Inox-2012-GRP", "Dj", "Live_At_Inox", category="04.Live And Radio")
    c.commit()
    hits = {"Mk Piece Of Me": [{"title": "MK - Piece Of Me", "style": ["Deep House", "House"]}],
            "MOSA033": [{"title": "Various - The Annual 2004", "style": ["Progressive House", "Trance"]}],
            "Abc Unknown Track": [{"title": "Abc - Something Else", "style": ["Techno"]}]}
    calls = []
    def get(url, headers):
        calls.append(url)
        q = dict(__import__("urllib.parse").parse.parse_qsl(url.split("?", 1)[1]))
        return {"results": hits.get(q.get("catno") or q.get("q"), [])}
    assert discogs.styles(c, "tok", get, pause=0) == 2
    assert dict(c.execute("SELECT id, styles_done FROM releases").fetchall()) == {single: 2, comp: 2, other: 1, live: None}
    n = len(calls)
    assert discogs.styles(c, "tok", get, pause=0) == 0 and len(calls) == n  # une seule fois par release
    c.close()
    assert user_client.get(f"/api/releases/{single}").json()["styles"] == ["Deep House", "House"]
    ids = lambda **p: {r["id"] for r in user_client.get("/api/releases", params=p).json()["items"]}
    assert ids(style="Trance") == {comp} and ids(style=["Trance", "Deep House"]) == {single, comp}
    assert user_client.get("/api/filters").json()["styles"] == ["Deep House", "House", "Progressive House", "Trance"]
    pl = user_client.post("/api/playlists", json={"name": "Trance", "rules": {"style": "Trance"}})
    assert pl.status_code in (200, 201)


def test_discogs_retries_a_slow_request_before_giving_up():
    from app import discogs
    n = {"calls": 0}

    def slow_once(url, headers):
        n["calls"] += 1
        if n["calls"] == 1:
            raise TimeoutError("The read operation timed out")
        return {"results": []}
    call = discogs._caller("tok", slow_once, 0)
    assert call("u") == {"results": []} and n["calls"] == 2

    def always_slow(url, headers):
        raise TimeoutError
    try:
        discogs._caller("tok", always_slow, 0)("u")
        raise AssertionError("devait abandonner")
    except TimeoutError:
        pass


def test_mix_txt_tracklist_without_times_is_kept_as_a_list(app, settings, tmp_path):
    from app import nfo, scanner
    (tmp_path / "www.site.org.nfo").write_bytes(b"If you didn't download this file direct from http://www.site.org/")
    (tmp_path / "Essential Mix.txt").write_text("""Essential Mix #1124 - MK & Steve Angello
TX: 08/08/2015

- TRACKLIST -

MK - Bring Me To Life (Area 10 Club Mix) [Big On Blue]
Michael Bibi - Wave Rider [MadTech]
[unknown] - ID [White Label]
1. Tumba - Flux Mode

NEXT EPISODE: Master Series #04 - Jose Padilla
""", encoding="utf-8")
    text = nfo.read(tmp_path, tmp_path, 10000, every=True)
    assert text.startswith("If you") and "Wave Rider" in text  # .nfo d'abord, puis le .txt
    assert nfo.read(tmp_path, tmp_path, 10000).startswith("If you")  # fiche : le .nfo seul, comme avant
    assert nfo.plain_names(text) == [{"artist": "MK", "title": "Bring Me To Life (Area 10 Club Mix)"},
                                     {"artist": "Michael Bibi", "title": "Wave Rider"}, {"artist": "[unknown]", "title": "ID"},
                                     {"artist": "Tumba", "title": "Flux Mode"}]
    assert nfo.plain_names("A - B\nC - D") == []  # sans en-tête « Tracklist » : rien
    conn = db.connect(settings.data_dir)
    rid = conn.execute("INSERT INTO releases(path, name, parent, category, mtime, added_at, size, track_count, has_nfo)"
                       " VALUES ('em', 'em', '', 'Live', 0, 0, 1, 1, 1)").lastrowid
    tid = conn.execute("INSERT INTO tracks(release_id, relpath, disc, size, duration) VALUES (?, 'mix.mp3', 1, 1, 7187)", (rid,)).lastrowid
    conn.execute("INSERT INTO tracklists(track_id, pos, artist, title) VALUES (?, 0, 'MK', 'Bring Me To Life (Area 10 Club Mix)')", (tid,))
    scanner._nfo_list(conn, rid, text)  # liste tronquée : prolongée
    scanner._nfo_list(conn, rid, text)  # déjà la même liste : rien de plus
    assert [r[0] for r in conn.execute("SELECT title FROM tracklists WHERE track_id=? ORDER BY pos", (tid,))] == \
        ["Bring Me To Life (Area 10 Club Mix)", "Wave Rider", "ID", "Flux Mode"]
    conn.execute("DELETE FROM tracklists WHERE track_id=?", (tid,))
    conn.execute("INSERT INTO tracklists(track_id, pos, artist, title) VALUES (?, 0, 'X', 'Discogs')", (tid,))
    scanner._nfo_list(conn, rid, text)  # liste d'une autre source : gardée
    assert [r[0] for r in conn.execute("SELECT title FROM tracklists WHERE track_id=?", (tid,))] == ["Discogs"]
