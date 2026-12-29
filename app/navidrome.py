"""Onglet Navidrome : le catalogue d'un serveur Navidrome (API Subsonic) parcouru et écouté depuis Mp3 Scene.

Le serveur Mp3 Scene sert d'intermédiaire : l'adresse et le compte Navidrome restent dans ses variables
d'environnement (NAVIDROME_URL, NAVIDROME_USER, NAVIDROME_PASSWORD) et ne parviennent jamais au navigateur, qui
ne parle qu'à Mp3 Scene. Les pistes ont pour identifiant « nd:<identifiant Subsonic> » côté lecteur.
"""
import hashlib
import json
import re
import secrets
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import urllib.error
import urllib.parse
import urllib.request
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import artists as artists_mod, letters
from .naming import capitals
from .routes_media import light
from .deps import MAX_INT, current_user, get_conn, require_admin
from .security import check_track_sig

router = APIRouter(prefix="/api/navidrome", dependencies=[Depends(current_user)])
cast_router = APIRouter()  # /cast/nd/… : sans session, URL signée (Chromecast)

ND_ID = r"^[A-Za-z0-9_.-]{1,80}$"  # identifiants Subsonic (Navidrome : 22 caractères alphanumériques)
TIMEOUT = 15
CHUNK = 256 * 1024
# formats que les navigateurs et le Chromecast lisent tels quels ; le reste est converti en MP3 par Navidrome
NATIVE = {"mp3", "m4a", "aac", "mp4", "flac", "ogg", "oga", "opus", "wav"}


def _settings(request: Request):
    s = request.app.state.settings
    if not s.navidrome_url:
        raise HTTPException(404, "Navidrome n'est pas configuré.")
    return s


def _query(s, **params) -> str:
    """Paramètres d'authentification Subsonic (jeton : md5 du mot de passe et d'un sel neuf) et ceux de l'appel."""
    salt = secrets.token_hex(8)
    token = hashlib.md5((s.navidrome_password + salt).encode()).hexdigest()  # noqa: S324 (imposé par l'API Subsonic)
    return urllib.parse.urlencode({"u": s.navidrome_user, "t": token, "s": salt, "v": "1.16.1", "c": "mp3scene", "f": "json",
                                   **{k: v for k, v in params.items() if v is not None}})


def _url(s, method: str, **params) -> str:
    return f"{s.navidrome_url}/rest/{method}?{_query(s, **params)}"


def call(s, method: str, **params) -> dict:
    """Réponse Subsonic (`subsonic-response`) ; 502 si Navidrome est injoignable ou refuse."""
    try:
        with urllib.request.urlopen(_url(s, method, **params), timeout=TIMEOUT) as r:
            data = json.loads(r.read(8 * 1024 * 1024))["subsonic-response"]
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        raise HTTPException(502, f"Navidrome injoignable ({type(e).__name__}).") from None
    if data.get("status") != "ok":
        raise HTTPException(502, "Navidrome : " + str((data.get("error") or {}).get("message") or "refus"))
    return data


def _when(iso) -> float | None:
    """Date ISO de Subsonic (« 2026-07-12T11:52:45.307Z ») en secondes, None si absente ou illisible."""
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def _song(x: dict) -> dict:
    """Piste Subsonic -> piste du lecteur Mp3 Scene (mêmes champs que les pistes de la bibliothèque, plus `nd`)."""
    return {"id": f"nd:{x['id']}", "nd": x["id"], "title": capitals(x.get("title")), "artist": x.get("artist"),
            "release_name": x.get("album") or "", "nd_album": x.get("albumId"), "duration": x.get("duration"),
            "bitrate": (x.get("bitRate") or 0) * 1000 or None, "genre": x.get("genre") or next((g.get("name") for g in x.get("genres") or [] if g.get("name")), None),
            "added": _when(x.get("created")), "disc": x.get("discNumber") or 1,
            "track": x.get("track"), "year": x.get("year"), "suffix": (x.get("suffix") or "").lower(),
            "cover": f"/api/navidrome/cover/{urllib.parse.quote(x['coverArt'])}" if x.get("coverArt") else None,
            "filename": x.get("path", "").rsplit("/", 1)[-1] or x.get("title") or "",
            # commentaire des tags : la tracklist d'un mix s'y trouve souvent ; Subsonic ne donne pas les .txt du dossier
            "comment": (x.get("comment") or "").strip() or None, "size": x.get("size"),
            "path": x.get("path")}


