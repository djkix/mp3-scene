"""Liens de partage : une release, une playlist ou un morceau écoutable sans compte, pendant 7 jours, par un lien secret révocable."""
import html
import secrets
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from . import db
from .deps import MAX_INT, Id, current_user, get_conn
from .routes_media import COVER_CACHE, _find_cover, _track_file
from .security import SHARE_TTL, check_share

router = APIRouter(dependencies=[Depends(current_user)])
public_router = APIRouter()  # hors /api/ : sans session, protégé par le jeton signé
SHARE_PAGE = __import__("pathlib").Path(__file__).resolve().parent.parent / "static" / "share.html"

# pistes d'un partage, dans l'ordre d'écoute
TRACKS = {"r": "SELECT t.id, t.title, t.artist, t.duration, t.relpath FROM tracks t WHERE t.release_id=?"
               " ORDER BY t.disc, t.relpath",
          "p": "SELECT t.id, t.title, t.artist, t.duration, t.relpath FROM playlist_tracks pt JOIN tracks t"
               " ON t.id=pt.track_id WHERE pt.playlist_id=? ORDER BY pt.position, t.id",
          "t": "SELECT t.id, t.title, t.artist, t.duration, t.relpath FROM tracks t WHERE t.id=?"}
NAME = {"r": "SELECT name FROM releases WHERE id=?", "p": "SELECT name FROM playlists WHERE id=?",
        "t": "SELECT COALESCE(NULLIF(artist, '') || ' - ', '') || COALESCE(NULLIF(title, ''), relpath) AS name FROM tracks WHERE id=?"}
KINDS = {"r": "release", "p": "playlist", "t": "track"}


class Share(BaseModel):
    kind: Literal["release", "playlist", "track"]
    id: int = Field(ge=1, le=MAX_INT)


