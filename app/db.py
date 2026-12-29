import datetime
import os
import re
import sqlite3
from pathlib import Path

from app import artists, genres, letters, nfo
from app.naming import album_like, capitals, group, kind, known_show, looks_live, one_song, parse_release_name, radio, shifted_tags, unwrap

SCHEMA = Path(__file__).with_name("schema.sql")
# index de recherche des noms de release : texte aux lettres spéciales réduites, voir letters.index_sql
_NEW, _OLD = letters.index_sql("new.name"), letters.index_sql("old.name")
SEARCH_TRIGGERS = f"""
DROP TRIGGER IF EXISTS releases_ai; DROP TRIGGER IF EXISTS releases_ad; DROP TRIGGER IF EXISTS releases_au;
CREATE TRIGGER releases_ai AFTER INSERT ON releases BEGIN
  INSERT INTO releases_fts(rowid, name) VALUES (new.id, {_NEW});
END;
CREATE TRIGGER releases_ad AFTER DELETE ON releases BEGIN
  INSERT INTO releases_fts(releases_fts, rowid, name) VALUES ('delete', old.id, {_OLD});
END;
CREATE TRIGGER releases_au AFTER UPDATE OF name ON releases BEGIN
  INSERT INTO releases_fts(releases_fts, rowid, name) VALUES ('delete', old.id, {_OLD});
  INSERT INTO releases_fts(rowid, name) VALUES (new.id, {_NEW});
END;
"""
# toutes les écoutes, bibliothèque et Navidrome, avec ce que les statistiques en lisent. Recréée à chaque démarrage, après
# les migrations : une vue sur une colonne pas encore ajoutée bloquerait les ALTER TABLE
ALL_PLAYS = """CREATE VIEW all_plays AS
  SELECT p.user_id, p.played_at, p.listened, p.rowid AS rid, t.id AS track_id, NULL AS nd, NULL AS song,
    COALESCE(t.artist, r.tag_artist, r.artist) AS artist, COALESCE(t.artist || ' - ', '') || COALESCE(capitals(t.title), t.relpath) AS label,
    COALESCE(t.genre, r.genre) AS genre, r.grp, r.id AS release_id, r.name AS release_name
  FROM plays p JOIN tracks t ON t.id=p.track_id JOIN releases r ON r.id=t.release_id
  UNION ALL
  SELECT user_id, played_at, listened, id, NULL, nd, song, song->>'$.artist', COALESCE(song->>'$.artist' || ' - ', '') || COALESCE(song->>'$.title', ''),
    song->>'$.genre', NULL, NULL, NULL
  FROM nd_plays"""
VERSION = 1  # PRAGMA user_version ; à incrémenter avec une migration si le schéma change


# release Hi-Res : une piste au-delà de la qualité CD (plus de 16 bits ou de 48 kHz, lus dans les tags)
HIRES_SQL = "SELECT COALESCE(MAX(bits > 16 OR sample_rate > 48000), 0) FROM tracks WHERE release_id={}"
# release sans perte (Lossless) : une piste d'un format sans perte, d'après l'extension
# ponytail: l'ALAC (.m4a) n'est pas repéré, l'extension est celle de l'AAC ; lire info.codec si la bibliothèque en a
LOSSLESS = (".flac", ".wav", ".aif", ".aiff", ".wv", ".ape")
LOSSLESS_SQL = ("SELECT COALESCE(MAX(" + " OR ".join(f"lower(relpath) LIKE '%{e}'" for e in LOSSLESS)
                + "), 0) FROM tracks WHERE release_id={}")

