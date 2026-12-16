def test_schema_and_fts(conn):
    conn.execute("INSERT INTO releases(path,name,parent,category,mtime,added_at,size,track_count,has_nfo)"
                 " VALUES('S/A/A-Trak--Ibanez-(SP983)-WEB-2015-WUS','A-Trak--Ibanez-(SP983)-WEB-2015-WUS','S/A','S',1,1,1,1,0)")
    hit = conn.execute("SELECT rowid FROM releases_fts WHERE releases_fts MATCH 'ibanez'").fetchall()
    assert len(hit) == 1
    conn.execute("DELETE FROM releases")
    assert conn.execute("SELECT count(*) FROM releases_fts WHERE releases_fts MATCH 'ibanez'").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM scan_state WHERE id=1").fetchone()[0] == "idle"


def test_connect_is_idempotent(settings):
    from app import db
    db.init(settings.data_dir); db.init(settings.data_dir)


def test_init_creates_data_dir(tmp_path):
    from app import db
    db.init(tmp_path / "neuf" / "data")
    assert (tmp_path / "neuf" / "data" / "mp3scene.db").is_file()


def test_fts_follows_rename(conn):
    conn.execute("INSERT INTO releases(path,name,parent,category,mtime,added_at,size,track_count,has_nfo)"
                 " VALUES('S/A/Old','Ancien-Nom','S/A','S',1,1,1,1,0)")
    conn.execute("UPDATE releases SET name='Nouveau-Titre'")
    match = "SELECT count(*) FROM releases_fts WHERE releases_fts MATCH ?"
    assert conn.execute(match, ("ancien",)).fetchone()[0] == 0
    assert conn.execute(match, ("nouveau",)).fetchone()[0] == 1


def test_config_requires_secret_key(monkeypatch):
    import pytest
    from app import config
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError):
        config.load()


def test_schema_version_stamped_and_checked(settings):
    import pytest
    from app import db
    db.init(settings.data_dir)
    c = db.connect(settings.data_dir)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 1
    c.execute("INSERT INTO users(username, password_hash, role) VALUES ('u','x','user')"); c.commit()
    c.execute("PRAGMA user_version = 0"); c.commit()            # base existante non marquée : traitée comme v1
    db.init(settings.data_dir)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 1
    assert c.execute("SELECT count(*) FROM users").fetchone()[0] == 1
    c.execute("PRAGMA user_version = 2"); c.commit()            # base d'une version plus récente de l'appli
    with pytest.raises(RuntimeError, match="version"):
        db.init(settings.data_dir)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 2
    c.close()


def test_config_rejects_short_secret_key(monkeypatch):
    import pytest
    from app import config
    monkeypatch.setenv("SECRET_KEY", "k" * 31)
    with pytest.raises(RuntimeError) as e:
        config.load()
    assert "SECRET_KEY" in str(e.value) and "32" in str(e.value) and "k" * 31 not in str(e.value)
    monkeypatch.setenv("SECRET_KEY", "k" * 32)
    assert config.load().secret_key == "k" * 32


def test_old_plays_get_an_estimated_listening_time(conn, settings):
    from app import db
    conn.executescript("""
        INSERT INTO users(id, username, password_hash, role) VALUES (1, 'a', 'x', 'user'), (2, 'b', 'x', 'user');
        INSERT INTO releases(id, path, name, parent, category, mtime, added_at, size, track_count, has_nfo) VALUES (1, 'A', 'A', '', 'Albums', 0, 0, 0, 1, 0);
        INSERT INTO tracks(id, release_id, relpath, size, duration) VALUES (1, 1, 'a.mp3', 1, 300);
        DROP VIEW all_plays;
        ALTER TABLE plays DROP COLUMN listened;
        INSERT INTO plays(user_id, track_id, played_at) VALUES (1, 1, 1000), (2, 1, 1001), (1, 1, 1002), (1, 1, 5000);
    """)
    db.init(settings.data_dir)
    # passée au bout de 2 s ; seule écoute de l'autre compte ; la suivante bien plus tard ; la dernière
    assert [r[0] for r in conn.execute("SELECT listened FROM plays ORDER BY played_at")] == [2, 300, 300, 300]
    conn.execute("UPDATE plays SET listened=7")
    conn.commit()
    db.init(settings.data_dir)  # une seule fois
    assert conn.execute("SELECT SUM(listened) FROM plays").fetchone()[0] == 28


def test_track_number_in_the_artist_tag_is_fixed_from_the_file_name():
    from app.naming import shifted_tags as fix
    assert fix("02", "[Simone]", "02 - [Simone] - My Family Depends on Me (Graeme Park).mp3") == ("Simone", "My Family Depends on Me (Graeme Park)")
    assert fix("01", "[Va]", "01 - [Va] - House 91 (Paul Dakeyne).mp3") == (None, "House 91 (Paul Dakeyne)")
    assert fix("07", "The Chimes", "02-The Chimes - I Still Haven't Found.mp3") == ("The Chimes", "I Still Haven't Found")
    assert fix("08", "Heavy House Mix", "08 - Heavy House Mix.mp3") == (None, "Heavy House Mix")
    for same in (("42", "Fix You", "03-42-fix_you.mp3"), ("69", "Funk You", "01-69_-_funk_you.mp3"), ("42", "42", "42-42-42.mp3"),
                 ("Simone", "X", "02 - Simone - X.mp3"), (None, "X", "02 - Simone - X.mp3")):
        assert fix(*same) == same[:2]
    assert fix("113", "Desert", "113    [Desert].mp3") == ("113", "Desert")


def test_titles_get_a_capital_on_each_word():
    from app.naming import capitals
    assert capitals("(it happens) sometimes (offaiah club mix)") == "(It Happens) Sometimes (Offaiah Club Mix)"
    assert capitals("don't stop, 2nd mix [OFFAIAH x-tended]") == "Don't Stop, 2nd Mix [OFFAIAH X-tended]"
    assert capitals("été à ßa") == "Été À ßa" and capitals(None) is None and capitals("") == ""
