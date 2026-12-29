"""Tracklists des compilations mixées (pistes de 20 minutes ou plus sans chapitres) lues sur Discogs, avec le jeton
DISCOGS_TOKEN. Une tracklist n'est gardée que si elle a autant de disques que la release a de longues pistes ; avec
des durées, il faut en plus que leur somme tienne dans la durée de chaque piste : elle devient des chapitres. Sans
durées, il faut que le titre Discogs corresponde au nom de la release : la liste des morceaux est affichée sans temps.
Chaque release n'est interrogée qu'une fois ; une requête lente ou refusée est réessayée trois fois, puis une panne
qui dure arrête le passage, repris après le scan suivant.
Ensuite, les styles Discogs de chaque release (« Tech House », « Progressive House »), lus dans les résultats de recherche."""
import logging
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse

from . import db
from .coversearch import _json, clean_title

log = logging.getLogger(__name__)
LONG = 1200  # secondes : une piste plus longue est un mix
PAUSE = 1.1  # Discogs accepte 60 requêtes par minute avec un jeton
SEARCH = "https://api.discogs.com/database/search?"
# releases dont aucune longue piste n'a de chapitres ; les émissions de radio ne sont pas sur Discogs
TODO = ("SELECT r.id, r.name, r.title, r.artist, r.catalog FROM releases r WHERE r.discogs_done IS NULL AND r.cue_done=1"
        " AND r.category NOT LIKE '%Radio%'"
        " AND EXISTS (SELECT 1 FROM tracks t WHERE t.release_id=r.id AND t.duration>=:long)"
        " AND NOT EXISTS (SELECT 1 FROM tracks t JOIN chapters c ON c.track_id=t.id WHERE t.release_id=r.id AND t.duration>=:long)"
        " ORDER BY r.id LIMIT 50")
# toutes les releases, les plus récentes d'abord (ajoutées au dernier scan) ; lives et émissions ne sont pas sur Discogs
STYLES_TODO = ("SELECT r.id, r.name, r.title, r.artist, r.catalog FROM releases r WHERE r.styles_done IS NULL AND r.hidden=0"
               " AND r.category NOT LIKE '%Radio%' AND r.category NOT LIKE '%Live%' ORDER BY r.id DESC LIMIT 50")
_lock = threading.Lock()


def start(settings) -> None:
    """Lance le passage en arrière-plan, s'il y a un jeton et qu'il ne tourne pas déjà."""
    if settings.discogs_token and _lock.acquire(blocking=False):
        threading.Thread(target=_run, args=(settings,), daemon=True, name="discogs").start()


def _run(settings):
    try:
        conn = db.connect(settings.data_dir)
        try:
            log.info("tracklists Discogs : %d release(s) complétée(s)", fetch(conn, settings.discogs_token))
            log.info("styles Discogs : %d release(s) complétée(s)", styles(conn, settings.discogs_token))
        finally:
            conn.close()
    except Exception:
        log.exception("recherche Discogs interrompue, reprise après le prochain scan")
    finally:
        _lock.release()


def _caller(token, get, pause):
    headers = {"Authorization": f"Discogs token={token}"}

    def call(url, tries=3):
        time.sleep(pause)
        try:
            return get(url, headers)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {}
            if tries > 1 and (e.code == 429 or e.code >= 500):
                return _again(url, tries)
            raise
        except (TimeoutError, urllib.error.URLError):  # Discogs lent ou coupure passagère : on réessaie avant d'arrêter
            if tries > 1:
                return _again(url, tries)
            raise

    def _again(url, tries):
        time.sleep(pause * 20)
        return call(url, tries - 1)
    return call


def fetch(conn, token, get=_json, pause=PAUSE) -> int:
    """Interroge Discogs pour les releases en attente ; renvoie le nombre de releases qui ont reçu une tracklist."""
    call = _caller(token, get, pause)

    done = 0
    while rows := conn.execute(TODO, {"long": LONG}).fetchall():
        for r in rows:
            files = conn.execute("SELECT id, duration FROM tracks WHERE release_id=? AND duration>=? ORDER BY disc, relpath",
                                 (r["id"], LONG)).fetchall()
            found = _search(r, [f["duration"] for f in files], call)
            if found:
                done += 1
                for f, disc in zip(files, found["discs"]):
                    if found["timed"]:
                        starts = [sum(d for *_, d in disc[:i]) for i in range(len(disc))]
                        conn.executemany("INSERT INTO chapters(track_id, pos, start, artist, title) VALUES (?,?,?,?,?)",
                                         [(f["id"], i, s, a, t) for i, ((a, t, _), s) in enumerate(zip(disc, starts)) if s < f["duration"]])
                    else:
                        conn.executemany("INSERT INTO tracklists(track_id, pos, artist, title) VALUES (?,?,?,?)",
                                         [(f["id"], i, a, t) for i, (a, t, _) in enumerate(disc)])
            conn.execute("UPDATE releases SET discogs_done=? WHERE id=?", (2 if found else 1, r["id"]))
            conn.commit()
    return done