def init(data_dir: Path) -> None:
    """Crée le répertoire, la base et le schéma. Appelé une fois au démarrage, avant tout `connect`."""
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = connect(data_dir)
    try:
        found = conn.execute("PRAGMA user_version").fetchone()[0]
        if found > VERSION:
            raise RuntimeError(f"La base {data_dir / 'mp3scene.db'} est en version {found}, plus récente que celle "
                               f"de cette application ({VERSION}) : mettez l'application à jour ou restaurez une "
                               "sauvegarde de data/.")
        conn.execute("PRAGMA journal_mode=WAL")  # persistant dans le fichier
        for p in data_dir.glob("mp3scene.db*"):  # base créée par une version antérieure (0644) : lisible par l'appli seule
            os.chmod(p, 0o600)
        # base neuve, ou existante non marquée (0) : le schéma actuel est la version 1
        conn.execute("DROP VIEW IF EXISTS all_plays")  # recréée plus bas
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        # 1.85.35 : recherche sans les lettres spéciales (« Sundfor » trouve « Sundfør ») ; index refait une fois
        if "search_letters" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.executescript("BEGIN IMMEDIATE;" + SEARCH_TRIGGERS + "INSERT INTO releases_fts(releases_fts) VALUES ('delete-all');"
                               f"INSERT INTO releases_fts(rowid, name) SELECT id, {letters.index_sql('name')} FROM releases;"
                               "ALTER TABLE scan_state ADD COLUMN search_letters INTEGER; COMMIT;")
        # colonne ajoutée en 1.17.0 ; sans changer VERSION, pour qu'une image plus ancienne ouvre encore la base
        if "has_cover" not in {r[1] for r in conn.execute("PRAGMA table_info(releases)")}:
            conn.execute("ALTER TABLE releases ADD COLUMN has_cover INTEGER")
        if "released_at" not in {r[1] for r in conn.execute("PRAGMA table_info(releases)")}:  # ajoutée en 1.29.0
            conn.execute("ALTER TABLE releases ADD COLUMN released_at REAL")
        if "daily_at" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:  # ajoutée en 1.34.0
            conn.execute("ALTER TABLE scan_state ADD COLUMN daily_at INTEGER")
        # 1.80.0 : un .txt tient lieu de NFO ; les releases sans NFO sont relistées une fois au prochain scan
        # (mtime remis à zéro) pour découvrir le leur. Pistes, favoris et écoutes sont conservés.
        # 1.83.0 : l'année est aussi lue dans les tags ; les pistes des releases sans année sont relues une fois
        if "tag_year" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN tag_year INTEGER")
            conn.execute("UPDATE tracks SET tags_read=0 WHERE release_id IN (SELECT id FROM releases WHERE year IS NULL)")
            conn.execute("UPDATE releases SET tags_done=0 WHERE year IS NULL")
            conn.execute("UPDATE releases SET has_cover=NULL WHERE has_cover=0")  # image cherchée aussi dans les pistes suivantes
        if "dupes_checked" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:  # 1.85.3, voir scanner
            conn.execute("ALTER TABLE scan_state ADD COLUMN dupes_checked INTEGER")
        # 1.85.24 : fréquence et résolution des pistes lues avec les tags ; les pistes sans perte (pas les MP3, jamais
        # Hi-Res) sont relues une fois au prochain scan pour repérer les releases Hi-Res
        if "hires_read" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN hires_read INTEGER")
            conn.execute("UPDATE tracks SET tags_read=0 WHERE lower(relpath) NOT LIKE '%.mp3'")
        # 1.85.24 : les pochettes tronquées sont lues ; les vignettes retenues vides (« pas de pochette ») sont refaites
        if "thumbs_retry" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN thumbs_retry INTEGER")
            for p in (data_dir / "thumbs").glob("*.jpg"):
                if p.stat().st_size == 0:
                    p.unlink(missing_ok=True)
        # 1.85.21 : partage d'un morceau seul (kind 't') ; 1.85.26 : d'un morceau Navidrome (kind 'n', colonnes nd et name).
        # La contrainte CHECK ne se modifie qu'en recréant la table
        if "'n'" not in conn.execute("SELECT sql FROM sqlite_master WHERE name='shares'").fetchone()[0]:
            sql = SCHEMA.read_text(encoding="utf-8")
            start = sql.index("CREATE TABLE IF NOT EXISTS shares(")
            conn.execute("ALTER TABLE shares RENAME TO shares_old")
            conn.execute(sql[start:sql.index(";", start)])
            cols = "id, token, user_id, kind, item_id, created_at, expires_at, opens"
            conn.execute(f"INSERT INTO shares({cols}) SELECT {cols} FROM shares_old")
            conn.execute("DROP TABLE shares_old")
        # 1.85.16 : release qui a un sous-dossier « Bonus » relistée une fois, pour qu'il devienne son disque suivant
        if "bonus_discs" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN bonus_discs INTEGER")
            for (p,) in conn.execute("SELECT path FROM releases WHERE lower(path) LIKE '%/bonus%' OR lower(path) LIKE '%/extra%'").fetchall():
                conn.execute("UPDATE releases SET mtime=0 WHERE path=?", (p.rsplit("/", 1)[0],))
        # 1.85.10 : de nouveau, pour les pistes des sous-dossiers d'un disque (« Dmc Commercial Collection 204/Disk2/title »)
        if "series_deep" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN series_deep INTEGER")
            conn.execute("UPDATE releases SET mtime=0 WHERE path LIKE '%/-=%=-/%' AND path NOT LIKE '%/%/%/%'")
        # 1.85.7 : releases des séries de compilations relistées une fois, pour que leurs sous-dossiers deviennent leurs disques
        if "series_discs" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN series_discs INTEGER")
            conn.execute("UPDATE releases SET mtime=0 WHERE path LIKE '%/-=%=-/%' AND path NOT LIKE '%/%/%/%'")
        # 1.85.2 : dossiers de Live & Radio aux sets en vrac relistés une fois au prochain scan, pour qu'il en fasse
        # une release par fichier (favoris et écoutes de ces dossiers repartent de zéro)
        if "bulk_split" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN bulk_split INTEGER")
            conn.execute("UPDATE releases SET mtime=0 WHERE track_count>1 AND (lower(path) LIKE '%live%' OR lower(path) LIKE '%radio%')"
                         " AND (name LIKE '%=-' OR name LIKE '-=%' OR lower(name) LIKE '%collection%')")
        # 1.85.1 : les photos d'artistes et de festivals restées vides (souvent une panne passagère de Deezer) sont
        # cherchées de nouveau à la prochaine visite de leur page
        if "photo_retry" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN photo_retry INTEGER")
            for sub in ("artists", "events"):
                for f in (data_dir / sub).glob("*.jpg") if (data_dir / sub).is_dir() else ():
                    if not f.stat().st_size and not f.with_suffix(".none").exists():
                        f.unlink()
        # 1.84.5 : forme d'onde en volume moyen (RMS) au lieu des crêtes ; les formes d'onde gardées sont recalculées
        # à la prochaine écoute de chaque piste
        if "wave_rms" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN wave_rms INTEGER")
            conn.execute("DELETE FROM waveforms")
        if "txt_nfo" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN txt_nfo INTEGER")
            conn.execute("UPDATE releases SET mtime=0 WHERE has_nfo=0")
        # colonnes ajoutées en 1.36.0 (année corrigée) et en 1.37.0
        for table, col, kind in (("overrides", "year", "INTEGER"), ("overrides", "hidden", "INTEGER"), ("overrides", "cover", "INTEGER"),
                                 ("releases", "label", "TEXT"), ("releases", "catalog", "TEXT"),
                                 ("releases", "hidden", "INTEGER NOT NULL DEFAULT 0"), ("playlists", "rules", "TEXT"),
                                 ("releases", "cue_done", "INTEGER"),  # NULL : fichiers .cue pas encore lus
                                 ("tracks", "bpm", "REAL"), ("tracks", "key", "TEXT"),  # ajoutées en 1.61.0
                                 ("releases", "nfo_indexed", "INTEGER"),  # NULL : texte du NFO pas encore indexé (1.65.0)
                                 ("waveforms", "loudness", "REAL"),  # volume moyen, 1.79.0
                                 ("tracks", "year", "INTEGER"),  # année des tags, 1.83.0
                                 ("tracks", "sample_rate", "INTEGER"), ("tracks", "bits", "INTEGER"),  # 1.85.24
                                 ("releases", "hires", "INTEGER NOT NULL DEFAULT 0"),
                                 ("releases", "lossless", "INTEGER NOT NULL DEFAULT 0"),  # 1.85.30
                                 ("play_errors", "ignored", "INTEGER NOT NULL DEFAULT 0"),  # 1.85.31
                                 ("tracks", "comment_read", "INTEGER"),  # NULL : commentaire des tags pas lu (1.85.39)
                                 ("releases", "tracklist_url", "TEXT"),  # page 1001Tracklists choisie (1.85.39)
                                 ("releases", "discogs_done", "INTEGER"),  # NULL : pas encore cherchée sur Discogs (1.85.40)
                                 ("releases", "styles_done", "INTEGER")):  # NULL : styles Discogs pas encore cherchés (1.85.43)
            if col not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
        # 1.85.30 : Hi-Res selon la résolution seule, le FLAC et le WAV marqués Lossless (calculés une fois ici,
        # puis par le scanner)
        if "lossless_split" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN lossless_split INTEGER")
            conn.execute("UPDATE releases SET hires=(" + HIRES_SQL.format("releases.id") + "), lossless=("
                         + LOSSLESS_SQL.format("releases.id") + ")")
        # 1.85.43 : multi-CD aux pistes dans un seul dossier (« 101-… », « 201-… ») : disques lus dans le nom des fichiers
        if "flat_discs" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN flat_discs INTEGER")
            rows = conn.execute("SELECT release_id, id, relpath FROM tracks WHERE release_id IN"
                                " (SELECT release_id FROM tracks GROUP BY release_id HAVING max(disc)=1 AND count(*)>1)"
                                " AND instr(relpath, '/')=0 ORDER BY release_id").fetchall()
            by = {}
            for r in rows:
                by.setdefault(r[0], []).append(r)
            for ts in by.values():
                if discs := flat_discs([t[2] for t in ts]):
                    conn.executemany("UPDATE tracks SET disc=? WHERE id=?", [(d, t[1]) for d, t in zip(discs, ts)])
        # 1.85.40 : la tracklist d'un NFO n'était lue qu'à sa première indexation ; celles des releases à longues pistes
        # encore sans chapitres sont relues une fois avec l'analyseur actuel (durées en fin de ligne, en-têtes « CD1 »…)
        if "nfo_rechapter" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN nfo_rechapter INTEGER")
            conn.execute("UPDATE releases SET nfo_indexed=2 WHERE has_nfo=1 AND nfo_indexed=3"
                         " AND EXISTS (SELECT 1 FROM tracks t WHERE t.release_id=releases.id AND t.duration>=600)"
                         " AND NOT EXISTS (SELECT 1 FROM tracks t JOIN chapters c ON c.track_id=t.id WHERE t.release_id=releases.id)")
        # 1.85.46 : une tracklist de .txt s'arrêtait à « [unknown] - ID » ; les mixes qui ont une liste sont relus une fois
        if "nfo_plain2" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN nfo_plain2 INTEGER")
            conn.execute("UPDATE releases SET nfo_indexed=2 WHERE has_nfo=1 AND nfo_indexed=3"
                         " AND EXISTS (SELECT 1 FROM tracks t JOIN tracklists l ON l.track_id=t.id WHERE t.release_id=releases.id)")
        # 1.85.45 : tous les .nfo et .txt du dossier sont lus, et les tracklists sans temps des .txt de mixes gardées
        # en liste : les releases à un long mix encore sans chapitres ni liste sont relues une fois
        if "nfo_plain" not in {r[1] for r in conn.execute("PRAGMA table_info(scan_state)")}:
            conn.execute("ALTER TABLE scan_state ADD COLUMN nfo_plain INTEGER")
            conn.execute("UPDATE releases SET nfo_indexed=2 WHERE has_nfo=1 AND nfo_indexed=3"
                         " AND EXISTS (SELECT 1 FROM tracks t WHERE t.release_id=releases.id AND t.duration>=600)"
                         " AND NOT EXISTS (SELECT 1 FROM tracks t JOIN chapters c ON c.track_id=t.id WHERE t.release_id=releases.id)"
                         " AND NOT EXISTS (SELECT 1 FROM tracks t JOIN tracklists l ON l.track_id=t.id WHERE t.release_id=releases.id)")
        # 1.85.32 : temps réellement écouté, mesuré par le lecteur. Les écoutes d'avant sont estimées : la durée de la
        # piste, au plus le temps passé avant l'écoute suivante du même compte
        if "listened" not in {r[1] for r in conn.execute("PRAGMA table_info(plays)")}:
            conn.execute("ALTER TABLE plays ADD COLUMN listened REAL NOT NULL DEFAULT 0")
            conn.executemany("UPDATE plays SET listened=? WHERE rowid=?", conn.execute(
                "SELECT MIN(COALESCE(t.duration, 0), COALESCE(LEAD(p.played_at) OVER (PARTITION BY p.user_id ORDER BY p.played_at, p.rowid)"
                " - p.played_at, 1e9)), p.rowid FROM plays p JOIN tracks t ON t.id=p.track_id").fetchall())
        conn.execute(ALL_PLAYS)
        classify(conn)  # données rangées par une version antérieure : mêmes règles que le scanner d'aujourd'hui
        conn.execute("INSERT OR IGNORE INTO scan_state(id) VALUES (1)")
        conn.execute(f"PRAGMA user_version = {VERSION}")
        conn.commit()
    finally:
        conn.close()


