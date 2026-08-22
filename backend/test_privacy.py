import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server


class DrinkPrivacyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary_directory = tempfile.TemporaryDirectory()
        root = Path(cls.temporary_directory.name)
        server.DATABASE_PATH = root / "test.sqlite3"
        server.BACKUP_DIR = root / "backups"
        server.init_db()
        cls._seed_database()

        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.SipsterHandler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=2)
        cls.temporary_directory.cleanup()

    @classmethod
    def _seed_database(cls):
        users = [
            ("usr_viewer", "viewer", "Viewer"),
            ("usr_friend", "friend", "Accepted Friend"),
            ("usr_pending", "pending", "Pending User"),
        ]
        checkins = [
            ("chk_own_private", "usr_viewer", 5, "owner secret", "PRIVATE", "2026-01-04 00:00:00"),
            ("chk_friend_visible", "usr_friend", 4, "friends note", "FRIENDS", "2026-01-03 00:00:00"),
            ("chk_friend_private", "usr_friend", 1, "friend secret", "PRIVATE", "2026-01-02 00:00:00"),
            ("chk_pending_friends", "usr_pending", 2, "not accepted", "FRIENDS", "2026-01-01 00:00:00"),
        ]
        with sqlite3.connect(server.DATABASE_PATH) as conn:
            conn.executemany(
                """INSERT INTO users(id,username,email,password_hash,display_name,email_verified_at)
                   VALUES(?,?,?,'unused',?,CURRENT_TIMESTAMP)""",
                [(user_id, username, f"{username}@example.test", name) for user_id, username, name in users],
            )
            conn.execute(
                """INSERT INTO friendships(id,requester_id,addressee_id,status)
                   VALUES('fr_accepted','usr_viewer','usr_friend','ACCEPTED')"""
            )
            conn.execute(
                """INSERT INTO friendships(id,requester_id,addressee_id,status)
                   VALUES('fr_pending','usr_viewer','usr_pending','PENDING')"""
            )
            conn.execute(
                """INSERT INTO drinks(id,name,category,avg_rating,ratings_count)
                   VALUES('drink_test','Privacy Porter','BEER',3,4)"""
            )
            conn.executemany(
                """INSERT INTO check_ins
                   (id,user_id,drink_id,rating,note,status,visibility,created_at)
                   VALUES(?,?,'drink_test',?,?,'RATED',?,?)""",
                checkins,
            )
            for user_id, token in (("usr_viewer", "viewer-token"), ("usr_friend", "friend-token")):
                conn.execute(
                    """INSERT INTO sessions(id,user_id,token_hash,expires_at)
                       VALUES(?,?,?,'2099-01-01T00:00:00+00:00')""",
                    (f"session_{user_id}", user_id, hashlib.sha256(token.encode()).hexdigest()),
                )

    def get(self, path, token="viewer-token"):
        request = Request(
            f"{self.base_url}{path}",
            headers={"Cookie": f"{server.SESSION_COOKIE_NAME}={token}"},
        )
        try:
            with urlopen(request) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.load(error)

    def test_search_aggregates_only_visible_ratings_from_accepted_friends(self):
        status, drinks = self.get("/drinks/search?q=Privacy")

        self.assertEqual(status, 200)
        self.assertEqual(drinks[0]["friendsAvgRating"], 4)
        self.assertEqual(
            drinks[0]["friendsWhoRated"],
            [{"displayName": "Accepted Friend", "rating": 4.0}],
        )

    def test_drink_detail_hides_private_and_non_friend_activity(self):
        status, drink = self.get("/drinks/drink_test")

        self.assertEqual(status, 200)
        self.assertEqual(
            {entry["note"] for entry in drink["friendsWhoRated"]},
            {"owner secret", "friends note"},
        )
        self.assertNotIn("friend secret", json.dumps(drink))
        self.assertNotIn("2026-01-02 00:00:00", json.dumps(drink))
        self.assertNotIn("not accepted", json.dumps(drink))

    def test_owner_can_access_own_private_checkin_but_friend_cannot(self):
        owner_status, owner_checkin = self.get("/checkins/chk_own_private")
        friend_status, _ = self.get("/checkins/chk_own_private", "friend-token")

        self.assertEqual(owner_status, 200)
        self.assertEqual(owner_checkin["note"], "owner secret")
        self.assertEqual(owner_checkin["visibility"], "PRIVATE")
        self.assertEqual(friend_status, 404)


if __name__ == "__main__":
    unittest.main()