def _album(x: dict) -> dict:
    return {"id": x["id"], "name": x.get("name") or x.get("title"), "artist": x.get("artist"), "artist_id": x.get("artistId"),
            "year": x.get("year"), "songs": x.get("songCount"), "duration": x.get("duration"), "genre": x.get("genre"),
            "cover": f"/api/navidrome/cover/{urllib.parse.quote(x['coverArt'])}" if x.get("coverArt") else None}


@router.get("/status")
def status(request: Request):
    """Navidrome configuré et joignable ? (l'onglet n'est proposé que si `enabled`)."""
    s = request.app.state.settings
    if not s.navidrome_url:
        return {"enabled": False}
    try:
        call(s, "ping")
        return {"enabled": True, "ok": True}
    except HTTPException as e:
        return {"enabled": True, "ok": False, "error": e.detail}


@router.get("/albums")
def albums(request: Request, type: Literal["newest", "recent", "frequent", "random", "alphabeticalByName", "starred"] = "newest",
           offset: int = Query(0, ge=0, le=100000), size: int = Query(60, ge=1, le=500)):
    data = call(_settings(request), "getAlbumList2", type=type, size=size, offset=offset)
    return [_album(a) for a in (data.get("albumList2") or {}).get("album", [])]


def _songs(s, albums: list[dict], keep=lambda x: True) -> list[dict]:
    """Pistes d'une liste d'albums, dans l'ordre des albums. Dans une bibliothèque de morceaux à l'unité, chaque
    « album » n'a qu'une piste : la liste se montre en pistes. Albums lus en parallèle (serveur local, rapide)."""
    # ponytail: un getAlbum par album (60 au plus par page, 8 à la fois) ; Subsonic n'a pas de liste de pistes récentes
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda a: (call(s, "getAlbum", id=a["id"]).get("album") or {}).get("song", []), albums))
    return [_song(x) for songs in found for x in songs if keep(x)]


@router.get("/tracks")
def tracks(request: Request, type: Literal["newest", "recent", "frequent", "random", "starred"] = "newest",
           offset: int = Query(0, ge=0, le=100000), size: int = Query(60, ge=1, le=100)):
    """Pistes des derniers ajouts, des dernières écoutées, des plus écoutées ou au hasard (pages de `size` albums)."""
    s = _settings(request)
    if type == "random":
        return [_song(x) for x in (call(s, "getRandomSongs", size=size).get("randomSongs") or {}).get("song", [])]
    albums = (call(s, "getAlbumList2", type=type, size=size, offset=offset).get("albumList2") or {}).get("album", [])
    return _songs(s, albums)


@router.get("/artists")
def artists(request: Request):
    data = call(_settings(request), "getArtists")
    return [{"id": a["id"], "name": a.get("name"), "albums": a.get("albumCount")}
            for i in (data.get("artists") or {}).get("index", []) for a in i.get("artist", [])]


@router.get("/artist/{aid}")
def artist(aid: str, request: Request):
    if not re.match(ND_ID, aid):
        raise HTTPException(404, "Artiste introuvable.")
    s = _settings(request)
    a = call(s, "getArtist", id=aid).get("artist") or {}
    albums = sorted(a.get("album", []), key=lambda x: -(x.get("year") or 0))
    # ponytail: toutes les pistes de l'artiste d'un coup ; paginer si un artiste dépasse quelques centaines d'albums
    return {"id": aid, "name": a.get("name"), "albums": [_album(x) for x in albums], "tracks": _songs(s, albums[:300])}