@router.post("/api/share")
def create_share(body: Share, request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    kind = body.kind[0]
    row = conn.execute(NAME[kind] + (" AND user_id=? AND rules IS NULL" if kind == "p" else ""),
                       (body.id, user["id"]) if kind == "p" else (body.id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Élément introuvable.")
    now = time.time()
    token = secrets.token_urlsafe(18)
    conn.execute("DELETE FROM shares WHERE expires_at<?", (now,))
    conn.execute("INSERT INTO shares(token, user_id, kind, item_id, created_at, expires_at) VALUES (?,?,?,?,?,?)",
                 (token, user["id"], kind, body.id, now, now + SHARE_TTL))
    conn.commit()
    return {"url": f"{request.app.state.settings.public_url}/s/{token}", "expires": int(now + SHARE_TTL)}


@router.get("/api/shares")
def list_shares(request: Request, user=Depends(current_user), conn=Depends(get_conn)):
    """Liens de partage en cours de l'utilisateur, les plus récents d'abord."""
    base = request.app.state.settings.public_url
    return [{"id": r["id"], "kind": KINDS[r["kind"]], "name": r["name"],
             "url": f"{base}/s/{r['token']}", "created_at": r["created_at"], "expires_at": r["expires_at"],
             "opens": r["opens"]} for r in conn.execute(
        "SELECT s.*, COALESCE(r.name, p.name, COALESCE(NULLIF(t.artist, '') || ' - ', '') || COALESCE(NULLIF(t.title, ''), t.relpath))"
        " AS name FROM shares s LEFT JOIN releases r ON s.kind='r' AND r.id=s.item_id"
        " LEFT JOIN playlists p ON s.kind='p' AND p.id=s.item_id LEFT JOIN tracks t ON s.kind='t' AND t.id=s.item_id WHERE s.user_id=? AND s.expires_at>=?"
        " ORDER BY s.created_at DESC, s.id DESC", (user["id"], time.time()))]


@router.delete("/api/shares/{share_id}", status_code=204)
def revoke_share(share_id: Id, user=Depends(current_user), conn=Depends(get_conn)):
    conn.execute("DELETE FROM shares WHERE id=? AND user_id=?", (share_id, user["id"]))
    conn.commit()


def _shared(request: Request, token: str, opened: bool = False):
    """(connexion, kind, id) d'un lien valide ; 404 sinon, sans distinguer invalide, expiré ou révoqué."""
    settings = request.app.state.settings
    conn = db.connect(settings.data_dir)
    row = conn.execute("SELECT id, kind, item_id FROM shares WHERE token=? AND expires_at>=?", (token, time.time())).fetchone()
    if row is not None:
        if opened:
            conn.execute("UPDATE shares SET opens=opens+1 WHERE id=?", (row["id"],))
            conn.commit()
        return conn, row["kind"], row["item_id"]
    # ponytail: liens signés de la 1.15.0, sans ligne en base donc non révocables ; à retirer après le 24/11/2026
    found = check_share(settings.secret_key, token, time.time())
    if found is None:
        conn.close()
        raise HTTPException(404, "Lien de partage invalide ou expiré.")
    return conn, *found


@public_router.get("/s/{token}")
def share_page(token: str, request: Request):
    """Page publique, avec son aperçu (WhatsApp, Messages…) : nom et pochette du partage. L'ouverture n'est comptée
    qu'à la lecture de /info, pour que la visite du robot d'aperçu ne compte pas."""
    conn, kind, item_id = _shared(request, token)
    try:
        row = conn.execute(NAME[kind], (item_id,)).fetchone()
    finally:
        conn.close()
    name = html.escape(row["name"] if row else "Mp3 Scene")
    url = f"{request.app.state.settings.public_url}/s/{token}"
    meta = (f'<meta property="og:type" content="music.song"><meta property="og:site_name" content="Mp3 Scene">'
            f'<meta property="og:title" content="{name}"><meta property="og:description" content="Écouter sur Mp3 Scene">'
            f'<meta property="og:url" content="{url}"><meta property="og:image" content="{url}/cover">'
            f'<meta name="twitter:card" content="summary">')
    page = SHARE_PAGE.read_text(encoding="utf-8").replace("<title>Mp3 Scene</title>", f"<title>{name} · Mp3 Scene</title>{meta}", 1)
    return HTMLResponse(page, headers={"Cache-Control": "no-cache", "Referrer-Policy": "no-referrer"})


@public_router.get("/s/{token}/cover")
def share_cover(token: str, request: Request):
    """Pochette du partage (celle de la release du premier morceau d'une playlist) : aperçu et page publique."""
    conn, kind, item_id = _shared(request, token)
    try:
        rid = item_id if kind == "r" else (conn.execute(
            "SELECT release_id FROM tracks WHERE id=?" if kind == "t" else
            "SELECT t.release_id FROM playlist_tracks pt JOIN tracks t ON t.id=pt.track_id WHERE pt.playlist_id=?"
            " ORDER BY pt.position, t.id LIMIT 1", (item_id,)).fetchone() or [None])[0]
        if rid is None:
            raise HTTPException(404, "Pochette introuvable.")
        path, data, mime = _find_cover(request, conn, rid)
    finally:
        conn.close()
    return FileResponse(path, media_type=mime, headers=COVER_CACHE) if path else Response(data, media_type=mime, headers=COVER_CACHE)


@public_router.get("/s/{token}/info")
def share_info(token: str, request: Request):
    conn, kind, item_id = _shared(request, token, opened=True)
    try:
        row = conn.execute(NAME[kind], (item_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Lien de partage invalide ou expiré.")
        tracks = [{"id": t["id"], "title": t["title"] or t["relpath"].rsplit("/", 1)[-1], "artist": t["artist"],
                   "duration": t["duration"]} for t in conn.execute(TRACKS[kind], (item_id,))]
        return {"name": row["name"], "tracks": tracks}
    finally:
        conn.close()


@public_router.get("/s/{token}/track/{track_id}")
def share_track(token: str, track_id: int, request: Request):
    conn, kind, item_id = _shared(request, token)
    try:
        if not 1 <= track_id <= MAX_INT or all(t["id"] != track_id for t in conn.execute(TRACKS[kind], (item_id,))):
            raise HTTPException(404, "Piste introuvable.")  # le jeton ne donne accès qu'à ses propres pistes
        # formats lus par les navigateurs servis tels quels : un lien public ne déclenche pas de conversion ffmpeg
        return _track_file(request, conn, track_id, original=True)
    finally:
        conn.close()