def classify(conn) -> None:
    """Réapplique toutes les règles de classement aux releases en base : genres, groupes, année, artistes,
    catégories, puis corrections manuelles. Sans effet au second passage."""
    # numéro de piste dans le champ artiste : artiste et titre repris du nom du fichier
    for t in conn.execute("SELECT id, release_id, artist, title, relpath FROM tracks WHERE length(artist)<=3 AND artist NOT GLOB '*[^0-9]*'").fetchall():
        new = shifted_tags(t["artist"], t["title"], t["relpath"].rsplit("/", 1)[-1])
        if new != (t["artist"], t["title"]):
            conn.execute("UPDATE tracks SET artist=?, title=? WHERE id=?", (*new, t["id"]))
            conn.execute("UPDATE releases SET tag_artist=NULL WHERE id=? AND tag_artist=?", (t["release_id"], t["artist"]))
    # artistes lus dans les tags par une version antérieure : sans le symbole qui les encadre (« ✖ … ✖ »)
    for table, col in (("tracks", "artist"), ("releases", "tag_artist")):
        for (a,) in conn.execute(f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL").fetchall():
            if unwrap(a) != a:
                conn.execute(f"UPDATE {table} SET {col}=? WHERE {col}=?", (unwrap(a), a))
    # artiste et titre lus du nom par une version antérieure : relus, s'ils n'ont pas été corrigés depuis
    # ponytail: deux analyses par release à chaque passage (~1 s pour 45 000) ; à retirer quand les bases sont à jour
    for r in conn.execute("SELECT id, name, artist, title, year FROM releases").fetchall():
        old, new = parse_release_name(r["name"], legacy=True), parse_release_name(r["name"])
        if r["year"] is None and new["year"]:  # année lue depuis dans le nom (« … (1999) »)
            conn.execute("UPDATE releases SET year=? WHERE id=?", (new["year"], r["id"]))
        for col in ("artist", "title"):
            # à la casse près : « ultra dance 03 » est devenu « Ultra Dance 03 » en rejoignant les autres artistes
            if old[col] != new[col] and (r[col] or "").casefold() == (old[col] or "").casefold():
                conn.execute(f"UPDATE releases SET {col}=? WHERE id=?", (new[col], r["id"]))
    merge_track_artists(conn)
    genres.apply(conn)
    # « AOV_INT » rejoint AOV, une année ou « 320 » passe en P2P, comme à l'analyse du nom
    for (g,) in conn.execute("SELECT DISTINCT grp FROM releases WHERE grp IS NOT NULL").fetchall():
        new, year = group(g)
        if new != g:
            conn.execute("UPDATE releases SET grp=?, year=COALESCE(year, ?) WHERE grp=?", (new, year, g))
    merge_case(conn, "grp")
    merge_labels(conn)
    year_from_nfo(conn)
    artists.apply(conn)
    categorize(conn)


def merge_track_artists(conn) -> None:
    """Artistes des pistes qui ne diffèrent que par la casse (« AXWELL » / « Axwell ») : la graphie la plus fréquente
    pour tous. Sans effet au second passage ; une relecture des tags rend la graphie du fichier jusqu'au passage suivant."""
    seen = {}
    for a, n in conn.execute("SELECT artist, COUNT(*) FROM tracks WHERE artist IS NOT NULL GROUP BY artist"):
        seen.setdefault(a.casefold(), []).append((n, a))
    for names in seen.values():
        # une graphie mixte l'emporte sur le tout-majuscules ou le tout-minuscules, puis la plus fréquente ; sans
        # graphie mixte, le tout-minuscules prend des capitales (« soul vision » -> « Soul Vision »)
        best = max(names, key=lambda x: (not (x[1].isupper() or x[1].islower()), x[0], x[1]))[1]
        best = artists.capitalize(best)
        conn.executemany("UPDATE tracks SET artist=? WHERE artist=?", [(best, a) for _, a in names if a != best])


def merge_case(conn, col: str) -> None:
    """Réunit les groupes (ou les labels) qui ne diffèrent que par la casse (« dh » / « DH ») sous la graphie la
    plus répandue. `col` : grp ou label, jamais un texte du client."""
    # ponytail: lower() de SQLite, donc ASCII seulement ; suffisant pour des noms de groupes de la scène
    for (k,) in conn.execute(f"SELECT lower({col}) FROM releases WHERE {col} IS NOT NULL GROUP BY 1"
                             f" HAVING COUNT(DISTINCT {col})>1").fetchall():
        best = conn.execute(f"SELECT {col} FROM releases WHERE lower({col})=? GROUP BY {col} ORDER BY COUNT(*) DESC, {col}"
                            " LIMIT 1", (k,)).fetchone()[0]
        conn.execute(f"UPDATE releases SET {col}=? WHERE lower({col})=? AND {col}!=?", (best, k, best))


def log(conn, user: str, action: str, detail: str = "") -> None:
    """Inscrit une ligne au journal d'activité (sans valider la transaction : l'appelant le fait)."""
    import time
    conn.execute("INSERT INTO activity(at, user, action, detail) VALUES (?,?,?,?)", (time.time(), user, action, detail[:300]))
    # ponytail: on garde les 20 000 dernières lignes ; archiver ailleurs si un historique plus long est voulu
    conn.execute("DELETE FROM activity WHERE rowid <= (SELECT MAX(rowid) FROM activity) - 20000")


# Defected In The House et ses graphies (clés de label_key) : ITH, In The House, avec ou sans Defected, Ltd., Music Services
_ITH = re.compile(r"(?:defected)?(?:ith|inthehouse)(?:ltd|musicservices|defected(?:inthehouse)?)?|defected(?:ith|inthehouse)")


def merge_labels(conn) -> None:
    """Nettoie les labels (restes de mise en forme du NFO) et réunit ceux qui ne diffèrent que par la casse, les
    espaces, la ponctuation ou un « Records » final, sous la graphie la plus répandue. Sans effet au second passage."""
    rows = conn.execute("SELECT label, COUNT(*) FROM releases WHERE label IS NOT NULL AND label!='' GROUP BY label").fetchall()
    aliases = dict(conn.execute("SELECT key, target FROM label_aliases").fetchall())  # rattachements manuels

    def clean(label):
        c = nfo.clean_label(label)
        if c and _ITH.fullmatch(nfo.label_key(c)):
            return "Defected In The House"  # « ITH Ltd. », « In The House/Defected », « Defected/ITH »… : un seul label
        return aliases.get(nfo.label_key(c), c) if c else ""

    groups = {}  # clé -> {graphie nettoyée: nombre de releases}
    for label, n in rows:
        if c := clean(label):
            spellings = groups.setdefault(nfo.label_key(c), {})
            spellings[c] = spellings.get(c, 0) + n
    best = {k: min(s, key=lambda x: (-s[x], x)) for k, s in groups.items()}
    conn.executemany("UPDATE releases SET label=? WHERE label=?", [
        (new, label) for label, _ in rows if (new := best[nfo.label_key(c)] if (c := clean(label)) else "") != label])


_KIND_FOLDER = {"live": r"live|radio", "comp": r"compil", "single": r"single"}


# compilations rangées par année : « 1999 - Hed Kandi - Nu Cool Vol. 2 [2CD] ». Clé : le nom de la série réduit à ses
# lettres (casse, ponctuation et la faute « Minisrry » ignorées) ; valeur : (série, label), comme les autres releases
# de la série déjà dans la bibliothèque (artiste VA, label « Ministry of Sound » ou « Hed Kandi Records »).
DATED_SERIES = {"ministryofsound": ("Ministry of Sound", "Ministry of Sound"), "minisrryofsound": ("Ministry of Sound", "Ministry of Sound"),
                "hedkandi": ("Hed Kandi", "Hed Kandi Records")}
_DATED = re.compile(r"(\d{4})[ _]-[ _](.+?)[ _]-[ _](.+)$")


def dated_series(conn) -> None:
    """Range les compilations « année - série - titre » comme le reste de leur série : artiste VA, année du nom,
    label de la série, titre « série + titre » sans le suffixe « [2CD] ». L'artiste des tags est écarté.

    Leur nom affiché devient « série - titre » : « 2010 - Ministry of Sound - Clubbers Guide 2010 [3CD] » s'affiche
    « Ministry_of_Sound_-_Clubbers_Guide_2010 » (l'année et le nombre de disques restent dans les informations).
    Seul le nom en base change : le dossier sur le disque garde le sien (la release est retrouvée par son chemin).
    Le nom est relu sur le dossier, pour que celui donné par une version antérieure (« VA-…-2CD-1995 ») suive."""
    # ponytail: deux séries connues, en dur ; une table de séries si d'autres collections datées arrivent
    dated = "'[12][0-9][0-9][0-9][ _]-[ _]*'"
    for r in conn.execute(f"SELECT id, name, path FROM releases WHERE name GLOB {dated} OR path GLOB '*'||{dated}").fetchall():
        folder = r["path"].rsplit("/", 1)[-1]
        m = _DATED.match(folder) if re.match(r"[12]\d{3}[ _]-[ _]", folder) else _DATED.match(r["name"])
        if got := _dated(m):
            conn.execute("UPDATE releases SET name=?, artist='VA', tag_artist=NULL, title=?, year=?, label=? WHERE id=?", (*got, r["id"]))


def _dated(m) -> tuple | None:
    """(nom affiché, titre, année, label) d'une compilation datée d'une série connue (`m` : _DATED), sinon None."""
    known = m and DATED_SERIES.get(re.sub(r"[^a-z]", "", m[2].lower()))
    if not known:
        return None
    tail = re.search(r"\s*\[([^\]]*)\]?\s*$", m[3])  # « [2CD] », « [WEB] », ou un crochet jamais refermé
    rest = " ".join(re.sub(r"[-_]", " ", m[3][:tail.start()] if tail else m[3]).split())
    return f"{known[0]} - {rest}".replace(" ", "_"), f"{known[0]} {rest}", int(m[1]), known[1]


# épisode daté d'une émission : « 2002-06-09_-_Essential_Mix_-_Michel_de_Hey », « 2002-04-28__Essential_mix_-_Roger_sanchez »,
# « 2002-04-21_Essential_Mix » (sans artiste)
_EPISODE_NAME = re.compile(r"(\d{4})-(\d{2})-(\d{2})[ _]*(?:-[ _]*)?(.+?)(?:[ _]+-[ _]+(.+))?$")


def dated_episodes(conn) -> None:
    """Épisodes d'une émission connue rangés « date - émission - artiste » : nom affiché « Artiste-Émission-date »
    comme les autres (« Michel_de_Hey-Essential_Mix-2002-06-09 », sans artiste « Essential_Mix-2002-04-21 »),
    artiste et titre renseignés, année et date de diffusion tirées du nom. Un lieu après « @ » rejoint le titre
    (« Essential Mix @ Coachella Festival »). Le nom est relu sur le dossier ; le dossier sur le disque ne change pas."""
    for r in conn.execute("SELECT id, path, released_at FROM releases WHERE path GLOB '*[12][0-9][0-9][0-9]-[01][0-9]-[0-3][0-9]*'").fetchall():
        m = _EPISODE_NAME.fullmatch(r["path"].rsplit("/", 1)[-1])
        show = m and known_show(m[4])
        if not show:
            continue
        who, _, where = (m[5] or "").partition("@")
        who = " ".join(who.replace("_", " ").split())
        title = show + (" @ " + " ".join(where.replace("_", " ").split()) if where.strip(" _") else "")
        name = "-".join(filter(None, [who, title, f"{m[1]}-{m[2]}-{m[3]}"])).replace(" ", "_")
        try:
            aired = datetime.datetime(int(m[1]), int(m[2]), int(m[3]), 12, tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:  # 2002-13-45
            aired = None
        conn.execute("UPDATE releases SET name=?, artist=?, tag_artist=NULL, title=?, year=?,"
                     " released_at=CASE WHEN COALESCE(released_at, 0)=0 THEN ? ELSE released_at END WHERE id=?",
                     (name, who or None, title, int(m[1]), aired, r["id"]))


# dossiers supplémentaires (MUSIC_EXTRA « Nom=/chemin>albums ») rangés comme les albums ou comme les singles plutôt
# qu'en catégorie à part : nom du dossier racine -> « albums » | « singles ». Renseigné au démarrage (main).
# ponytail: réglage global du processus, comme la configuration qu'il reflète ; passer `settings` si cela gêne
EXTRA_KINDS: dict = {}


# Essential Mix : tous les formats de noms ramenés à « Artiste-Essential_Mix-date » (voir essential_mixes)
_EM = re.compile(r"(?:bbc\s+)?(?:radio\s*1'?s?\s+)?essential\s+mix(?:\s*#\s*\d+)?", re.I)
_EM_JUNK = re.compile(r"(?i)\b(?:qrip|bbc\s*radio\s*1|radio\s*1'?s?|mixesdb\.com)\b")
_EM_DATE = re.compile(r"(?<!\d)(?:((?:19|20)\d\d)[-_. ]{1,3}(\d\d)[-_. ]{1,3}(\d\d)|(\d\d)[-_. ](\d\d)[-_. ]((?:19|20)\d\d))(?!\d)")
_EM_WEEK = re.compile(r"(?<!\d)((?:19|20)\d\d)\s+week\s+(\d{1,2})\b", re.I)
_NOT_ARTIST = {"", "essential mix", "bbc radio 1", "radio 1", "various", "va", "various artists"}


_EM_SRC = {"SAT", "CABLE", "DAB", "DVBS", "DVBC", "DVBT", "DVB", "STREAM", "WEB", "FM", "LINE", "PROPER", "REPACK", "READ_NFO", "INT"}
_EM_LIVE = re.compile(r"(?i)\s+((?:live\s+(?:at|@|from|in)|@)\s+.+)$")


def _em_parse(text: str):
    """(date « AAAA-MM-JJ » ou « AAAA-S50 » ou None, [artiste, précisions…]) d'un nom d'Essential Mix, sans l'émission,
    la date ni les mentions inutiles (qrip, BBC Radio 1, tags et groupe d'un nom scene)."""
    t = text.replace("_", " ")
    date = None
    if m := _EM_DATE.search(t):
        if m[1]:
            y, mo, d = int(m[1]), int(m[2]), int(m[3])
        else:  # date scene « 10-09-1994 » : mois d'abord, sauf si le premier nombre dépasse 12
            a, b, y = int(m[4]), int(m[5]), int(m[6])
            mo, d = (b, a) if a > 12 else (a, b)
        if 1 <= mo <= 12 and 1 <= d <= 31:
            date = f"{y:04d}-{mo:02d}-{d:02d}"
    elif m := _EM_WEEK.search(t):
        date = f"{m[1]}-S{int(m[2]):02d}"
    # nom scene (« Artiste_-_Essential_Mix-SAT-10-09-1994-GROUPE ») : ce qui précède la source
    segs = text.split("-")
    cut = next((i for i, x in enumerate(segs) if i and x.strip("_ ").upper() in _EM_SRC), None)
    if cut is not None:  # segments séparés par des tirets : artiste, titre…
        t = " - ".join(segs[:cut]).replace("_", " ")
    if m and cut is None:
        t = t[:m.start()] + " " + t[m.end():]
    t = re.sub(r"(?i)\(([^()]*?)\b(?:bbc\s+)?(?:radio\s*1'?s?\s+)?essential\s+mix\b([^()]*)\)", lambda x: f"({(x[1] + x[2]).strip()})", t)
    t = re.sub(r"\(\s*\)", " ", t)
    t = _EM.sub(" - ", t, count=1)  # la première mention : « Celebrate 20 Years of Essential Mix » garde la sienne
    t = _EM_JUNK.sub(" ", t)
    t = re.sub(r"\bEM\b|\bREAD NFO\b", " ", t)
    parts = [" ".join(p.split()).strip(" -:#,") for p in re.split(r"\s+-\s*|\s*-\s+|\s+-$", t)]
    parts = [p for p in parts if p and not re.fullmatch(r"[\d\s#.]+", p)]
    if parts and (lm := _EM_LIVE.search(parts[0])):  # « John Digweed Live @ Heavens » : le lieu rejoint le titre
        parts = [parts[0][:lm.start()].strip(" ,"), lm[1], *parts[1:]]
    return date, parts


def em_name(folder: str, tag_artist: str | None, tag_title: str | None, filename: str | None):
    """(nom affiché, artiste, titre, date) d'un Essential Mix, d'après le nom de son dossier ou de son fichier et les
    tags de sa piste ; None sans date. Voir essential_mixes."""
    date, parts = _em_parse(folder)
    if not date:
        return None
    tag = (tag_artist or "").strip()
    # l'artiste des tags, s'il figure dans le nom ailleurs qu'en tête (« Master Series 05 - Dave Clarke »), passe devant
    if tag.lower() not in _NOT_ARTIST and len(parts) > 1 and any(p.lower() == tag.lower() for p in parts[1:]):
        parts = [next(p for p in parts if p.lower() == tag.lower()), *[p for p in parts if p.lower() != tag.lower()]]
    artist, extra = (parts[0], parts[1:]) if parts else ("", [])
    if re.match(r"(?i)(?:at|of|from|in|part)\b", artist):  # « Essential Mix at 25 », « Part 2 » : une précision
        artist, extra = "", parts
    if artist.lower() in _NOT_ARTIST or re.fullmatch(r"(?i)essential mix collection.*", artist):
        artist = ""
    if not artist:  # pas d'artiste dans le nom : les tags de la piste, sinon le nom de son fichier
        if tag.lower() not in _NOT_ARTIST:
            artist = tag
        elif (tag_title or "").strip() and not _EM.search(tag_title) and not _EM_DATE.search(tag_title):
            artist = tag_title.strip()  # « BBC Radio 1 | Alan Fitzpatrick »
        elif filename and (_EM.search(Path(filename).stem.replace("_", " ")) or _EM_DATE.search(filename)):
            _, fparts = _em_parse(Path(filename).stem)  # un nom de fichier qui décrit l'épisode, pas « 01-a.mp3 »
            artist = next((p for p in fparts if p.lower() not in _NOT_ARTIST and not re.match(r"(?i)part\b", p)), "")
    title = " ".join(extra) if extra and extra[0].lower().startswith("essential mix") else " ".join(["Essential Mix", *extra])
    return "-".join(filter(None, [artist, title, date])).replace(" ", "_"), artist or None, title, date


# discographie rangée par type : « Jean Michel Jarre/Albums/(1976) - Oxygene », « …/Concerts/(1994) - Hong Kong »
_DISCO_ITEM = re.compile(r"^\((\d{4})\)\s*-\s*(.+)$")
_DISCO_GROUPS = {"albums": "albums", "album": "albums", "compilations": "albums", "compilation": "albums", "soundtracks": "albums",
                 "soundtrack": "albums", "tributes": "albums", "tribute": "albums", "best of": "albums", "concerts": "live",
                 "live": "live", "lives": "live", "singles": "single", "singles maxis promos": "single", "maxis": "single",
                 "eps": "single", "ep": "single", "remixes": "single"}


def _disco(path: str) -> tuple | None:
    """(artiste, titre, année, type) d'une release d'une discographie rangée par type, sinon None."""
    parts = path.split("/")
    if len(parts) < 4 or not (m := _DISCO_ITEM.match(parts[-1])):
        return None
    group = _DISCO_GROUPS.get(" ".join(re.findall(r"[a-z]+", parts[-2].lower())))
    return (parts[-3], m[2].strip(), int(m[1]), group) if group else None


def discographies(conn) -> None:
    """Releases d'une discographie rangée par type nommées comme les autres : « (1976) - Oxygene » dans
    « Jean Michel Jarre/Albums » devient « Jean_Michel_Jarre-Oxygene-1976 », titre entier (« Oxygene 7-13 »). Le type
    du dossier fixe la catégorie (categorize). Seul le nom en base change, relu sur le dossier à chaque fois."""
    for r in conn.execute("SELECT id, path FROM releases WHERE path LIKE '%/%/%/(%'").fetchall():
        if got := _disco(r["path"]):
            artist, title, year, _ = got
            conn.execute("UPDATE releases SET name=?, artist=?, title=?, year=? WHERE id=?",
                         (f"{artist}-{title}-{year}".replace(" ", "_"), artist, title, year, r["id"]))


# sous-dossier d'une release qui n'a pas un nom de release : « SALSOUL_CD1 », « Uncovered_1 », « Mix_Cut »,
# « The House That Garage Built M.O.S [Disc 2] », « 25 Avant Nova - 1980 » (un CD par année)
_SCENE_END = re.compile(r"-(?:19|20)\d\d(?:-[^-]+)?$")
_DATED_DIR = re.compile(r"^[12]\d{3}[ _]-[ _]")
_MULTI_CD = re.compile(r"(?i)(?:^|[-_ (\[])\d+ ?x? ?CD(?:$|[-_ )\]])")
_DISC_NO = re.compile(r"(?i)(?<![a-z])(?:cd|disc|disk)[ _\-.]*(\d{1,2})(?!\d)|[ _](\d{1,2})$")
_WORDS = lambda s: set(re.findall(r"[a-z0-9]{2,}", s.lower()))  # sans les lettres seules (« M.O.S »)


_FLAT_DISC = re.compile(r"^([1-9])\d\d(?!\d)")


def flat_discs(names: list[str]) -> list[int] | None:
    """Disques d'une release multi-CD aux pistes toutes dans un même dossier, lus dans leur numéro (« 101-… », « 201-… ») ;
    None si un nom n'a pas ce numéro ou s'il n'y a qu'un disque (une piste « 112 » d'un seul CD reste au disque 1)."""
    m = [_FLAT_DISC.match(n.rpartition("/")[2]) for n in names]
    if not m or not all(m) or len({x[1] for x in m}) < 2:
        return None
    return [int(x[1]) for x in m]


def series_release(path: str) -> bool:
    """Release d'une série de compilations (« Compilations/-=DMC Commercial=-/DMC Commercial Collection 047 »), hors
    dossier de collection (« !Hed Kandi - Collection… ») : chacun de ses sous-dossiers qui a des pistes est un disque."""
    s = path.split("/")
    return len(s) == 3 and "compil" in s[0].lower() and bool(re.match(r"^-=.*=-$", s[1])) and not re.match(r"^[!-]", s[2])


def series_names(conn) -> None:
    """Release d'une série dont le dossier n'a pas un nom de release (« Dmc Commercial Collection 047 ») : nommée
    comme une release P2P de compilation, « VA-DMC_Commercial_Collection_047-1986-P2P » (année du dossier, sinon des
    tags), artiste VA. Seul le nom en base change, relu sur le dossier à chaque fois."""
    for r in conn.execute("SELECT id, path, year FROM releases WHERE path LIKE '%/-=%=-/%' AND path NOT LIKE '%/%/%/%'").fetchall():
        folder = r["path"].rsplit("/", 1)[-1]
        if not series_release(r["path"]) or "-" in folder:
            continue
        m = re.search(r"\s*[(\[]((?:19|20)\d\d)[)\]]$", folder)  # « DMC Commercial Collection 001 (2020) »
        title = folder[:m.start()] if m else folder
        # graphie de la série pour ses mots (« Dmc Commercial… » dans « -=DMC Commercial=- » : « DMC Commercial… »)
        spell = {w.lower(): w for w in re.findall(r"\w+", r["path"].split("/")[1])}
        title = re.sub(r"\w+", lambda w: spell.get(w[0].lower(), w[0]), title)
        year = int(m[1]) if m else r["year"]
        name = "-".join(str(x) for x in ("VA", title, year, "P2P") if x).replace(" ", "_")
        conn.execute("UPDATE releases SET name=?, artist='VA', tag_artist=NULL, title=?, year=?, grp='P2P' WHERE id=?",
                     (name, title, year, r["id"]))


def disc_children(conn) -> None:
    """Sous-dossiers d'une release (son dossier a un nom de release ou de compilation datée) dont le nom n'en est pas
    un : ils prennent le nom de la release parente, suivi de leur disque (« VA-The_Salsoul_Acapellas-2CD-2005_(CD1) »)
    et de ce que leur nom ajoute (« …_(CD1_-_Als_Mixe) », « …_(Mix_Cut) »). Sans numéro, des dossiers tous datés sont
    numérotés dans l'ordre de leurs années (« …-25CD-2010_(CD1_-_1956) »). Artiste, titre, année et groupe sont ceux
    de la release parente. Seul le nom en base change, relu sur le dossier à chaque fois."""
    groups = {}
    for r in conn.execute("SELECT id, path FROM releases WHERE path LIKE '%/%/%'"):
        *up, parent, child = r["path"].split("/")
        # parent sans nom de release (« Alcazar - Dancefloor Deluxe ») : seulement pour des disques (« Disc 1 », « -Black- »),
        # et pas pour un dossier de lettre, orné ou de type (« A », « L-Z », « -=Kontor=- », « Albums »)
        loose = up[1:] and len(parent) > 3 and not re.match(r"^-=|=-$", parent) and not _DISCO_GROUPS.get(parent.lower()) \
            and (_DISC_NO.search(child) or re.fullmatch(r"-[^-]+-", child)) and not _DISCO_ITEM.match(child) \
            and not re.search(r"(?<!\d)(?:19|20)\d\d(?!\d)|\d\d-\d\d", child)  # daté : une release à part (dossier de collection)
        if not _SCENE_END.search(child) and (_SCENE_END.search(parent) or _DATED_DIR.match(parent) or _MULTI_CD.search(parent) or loose):
            groups.setdefault("/".join([*up, parent]), []).append((r["id"], child))
    for ppath, kids in groups.items():
        base = ppath.rsplit("/", 1)[-1]
        p = conn.execute("SELECT name, artist, title, year, grp, label FROM releases WHERE path=?", (ppath,)).fetchone()
        series = _dated(_DATED.match(base)) if _DATED_DIR.match(base) else None  # dossier daté sans pistes à lui
        info = dict(p) if p else dict(zip(("name", "title", "year", "label"), series), artist="VA", grp=None) if series \
            else {**parse_release_name(base.replace(" ", "_")), "name": base, "label": None}
        pwords = _WORDS(info["name"] + " " + (info["title"] or ""))
        kids.sort(key=lambda k: k[1].lower())
        dated = len(kids) > 1 and all(re.search(r"\b(?:19|20)\d\d\b", c) and not _DISC_NO.search(c) for _, c in kids)
        for rank, (rid, child) in enumerate(kids, 1):
            m = _DISC_NO.search(child)
            n = int(m[1] or m[2]) if m else rank if dated else None
            rest = re.search(r"\b(?:19|20)\d\d\b", child)[0] if dated else (child[:m.start()] + " " + child[m.end():] if m else child)
            rest = " ".join(re.sub(r"[\[\]()_.]+", " ", rest).split()).strip(" -")
            if not dated:  # début qui répète la release (« Gatecrasher Forever - The Folio ») : retiré
                while (w := re.match(r"([A-Za-z0-9']+)[\s,-]*", rest)) and (len(w[1]) < 2 or w[1].lower().lstrip("0") in {x.lstrip("0") for x in pwords}) and w.end() < len(rest):
                    rest = rest[w.end():]
            if rest and not dated and len(_WORDS(rest) - pwords) <= len(_WORDS(rest)) // 3:
                rest = ""  # le nom répète la release (« Ministry of Sound - Chillout Sessions X - CD1 ») : rien à ajouter
            part = " - ".join(x for x in (f"CD{n}" if n else "", rest) if x)
            if not part:
                continue
            conn.execute("UPDATE releases SET name=?, artist=?, tag_artist=NULL, title=?, year=COALESCE(?, year), grp=?, label=COALESCE(label, ?) WHERE id=?",
                         (f"{info['name']} ({part})".replace(" ", "_"), info["artist"], f"{info['title'] or base} ({part})",
                          info["year"], info["grp"], info["label"], rid))


def essential_mixes(conn) -> None:
    """Essential Mix (BBC Radio 1) : nom affiché « Artiste-Essential_Mix-date » quel que soit le format du dossier
    (« 2016-03-19_-_Riva_Starr_&_Axwell_-_Essential_Mix », « Essential Mix_2012_01_07_qrip », « 2015 12 05 Essential Mix
    #1141 - Matthias Tanzmann », « Carl_Cox_-_Essential_Mix-SAT-10-09-1994-TALiON »…). L'artiste vient du nom, sinon
    des tags de la première piste, sinon du nom de son fichier ; une précision (« Live at Drumsheds », « Master
    Series 05 », « Part 1 ») rejoint le titre. Artiste, titre, année et date de diffusion sont renseignés. Le nom est
    relu sur le dossier à chaque fois ; le dossier sur le disque ne change pas. Un dossier « Collection » qui réunit
    plusieurs mixes garde son nom : ses fichiers sont des sets à part (pages de Live & Radio)."""
    rows = conn.execute(
        "SELECT r.id, r.path, r.grp, t.artist, t.title, t.relpath FROM releases r LEFT JOIN tracks t ON t.id="
        "(SELECT id FROM tracks WHERE release_id=r.id ORDER BY disc, relpath LIMIT 1)"
        " WHERE lower(replace(r.path, '_', ' ')) LIKE '%essential mix%'").fetchall()
    for r in rows:
        folder = r["path"].rsplit("/", 1)[-1]
        if re.search(r"(?i)\.(?:mp3|flac|m4a|wav|ogg|opus|wma|mp4|aiff?|ape|wv)$", folder):
            folder = folder.rsplit(".", 1)[0]  # set d'un dossier « Collection » : une release d'un seul fichier
        elif re.search(r"(?i)collection", folder):
            continue
        got = em_name(folder, r["artist"], r["title"], r["relpath"])
        if not got:
            continue
        name, artist, title, date = got
        # groupe d'un nom de scène (« …-SAT-10-09-1994-TALiON ») ; sinon P2P (« 2008-07-19 - Essential Mix - deadmau5 »)
        grp = r["grp"] if r["grp"] and re.search(r"-(?:19|20)\d\d-[^-]+$", folder) else "P2P"
        name += "-" + grp
        year = int(date[:4])
        aired = None
        if len(date) == 10:
            try:
                aired = datetime.datetime(year, int(date[5:7]), int(date[8:10]), 12, tzinfo=datetime.timezone.utc).timestamp()
            except ValueError:
                pass
        conn.execute("UPDATE releases SET name=?, artist=?, tag_artist=NULL, title=?, year=?, grp=?,"
                     " released_at=CASE WHEN COALESCE(released_at, 0)=0 THEN ? ELSE released_at END WHERE id=?",
                     (name, artist, title, year, grp, aired, r["id"]))


def numbered_sets(conn) -> None:
    """Set d'un dossier aux sets en vrac nommé d'après son fichier, numéro de piste compris
    (« 01.Michael_Burian_-_Sensation_White_Prague_31-05-2008 », « 01-dave_clarke_-_live_at_inox… ») : nom et artiste
    sans ce numéro. Le fichier sur le disque ne change pas."""
    for r in conn.execute("SELECT id, path, name, artist FROM releases WHERE name GLOB '[0-9]*'").fetchall():
        m = re.match(r"\d{1,3}[._-]+(?=[^\W\d])", r["name"])
        if not m or not re.search(r"(?i)\.(?:mp3|flac|m4a|wav|ogg|opus|wma|mp4|aiff?|ape|wv)$", r["path"]):
            continue
        name = r["name"][m.end():]
        artist = parse_release_name(name)["artist"]
        conn.execute("UPDATE releases SET name=?, artist=? WHERE id=?",
                     (name, artists.capitalize(artist) if artist else r["artist"], r["id"]))


def artist_genres(conn) -> None:
    """Release sans genre (tags vides, souvent un set) : le genre le plus fréquent de son artiste dans la bibliothèque
    (Axwell -> Progressive House). Recalculé à chaque passage ; un genre lu dans les tags ou corrigé à la main l'emporte."""
    best = {}
    for a, g, _ in conn.execute("SELECT COALESCE(tag_artist, artist) AS a, genre, COUNT(*) FROM releases"
                                " WHERE NULLIF(genre, '') IS NOT NULL AND COALESCE(tag_artist, artist) IS NOT NULL"
                                " GROUP BY 1, 2 ORDER BY 3 DESC, 2"):
        best.setdefault(a.casefold(), g)
    for k in ("va", "various", "various artists"):
        best.pop(k, None)
    conn.executemany("UPDATE releases SET genre=? WHERE id=?", [
        (best[a.casefold()], i) for i, a in conn.execute(
            "SELECT id, COALESCE(tag_artist, artist) FROM releases WHERE NULLIF(genre, '') IS NULL AND COALESCE(tag_artist, artist) IS NOT NULL")
        if a.casefold() in best])


_YEAR_IN = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")


def p2p_names(conn) -> None:
    """Release sans groupe ou sans année dans son nom : nommée comme une release P2P, « Artiste-Titre-année-P2P »
    (« Air_-_Moon_Safari » -> « Air-Moon_Safari-1998-P2P », « VA-Kontor_…-2CD-1998 » -> « …-2CD-1998-P2P »). L'année
    est celle de la release (tags, NFO) ; un nom en « -P2P » sans année la reçoit dès qu'elle est connue. Pas pour un
    disque nommé d'après sa release (« …_(CD2) »)."""
    out = []
    for r in conn.execute("SELECT id, path, name, year FROM releases WHERE grp='P2P'").fetchall():
        name, year = r["name"], r["year"]
        parent = r["path"].rsplit("/", 2)[-2].replace(" ", "_") if r["path"].count("/") > 1 else ""
        if parent and name.startswith(parent + "_("):
            continue  # disque nommé d'après sa release (« VA-The_Salsoul_Acapellas-2CD-2005_(CD2) », « …_(Mix_Cut) »)
        # refait à chaque passage depuis le nom sans « -P2P » : l'année s'ajoute dès qu'elle est connue
        n = (name[:-4] if name.endswith("-P2P") else name).replace(" ", "_")
        if "-P2P" in n or parse_release_name(n)["grp"] not in (None, "P2P"):
            continue  # groupe dans le nom (« …-2006-TGX », « …-sat-05-16-2009-talion ») : le nom reste tel quel
        head, sep, rest = n.partition("_-_")
        if sep and head and rest and "-" not in head:  # « Air_-_Moon_Safari » -> « Air-Moon_Safari », même suivi
            n = f"{head}-{rest}"  # d'une date « (11-05-2013) » ; « VA-…_-_… » a déjà son séparateur
        new = "-".join(x for x in (n, None if _YEAR_IN.search(n) else year and str(year), "P2P") if x)
        if new != name:
            out.append((new, r["id"]))
    conn.executemany("UPDATE releases SET name=? WHERE id=?", out)


_VA = re.compile(r"(?:VA|Various(?:_Artists)?)_?-_?", re.I)


def va_names(conn) -> None:
    """Compilation : son nom commence toujours par « VA- » (« VA_-_Best_Of_… », « Various_Artists-… », « Va-… »)."""
    conn.executemany("UPDATE releases SET name=? WHERE id=?", [
        (new, i) for i, n in conn.execute("SELECT id, name FROM releases WHERE name LIKE 'V%'")
        if (m := _VA.match(n)) and (new := "VA-" + n[m.end():]) != n])


def spellings(conn) -> None:
    """Artistes écrits par les renommages ci-dessus (Essential Mix, épisodes, disques), après le regroupement : ils
    prennent la graphie la plus répandue de leur artiste (« deadmau5 », « Armin van Buuren » -> « Deadmau5 », « Armin
    Van Buuren »), comme artists.apply le ferait, sans relire toute la bibliothèque."""
    keep = frozenset(artists.norm(n) for (n,) in conn.execute("SELECT name FROM artist_separate"))
    best, rows = {}, conn.execute("SELECT COALESCE(tag_artist, artist) AS a, COUNT(*) FROM releases"
                                  " WHERE COALESCE(tag_artist, artist) IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1").fetchall()
    for a, _ in rows:
        if artists.norm(a) not in keep:
            best.setdefault(artists.fold(a), a)
    conn.executemany("UPDATE releases SET artist=? WHERE tag_artist IS NULL AND artist=?",
                     [(b, a) for a, _ in rows if artists.norm(a) not in keep and (b := best[artists.fold(a)]) != a])


def categorize(conn) -> None:
    """Catégorie de chaque release : celle que les tags de son nom indiquent, sinon son dossier racine.

    Dans le dossier des singles, une release sans tag de single et d'au moins dix pistes est rangée dans « Albums »,
    seule catégorie sans dossier à elle ; un live sans tag de diffusion (festival cité, « Live at… ») dans Live & Radio.

    Une catégorie est toujours un dossier racine existant : « live » désigne celui dont le nom contient « live » ou
    « radio », etc. Sans dossier correspondant, la release garde le sien."""
    dated_series(conn)
    dated_episodes(conn)
    discographies(conn)
    numbered_sets(conn)
    disc_children(conn)
    series_names(conn)
    essential_mixes(conn)
    spellings(conn)
    rows = conn.execute("SELECT id, name, path, category, track_count FROM releases").fetchall()
    tops = sorted({r["path"].split("/", 1)[0] for r in rows})
    target = {k: next((t for t in tops if re.search(p, t, re.I)), None) for k, p in _KIND_FOLDER.items()}
    # ponytail: toutes les releases sont réanalysées à chaque démarrage et à chaque scan (moins d'une seconde pour
    # 50 000) ; ne traiter que les nouvelles si cela devient sensible
    # dossiers rangés comme les singles : le leur, et les dossiers supplémentaires qui le rejoignent
    singles = {target["single"]} | {n for n, k in EXTRA_KINDS.items() if k == "singles"}
    singles.discard(None)
    titles = {}  # pistes des candidats albums : dix versions d'un même morceau restent un single
    for top in singles:
        for rid, title in conn.execute(
                "SELECT t.release_id, COALESCE(t.title, t.relpath) FROM tracks t JOIN releases r ON r.id=t.release_id"
                " WHERE r.track_count>=10 AND r.path LIKE ? ESCAPE '!'", (re.sub(r"([!%_])", r"!\1", top) + "/%",)):
            titles.setdefault(rid, []).append(title)

    def category(r):
        top, k = r["path"].split("/", 1)[0], kind(r["name"])
        if disco := _disco(r["path"]):  # discographie rangée par type : le dossier décide
            return "Albums" if disco[3] == "albums" else target.get(disco[3]) or top
        extra = EXTRA_KINDS.get(top)
        # dans le dossier des singles, un live sans tag de diffusion (« Live at Tomorrowland », un festival cité)
        if k is None and (top in singles or extra) and looks_live(r["name"]):
            k = "live"
        if k is None and extra == "albums":
            return "Albums"
        if k is None and top in singles and album_like(r["name"], r["track_count"]) \
                and not one_song(titles.get(r["id"], [])):
            return "Albums"
        if k is None and extra == "singles":
            k = "single"
        # single ou album rangé dans le dossier des lives sans rien d'un live (« Toni_Braxton-Make_My_Heart_(Part_1)_
        # (MuthaFunkaz_Remixes)-(CODE47)-WEB-2010-HFT ») : une référence de catalogue, des remixes, le tag SINGLE ou des CD
        if k is None and top == target["live"] and not looks_live(r["name"]) and not radio(r["name"]) \
                and re.search(r"-\([A-Z0-9][^)]*\d[^)]*\)-|remix|(?:^|-)SINGLE-|\d+ ?x? ?CD\b", r["name"], re.I):
            if album_like(r["name"], r["track_count"]):
                return "Albums"
            k = "single"
        # release d'un artiste glissée dans le dossier d'une compilation VA (« Axer-123__321-Promo_Vinyl-2006-TGX » dans
        # « VA-Sunshine_Live_House_Edition_Vol._1-3CD-2006-JiM ») : rangée comme dans le dossier des singles
        if k is None and top == target["comp"] and re.match(r"(VA|Various)\b", r["path"].rsplit("/", 2)[-2], re.I) \
                and (parse_release_name(r["name"])["artist"] or "").lower() not in ("", "va", "various", "various artists"):
            if album_like(r["name"], r["track_count"]):
                return "Albums"
            k = "single"
        return target.get(k) or top

    conn.executemany("UPDATE releases SET category=? WHERE id=?",
                     [(want, r["id"]) for r in rows if (want := category(r)) != r["category"]])
    conn.execute("UPDATE releases SET grp='P2P' WHERE COALESCE(grp, '')=''")  # sans groupe dans son nom : P2P
    artist_genres(conn)
    p2p_names(conn)
    va_names(conn)
    apply_overrides(conn)


# valeurs d'un tag « artiste » qui ne nomment personne : laissées par un encodeur ou un tagueur
JUNK_ARTISTS = ("[notag]", "notag", "no tag", "artist", "no artist", "unknown", "unknown artist", "untitled", "inconnu",
                "artiste inconnu")


def apply_overrides(conn) -> None:
    """Corrections manuelles : elles l'emportent sur l'artiste, la catégorie, le genre et l'année calculés.

    Appelée en fin de categorize(), donc après chaque regroupement d'artistes et chaque lecture de tags."""
    # un artiste de tag vide de sens (« [Notag] ») est écarté : l'artiste lu dans le nom de la release le remplace
    conn.execute(f"UPDATE releases SET tag_artist=NULL WHERE lower(tag_artist) IN ({','.join('?' * len(JUNK_ARTISTS))})", JUNK_ARTISTS)
    conn.execute(
        "UPDATE releases SET tag_artist=COALESCE((SELECT artist FROM overrides WHERE path=releases.path), tag_artist),"
        " category=COALESCE((SELECT category FROM overrides WHERE path=releases.path), category),"
        " genre=COALESCE((SELECT genre FROM overrides WHERE path=releases.path), genre),"
        " year=COALESCE((SELECT year FROM overrides WHERE path=releases.path), year),"
        " hidden=COALESCE((SELECT hidden FROM overrides WHERE path=releases.path), 0)"
        " WHERE path IN (SELECT path FROM overrides)")
    conn.execute("UPDATE releases SET hidden=0 WHERE hidden=1 AND path NOT IN (SELECT path FROM overrides WHERE hidden=1)")


def year_from_nfo(conn) -> None:
    """Sans année dans le nom, celle de la date du NFO."""
    conn.execute("UPDATE releases SET year=CAST(strftime('%Y', released_at, 'unixepoch') AS INTEGER)"
                 " WHERE year IS NULL AND released_at>0")


def connect(data_dir: Path) -> sqlite3.Connection:
    # une connexion par requête, utilisée séquentiellement mais depuis plusieurs threads du pool FastAPI
    # IMMEDIATE : une transaction prend le verrou d'écriture dès son début (en attendant son tour). En DEFERRED, une
    # lecture faite dans une transaction déjà ouverte, puis une écriture d'une autre connexion (position du lecteur),
    # faisait échouer l'écriture suivante sans attendre : « database is locked » pendant la lecture des tags
    conn = sqlite3.connect(data_dir / "mp3scene.db", check_same_thread=False, isolation_level="IMMEDIATE")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.create_function("remixed", 2, artists.remixed, deterministic=True)  # ligne « Remixes » de la page d'un artiste
    conn.create_function("group_key", 1, artists.group_key, deterministic=True)  # pistes d'un titre, groupées par artiste  # ligne « Remixes » de la page d'un artiste
    conn.create_function("capitals", 1, capitals, deterministic=True)  # titres affichés
    conn.create_function("collab", 2, artists.collab, deterministic=True)  # filtre « Avec » de la page d'un artiste
    return conn