@router.get("/album/{aid}")
def album(aid: str, request: Request):
    if not re.match(ND_ID, aid):
        raise HTTPException(404, "Album introuvable.")
    s = _settings(request)
    a = call(s, "getAlbum", id=aid).get("album") or {}
    try:  # notes de l'album (biographie, description) si Navidrome en a ; facultatif
        notes = (call(s, "getAlbumInfo2", id=aid).get("albumInfo") or {}).get("notes")
    except HTTPException:
        notes = None
    return {**_album({"id": aid, **a}), "starred": bool(a.get("starred")), "tracks": [_song(x) for x in a.get("song", [])],
            "notes": re.sub(r"<[^>]+>", "", notes or "").strip() or None}  # texte seul : jamais de HTML venu d'ailleurs


@router.put("/star/{aid}", status_code=204)
def star(aid: str, request: Request):
    """Album mis en favori dans Navidrome (Subsonic « star »)."""
    if not re.match(ND_ID, aid):
        raise HTTPException(404, "Album introuvable.")
    call(_settings(request), "star", albumId=aid)


@router.delete("/star/{aid}", status_code=204)
def unstar(aid: str, request: Request):
    if not re.match(ND_ID, aid):
        raise HTTPException(404, "Album introuvable.")
    call(_settings(request), "unstar", albumId=aid)


@router.get("/search")
def search(request: Request, q: str = Query(min_length=1, max_length=200)):
    r = call(_settings(request), "search3", query=q, artistCount=20, albumCount=40, songCount=60).get("searchResult3") or {}
    return {"artists": [{"id": a["id"], "name": a.get("name"), "albums": a.get("albumCount")} for a in r.get("artist", [])],
            "albums": [_album(a) for a in r.get("album", [])], "tracks": [_song(x) for x in r.get("song", [])]}


# --- Écoutes : historique et statistiques de Mp3 Scene, et compteur d'écoutes de Navidrome --------------------------
class Listened(BaseModel):
    seconds: float = Field(ge=0, le=MAX_INT)


def _scrobble(s, sid: str, done: bool) -> bool:
    """« En cours » (done=False) ou écoute comptée (done=True) dans Navidrome ; un échec est sans conséquence ici."""
    try:
        call(s, "scrobble", id=sid, submission=str(done).lower())
        return True
    except HTTPException:
        return False


@router.post("/history/{sid}", status_code=204)
def add_play(sid: str, request: Request, bg: BackgroundTasks, user=Depends(current_user), conn=Depends(get_conn)):
    if not re.match(ND_ID, sid):
        raise HTTPException(404, "Piste introuvable.")
    s = _settings(request)
    song = call(s, "getSong", id=sid).get("song")  # titre et artiste viennent de Navidrome, jamais du navigateur
    if not song:
        raise HTTPException(404, "Piste introuvable.")
    keep = {k: v for k, v in _song(song).items() if k not in ("comment", "path")}
    conn.execute("INSERT INTO nd_plays(user_id, nd, song, played_at) VALUES (?,?,?,?)",
                 (user["id"], sid, json.dumps(keep, ensure_ascii=False), time.time()))
    conn.commit()
    bg.add_task(_scrobble, s, sid, False)


