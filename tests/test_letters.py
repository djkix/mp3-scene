import sqlite3

from app import db, letters

NAMES = ["Susanne_Sundfør-Ten_Love_Songs-2015", "Susanne_Sundfor-Ten_Love_Songs-2015", "Roeyksopp_Feat._Susanne_Sundfoer-Running-2012",
         "Blur-Parklife-1994", "Eiffel_65-Blue-1999", "Straße-Nacht-2001"]


def test_special_letters_find_each_other_in_release_names(conn, settings):
    for i, n in enumerate(NAMES, 1):
        conn.execute("INSERT INTO releases(id,path,name,parent,category,mtime,added_at,size,track_count,has_nfo) VALUES (?,?,?,'','S',1,1,1,1,0)", (i, n, n))
    from app.routes_library import _fts_query
    found = lambda q: {r[0] for r in conn.execute("SELECT rowid FROM releases_fts WHERE releases_fts MATCH ?", (_fts_query(q),))}
    for q in ("Susanne_Sundfør", "susanne sundfor", "Susanne SUNDFØR", "Susanne Sundfo\u0308r"):
        assert found(q) == {1, 2, 3}, q
    assert found("sundfoer") >= {1, 3} and found("Röyksopp") == found("royksopp") == found("roeyksopp") == {3}
    assert found("blue") == {5} and found("strasse") == found("straße") == {6}
    conn.execute("UPDATE releases SET name='Autre' WHERE id=1")  # l'ancien nom quitte bien l'index
    conn.execute("DELETE FROM releases WHERE id=3")
    assert found("sundfør") == {2}
    conn.execute("ALTER TABLE scan_state DROP COLUMN search_letters")  # base d'avant : index refait au démarrage
    conn.execute("INSERT INTO releases_fts(releases_fts) VALUES ('delete-all')")
    conn.commit()
    db.init(settings.data_dir)
    assert found("sundfør") == {2} and found("blue") == {5}


def test_globs_match_every_spelling():
    c = sqlite3.connect(":memory:")
    hit = lambda q, s: any(c.execute("SELECT ? GLOB ?", (s, g)).fetchone()[0] for g in letters.globs(q))
    for q in ("Sundfør", "sundfor"):
        assert hit(q, "Susanne Sundfør") and hit(q, "SUNDFOR") and hit(q, "Sundför")
    assert hit("sundfør", "Sundfoer") and hit("sundfoer", "Sundfør") and hit("тест", "ТЕСТ")
    assert hit("blue", "Blue") and not hit("blue", "Blur") and not hit("sundfor", "Sundfar")
