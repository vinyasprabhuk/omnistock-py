"""Admin > Database Backup: a consistent downloadable copy of the database."""
from __future__ import annotations

import os
import sqlite3

from app.services.backup import BackupError, make_snapshot
from tests.conftest import csrf_token, login, make_user


def _admin(full_app, conn):
    client = full_app.test_client()
    _, username, password = make_user(conn, "ADMIN", None)
    login(client, username, password)
    return client


class TestSnapshot:
    def test_copy_has_the_same_rows(self, tmp_path):
        src = tmp_path / "src.db"
        c = sqlite3.connect(src)
        c.execute("CREATE TABLE T (id INTEGER PRIMARY KEY, name TEXT)")
        c.executemany("INSERT INTO T (name) VALUES (?)", [("a",), ("b",)])
        c.commit(); c.close()
        snap = make_snapshot(str(src))
        try:
            rows = sqlite3.connect(snap).execute("SELECT name FROM T ORDER BY id").fetchall()
            assert rows == [("a",), ("b",)]
        finally:
            os.remove(snap)

    def test_missing_file_is_reported(self, tmp_path):
        try:
            make_snapshot(str(tmp_path / "nope.db"))
            assert False, "expected BackupError"
        except BackupError as e:
            assert "not found" in str(e)

    def test_damaged_file_is_not_offered(self, tmp_path):
        bad = tmp_path / "bad.db"
        bad.write_bytes(b"this is not a database" * 100)
        try:
            make_snapshot(str(bad))
            assert False, "expected BackupError"
        except BackupError:
            pass
        assert not [f for f in os.listdir(tmp_path) if f.startswith("backup-")]


class TestBackupPage:
    def test_admin_sees_the_page_and_the_hub_link(self, full_app, full_db_conn):
        client = _admin(full_app, full_db_conn)
        assert "Download database backup" in client.get("/admin/backup").get_data(as_text=True)
        assert "Database Backup" in client.get("/admin").get_data(as_text=True)

    def test_download_is_a_real_sqlite_file_with_data(self, full_app, full_db_conn, tmp_path):
        client = _admin(full_app, full_db_conn)
        resp = client.post("/admin/backup/database", data={"_csrf_token": csrf_token(client)})
        assert resp.status_code == 200
        assert "attachment" in resp.headers["Content-Disposition"] and ".db" in resp.headers["Content-Disposition"]
        body = resp.get_data()
        assert body[:15] == b"SQLite format 3"
        path = tmp_path / "got.db"
        path.write_bytes(body)
        users = sqlite3.connect(path).execute("SELECT COUNT(*) FROM User").fetchone()[0]
        assert users >= 1

    def test_non_admin_cannot_download(self, full_app, full_db_conn, branch_id):
        client = full_app.test_client()
        _, username, password = make_user(full_db_conn, "MANAGER", branch_id)
        login(client, username, password)
        resp = client.post("/admin/backup/database", data={"_csrf_token": csrf_token(client)})
        assert resp.status_code in (302, 403)
        assert resp.headers.get("Content-Disposition") is None