@router.put("/history/{sid}", status_code=204)
def set_listened(sid: str, body: Listened, request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    """Temps réellement écouté, comme pour une piste de la bibliothèque. Navidrome compte l'écoute une fois la moitié du
    morceau entendue, ou quatre minutes (règle habituelle des compteurs d'écoutes)."""
    row = conn.execute("SELECT id, song, scrobbled FROM nd_plays WHERE user_id=? AND nd=? ORDER BY played_at DESC, id DESC LIMIT 1",
                       (user["id"], sid)).fetchone()
    if row is None:
        return
    conn.execute("UPDATE nd_plays SET listened=MAX(listened, MIN(?, ? - played_at + 30)) WHERE id=?", (body.seconds, time.time(), row["id"]))
    conn.commit()
    listened = conn.execute("SELECT listened FROM nd_plays WHERE id=?", (row["id"],)).fetchone()[0]
    if not row["scrobbled"] and listened >= min(240, (json.loads(row["song"])["duration"] or 480) / 2) and _scrobble(_settings(request), sid, True):
        conn.execute("UPDATE nd_plays SET scrobbled=1 WHERE id=?", (row["id"],))
        conn.commit()


# --- Artistes : morceaux d'un artiste de la bibliothèque, et noms en double ------------------------------------------
@router.get("/by-artist")
def by_artist(request: Request, name: str = Query(min_length=1, max_length=300)):
    """Morceaux Navidrome d'un artiste de la bibliothèque, retrouvé par son nom (sans casse ni accents)."""
    s = _settings(request)
    same = lambda other: artists_mod.fold(other) == artists_mod.fold(name) or (_bare(name) and _bare(other) == _bare(name))
    found = (call(s, "search3", query=name, artistCount=50, albumCount=0, songCount=0).get("searchResult3") or {}).get("artist", [])
    found = [a for a in found if same(a.get("name") or "")]
    albums = {x["id"]: x for a in found for x in (call(s, "getArtist", id=a["id"]).get("artist") or {}).get("album", [])}
    newest = sorted(albums.values(), key=lambda x: -(x.get("year") or 0))
    ids = {a["id"] for a in found}
    # album à plusieurs artistes (compilation) : ses morceaux à lui seulement, quand Navidrome les détaille
    mine = lambda x: not x.get("artists") or ids & {a.get("id") for a in x["artists"] + (x.get("albumArtists") or [])}
    return {"artists": [{"id": a["id"], "name": a.get("name")} for a in found], "tracks": _songs(s, newest[:100], mine)}


def _bare(name: str) -> str:
    """Nom réduit à ses lettres et chiffres, sans accents : « Tiësto » et « Tiesto », « Snap » et « Snap! »."""
    return "".join(c for c in letters.plain(name) if c.isalnum())


def _odd(name: str) -> bool:
    """Nom aux caractères invisibles (espace sans largeur…) ou aux accents séparés de leur lettre."""
    return unicodedata.normalize("NFC", name) != name or any(unicodedata.category(c) == "Cf" for c in name)


@router.get("/duplicates", dependencies=[Depends(require_admin)])
def duplicates(request: Request, conn=Depends(get_conn)):
    """Artistes de Navidrome au même nom à un accent, un signe ou un espace près, la graphie la plus fournie d'abord."""
    data = call(_settings(request), "getArtists")
    ok, groups = {r[0] for r in conn.execute("SELECT key FROM nd_artist_ok")}, {}
    for a in (a for i in (data.get("artists") or {}).get("index", []) for a in i.get("artist", [])):
        if (key := _bare(a.get("name") or "")) and key not in ok:
            groups.setdefault(key, []).append({"id": a["id"], "name": a["name"], "albums": a.get("albumCount") or 0, "odd": _odd(a["name"])})
    out = [{"key": k, "names": sorted(v, key=lambda x: (x["odd"], -x["albums"]))} for k, v in groups.items() if len(v) > 1]
    return sorted(out, key=lambda g: -sum(x["albums"] for x in g["names"]))


@router.delete("/duplicates", status_code=204, dependencies=[Depends(require_admin)])
def not_duplicates(key: str = Query(min_length=1, max_length=300), conn=Depends(get_conn)):
    """Ce ne sont pas des doublons : le groupe ne revient plus dans la liste. Rien ne change dans Navidrome."""
    conn.execute("INSERT OR IGNORE INTO nd_artist_ok(key) VALUES (?)", (key,))
    conn.commit()


def _cover(s, cid: str, size: int | None):
    if not re.match(ND_ID, cid):
        raise HTTPException(404, "Pochette introuvable.")
    try:
        with urllib.request.urlopen(_url(s, "getCoverArt", id=cid, size=size), timeout=TIMEOUT) as r:
            kind = r.headers.get("Content-Type", "image/jpeg")
            data = r.read(10 * 1024 * 1024)
    except (urllib.error.URLError, OSError):
        raise HTTPException(404, "Pochette introuvable.") from None
    if not kind.startswith("image/"):  # erreur Subsonic en JSON : pas d'image
        raise HTTPException(404, "Pochette introuvable.")
    return Response(data, media_type=kind, headers={"Cache-Control": "private, max-age=86400"})


@router.get("/cover/{cid}")
def cover(cid: str, request: Request, size: int | None = Query(None, ge=32, le=1500)):
    return _cover(_settings(request), cid, size)


def _stream(s, request: Request, sid: str, original: bool, headers: dict | None = None, kbps: int = 320):
    """Son d'une piste relayé depuis Navidrome, requêtes Range comprises (déplacement dans la piste)."""
    if not re.match(ND_ID, sid):
        raise HTTPException(404, "Piste introuvable.")
    params = {"id": sid} if original else {"id": sid, "format": "mp3", "maxBitRate": kbps}
    req = urllib.request.Request(_url(s, "stream", **params))
    if rng := request.headers.get("range"):
        req.add_header("Range", rng)
    try:
        r = urllib.request.urlopen(req, timeout=TIMEOUT)  # noqa: SIM115 (refermé par le générateur)
    except urllib.error.HTTPError as e:
        raise HTTPException(416 if e.code == 416 else 404, "Piste introuvable.") from None
    except (urllib.error.URLError, OSError):
        raise HTTPException(502, "Navidrome injoignable.") from None
    kind = r.headers.get("Content-Type", "audio/mpeg")
    if kind.startswith(("application/json", "text/")):  # erreur Subsonic (piste inconnue…) renvoyée en 200
        r.close()
        raise HTTPException(404, "Piste introuvable.")
    out = {k: r.headers[k] for k in ("Content-Length", "Content-Range", "Accept-Ranges") if r.headers.get(k)}

    def body():
        with r:
            while chunk := r.read(CHUNK):
                yield chunk
    return StreamingResponse(body(), status_code=r.status, media_type=kind, headers={**out, **(headers or {})})


@router.get("/stream/{sid}")
def stream(sid: str, request: Request, original: bool = False, kbps: Literal["128", "192"] | None = None):
    s = _settings(request)
    if not kbps:
        return _stream(s, request, sid, original)
    # économie de données : pendant sa conversion, Navidrome refuse les requêtes Range (Safari les exige, et sans elles
    # pas de déplacement) ; on lui demande de convertir à partir de l'instant voulu
    if not re.match(ND_ID, sid):
        raise HTTPException(404, "Piste introuvable.")
    song, rate = call(s, "getSong", id=sid)["song"], int(kbps) * 125
    if not song.get("duration") or 0 < (song.get("bitRate") or 0) <= int(kbps):  # déjà léger : Navidrome l'envoie tel quel
        return _stream(s, request, sid, True)

    def convert(start):
        skip = start % rate  # Navidrome part d'une seconde ronde
        try:
            with urllib.request.urlopen(_url(s, "stream", id=sid, format="mp3", maxBitRate=kbps, timeOffset=start // rate), timeout=TIMEOUT) as r:
                r.read(skip)
                while chunk := r.read(CHUNK):
                    yield chunk
        except (urllib.error.URLError, OSError):
            return  # coupé en route : la fin est complétée, le lecteur passe à la suite
    return light(request, song["duration"], int(kbps), convert)


# --- Chromecast : URL signées, comme pour les pistes de la bibliothèque ------------------------------------------
CAST_CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Expose-Headers": "Content-Range, Accept-Ranges, Content-Length"}


def _signed(request: Request, sid: str, exp: str, sig: str):
    s = request.app.state.settings
    if not check_track_sig(s.secret_key, f"nd:{sid}", exp, sig, time.time()):
        raise HTTPException(403, "Lien de diffusion invalide ou expiré.")
    if not s.navidrome_url:
        raise HTTPException(404, "Navidrome n'est pas configuré.")
    return s


@cast_router.api_route("/cast/nd/{sid}", methods=["GET", "HEAD"])
def cast_stream(sid: str, request: Request, exp: str = "", sig: str = "", original: bool = False):
    return _stream(_signed(request, sid, exp, sig), request, sid, original, CAST_CORS)


@cast_router.get("/cast/nd/{sid}/cover")
def cast_cover(sid: str, request: Request, exp: str = "", sig: str = ""):
    s = _signed(request, sid, exp, sig)
    song = call(s, "getSong", id=sid).get("song") or {}
    if not song.get("coverArt"):
        raise HTTPException(404, "Pochette introuvable.")
    return _cover(s, song["coverArt"], 600)