def styles(conn, token, get=_json, pause=PAUSE) -> int:
    """Styles Discogs des releases en attente ; renvoie le nombre de releases qui en ont reçu."""
    call, done = _caller(token, get, pause), 0
    while rows := conn.execute(STYLES_TODO).fetchall():
        for r in rows:
            found = _styles(r, call)
            conn.executemany("INSERT OR IGNORE INTO release_styles(release_id, style) VALUES (?,?)", [(r["id"], x) for x in found])
            conn.execute("UPDATE releases SET styles_done=? WHERE id=?", (2 if found else 1, r["id"]))
            conn.commit()
            done += bool(found)
    return done


def _styles(r, call) -> list[str]:
    """Styles du premier résultat de recherche dont le titre (sans l'artiste) correspond au nom de la release."""
    for q in _queries(r):
        for hit in call(SEARCH + urllib.parse.urlencode({"type": "release", "per_page": 5, **q})).get("results", [])[:3]:
            if hit.get("style") and same_title((hit.get("title") or "").split(" - ", 1)[-1], r["name"]):
                return [x.strip() for x in hit["style"] if x.strip()][:6]
    return []


def _queries(r) -> list[dict]:
    """Recherches Discogs d'une release : numéro de catalogue d'abord, puis artiste et titre."""
    title = query(r["title"] or r["name"])
    who = (r["artist"] or "").replace("_", " ")
    if who.lower() not in ("", "va", "various", "various artists") and not title.lower().startswith(who.lower()):
        title = f"{who} {title}"
    return ([{"catno": r["catalog"]}] if r["catalog"] else []) + [{"q": title}]


def _search(r, durations, call):
    """Première release Discogs qui convient : numéro de catalogue d'abord, puis artiste et titre."""
    seen = set()
    for q in _queries(r):
        for hit in call(SEARCH + urllib.parse.urlencode({"type": "release", "per_page": 5, **q})).get("results", [])[:2]:
            if hit.get("id") in seen or not hit.get("resource_url"):
                continue
            seen.add(hit["id"])
            rel = call(hit["resource_url"])
            found = fit(rel, durations)
            if found and (found["timed"] or same_title(rel.get("title") or "", r["name"])):
                return found
    return None


def query(title: str) -> str:
    """« Defected_MK_In_The_House-2CD » -> « Defected MK In The House » : sans soulignés, disques, étiquettes ni « Mixed By »."""
    # sans les étiquettes de la scène collées au titre : « -FREEWEB », « -NEW9164 », « -DR018 »
    t = re.sub(r"-[A-Z0-9.]+(?=-|$)", "", clean_title(title.replace("_", " ")) or "")
    return re.sub(r"\s+", " ", re.sub(r"\b(?:mixed|compiled|selected)(?: and \w+)? by\b|\bpresents\b", " ", t, flags=re.I)).strip()


def fit(rel: dict, durations: list[float]) -> dict | None:
    """{timed, discs: [[(artiste, titre, durée)]]} si la tracklist a un disque par longue piste (et, minutée, des durées
    qui tiennent dans chacune à 3 % ou une minute près) ; None sinon."""
    discs = {}
    for t in rel.get("tracklist") or []:
        if t.get("type_", "track") != "track":
            continue  # titres de section, index
        m = re.match(r"\s*(?:CD|DVD)?\s*(\d+)\s*[-.]", t.get("position") or "", re.I)
        discs.setdefault(int(m[1]) if m else 1, []).append(t)
    groups = [discs[k] for k in sorted(discs)]
    if not groups or len(groups) != len(durations):
        return None
    timed = all(secs(t.get("duration")) for g in groups for t in g)
    if timed and any(abs(sum(secs(t["duration"]) for t in g) - d) > max(60, 0.03 * d) for g, d in zip(groups, durations)):
        return None
    return {"timed": timed, "discs": [[(artist(t.get("artists") or rel.get("artists") or []), (t.get("title") or "").strip(),
                                        secs(t.get("duration"))) for t in g] for g in groups]}


def secs(v: str | None) -> int:
    """« 4:05 » ou « 1:02:03 » en secondes ; 0 si absent ou illisible."""
    if not v or not re.fullmatch(r"\d+(?::\d\d){1,2}", v.strip()):
        return 0
    n = 0
    for p in v.strip().split(":"):
        n = n * 60 + int(p)
    return n


def artist(arts: list[dict]) -> str:
    """Artistes d'une piste Discogs : « MK Feat. Alana », sans les « (2) » d'homonymie ni les « * » ; « Various » : vide."""
    out = ""
    for a in arts:
        name = re.sub(r"\s\(\d+\)$", "", (a.get("anv") or a.get("name") or "").strip()).rstrip("*")
        j = (a.get("join") or "").strip()
        out += name + (", " if j == "," else f" {j} " if j else "")
    out = out.strip(" ,")
    return "" if out.lower() in ("various", "various artists") else out


def _fold(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower())


def same_title(title: str, name: str) -> bool:
    """Vrai si au moins deux tiers des mots du titre Discogs (trois lettres ou plus) sont dans le nom de la release."""
    words = [w for w in _fold(title).split() if len(w) >= 3]
    have = set(_fold(name).split())
    return bool(words) and sum(w in have for w in words) * 3 >= len(words) * 2
