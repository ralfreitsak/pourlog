"""Sipster API rewritten from Express/PostgreSQL in dependency-free Python.

Run with: python server.py
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


load_dotenv(ROOT / ".env")
DATABASE_PATH = Path(os.environ.get("DATABASE_PATH", str(ROOT / "pourlog.db")))
if not DATABASE_PATH.is_absolute():
    DATABASE_PATH = ROOT / DATABASE_PATH
JWT_SECRET = os.environ.get("JWT_SECRET", "development-secret-change-me")
PORT = int(os.environ.get("PORT", "4000"))
VAPID_KEY_PATH = Path(
    os.environ.get("VAPID_PRIVATE_KEY_PATH", str(DATABASE_PATH.parent / "vapid_private.pem"))
)
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "mailto:admin@pourlog.app")
APP_URL = os.environ.get("APP_URL", "http://localhost:3000").rstrip("/")
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "")
EMAIL_FROM = os.environ.get("EMAIL_FROM", "Sipster <onboarding@resend.dev>")
SESSION_COOKIE_NAME = "pourlog_session"
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", str(DATABASE_PATH.parent / "backups")))
BACKUP_RETENTION = max(1, int(os.environ.get("BACKUP_RETENTION", "7")))
APP_ORIGIN_PARTS = urlparse(APP_URL)
APP_ORIGIN = f"{APP_ORIGIN_PARTS.scheme}://{APP_ORIGIN_PARTS.netloc}"
ALLOWED_ORIGINS = {
    origin.strip().rstrip("/")
    for origin in os.environ.get("CORS_ORIGINS", APP_ORIGIN).split(",")
    if origin.strip()
}

DB_LOCK = threading.RLock()
VAPID_LOCK = threading.Lock()
DRINK_CATEGORIES = {"BEER", "WINE", "SPIRIT", "COCKTAIL", "OTHER"}
BUSINESS_CATEGORIES = {"BAR", "RESTAURANT", "LIQUOR_STORE", "BREWERY", "WINERY", "OTHER"}
VISIBILITIES = {"FRIENDS", "PRIVATE", "PUBLIC"}
TIERS = {"FREE", "BASIC", "PRO"}


class APIError(Exception):
    def __init__(self, status: int, message: str, **extra: Any):
        super().__init__(message)
        self.status = status
        self.payload = {"error": message, **extra}


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4()}"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def check_rate_limit(
    key: str, limit: int, window_seconds: int, *, record: bool = True
) -> None:
    now = time.time()
    cutoff = now - window_seconds
    with database() as conn:
        conn.execute(
            "DELETE FROM rate_limit_attempts WHERE key=? AND attempted_at<=?",
            (key, cutoff),
        )
        attempts = many(
            conn,
            "SELECT attempted_at FROM rate_limit_attempts WHERE key=? ORDER BY attempted_at",
            (key,),
        )
        if len(attempts) >= limit:
            retry_after = max(
                1, int(attempts[0]["attempted_at"] + window_seconds - now) + 1
            )
            raise APIError(429, "Too many attempts. Please try again later.", retryAfter=retry_after)
        if record:
            conn.execute(
                "INSERT INTO rate_limit_attempts(key,attempted_at) VALUES(?,?)",
                (key, now),
            )
        if secrets.randbelow(100) == 0:
            conn.execute(
                "DELETE FROM rate_limit_attempts WHERE attempted_at<?", (now - 86_400,)
            )


def clear_rate_limit(key: str) -> None:
    with database() as conn:
        conn.execute("DELETE FROM rate_limit_attempts WHERE key=?", (key,))


def dict_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def init_db() -> None:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH)
    try:
        conn.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        user_columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
        if "email_verified_at" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN email_verified_at TEXT")
        if "bio" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN bio TEXT")
        if "drink_preferences" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN drink_preferences TEXT")
        migration_name = "require_existing_email_verification_20260801"
        migration = conn.execute(
            "SELECT name FROM app_migrations WHERE name=?", (migration_name,)
        ).fetchone()
        if not migration:
            conn.execute("UPDATE users SET email_verified_at=NULL")
            conn.execute("INSERT INTO app_migrations(name) VALUES(?)", (migration_name,))
        conn.execute("PRAGMA optimize")
        conn.commit()
    finally:
        conn.close()


@contextmanager
def database():
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def create_backup() -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = BACKUP_DIR / f"pourlog-{stamp}.sqlite3"
    with DB_LOCK:
        source = sqlite3.connect(DATABASE_PATH)
        destination = sqlite3.connect(backup_path)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
    backups = sorted(BACKUP_DIR.glob("pourlog-*.sqlite3"), reverse=True)
    for old_backup in backups[BACKUP_RETENTION:]:
        old_backup.unlink(missing_ok=True)
    return backup_path


def backup_worker() -> None:
    while True:
        time.sleep(86_400)
        try:
            create_backup()
        except Exception as exc:
            print(f"Backup failed: {exc}", file=sys.stderr)


def one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict[str, Any] | None:
    return dict_row(conn.execute(sql, params).fetchone())


def many(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def require_text(body: dict, key: str, *, minimum: int = 1, maximum: int | None = None) -> str:
    value = body.get(key)
    if not isinstance(value, str) or len(value.strip()) < minimum:
        raise APIError(400, f"{key} required")
    value = value.strip()
    if maximum is not None and len(value) > maximum:
        raise APIError(400, f"{key} is too long")
    return value


def optional_text(body: dict, key: str, maximum: int | None = None) -> str | None:
    value = body.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str) or (maximum is not None and len(value) > maximum):
        raise APIError(400, f"Invalid {key}")
    return value.strip()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return f"pbkdf2_sha256$310000${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, rounds, salt_hex, digest_hex = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        calculated = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt_hex), int(rounds)
        )
        return hmac.compare_digest(calculated.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def create_token(user_id: str) -> str:
    header = b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = b64url(
        json.dumps(
            {"sub": user_id, "exp": int(time.time()) + 30 * 86400},
            separators=(",", ":"),
        ).encode()
    )
    unsigned = f"{header}.{payload}"
    signature = b64url(hmac.new(JWT_SECRET.encode(), unsigned.encode(), hashlib.sha256).digest())
    return f"{unsigned}.{signature}"


def decode_token(token: str) -> str:
    try:
        header, payload, signature = token.split(".")
        expected = b64url(
            hmac.new(JWT_SECRET.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        data = json.loads(b64decode(payload))
        if data.get("exp", 0) < time.time() or not data.get("sub"):
            raise ValueError
        return str(data["sub"])
    except Exception as exc:
        raise APIError(401, "Invalid or expired token") from exc


def session_cookie(token: str = "", *, clear: bool = False) -> str:
    parts = [
        f"{SESSION_COOKIE_NAME}={token}",
        "Path=/",
        "HttpOnly",
        "SameSite=None" if APP_ORIGIN_PARTS.scheme == "https" else "SameSite=Lax",
    ]
    if APP_ORIGIN_PARTS.scheme == "https":
        parts.append("Secure")
    if clear:
        parts.extend(["Max-Age=0", "Expires=Thu, 01 Jan 1970 00:00:00 GMT"])
    else:
        parts.append("Max-Age=2592000")
    return "; ".join(parts)


def issue_session(conn: sqlite3.Connection, user_id: str) -> str:
    token = secrets.token_urlsafe(48)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    conn.execute("DELETE FROM sessions WHERE expires_at<=?", (utc_now(),))
    conn.execute(
        "INSERT INTO sessions(id,user_id,token_hash,expires_at) VALUES(?,?,?,?)",
        (new_id("ses"), user_id, token_hash, expires_at),
    )
    return token


def session_user(token: str) -> str:
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with database() as conn:
        session = one(
            conn,
            "SELECT user_id,expires_at FROM sessions WHERE token_hash=?",
            (token_hash,),
        )
        if not session or datetime.fromisoformat(session["expires_at"]) <= datetime.now(timezone.utc):
            if session:
                conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
            raise APIError(401, "Invalid or expired session")
        return session["user_id"]


def revoke_session(token: str) -> None:
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with database() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))


def friend_ids(conn: sqlite3.Connection, user_id: str) -> list[str]:
    rows = many(
        conn,
        """SELECT CASE WHEN requester_id = ? THEN addressee_id ELSE requester_id END friend_id
           FROM friendships
           WHERE (requester_id = ? OR addressee_id = ?) AND status = 'ACCEPTED'""",
        (user_id, user_id, user_id),
    )
    return [row["friend_id"] for row in rows]


def users_blocked(
    conn: sqlite3.Connection, first_user_id: str, second_user_id: str
) -> bool:
    return bool(
        one(
            conn,
            """SELECT 1 blocked FROM blocks
               WHERE (blocker_id=? AND blocked_id=?)
                  OR (blocker_id=? AND blocked_id=?)""",
            (first_user_id, second_user_id, second_user_id, first_user_id),
        )
    )


def require_checkin_access(
    conn: sqlite3.Connection, user_id: str, checkin_id: str
) -> dict[str, Any]:
    checkin = one(
        conn,
        "SELECT id,user_id,visibility,status FROM check_ins WHERE id=?",
        (checkin_id,),
    )
    if not checkin:
        raise APIError(404, "Checkin not found")
    if checkin["user_id"] == user_id:
        return checkin
    if users_blocked(conn, user_id, checkin["user_id"]):
        raise APIError(404, "Checkin not found")
    if checkin["status"] != "RATED":
        raise APIError(404, "Checkin not found")
    if checkin["visibility"] == "PUBLIC":
        return checkin
    if checkin["visibility"] == "FRIENDS":
        friendship = one(
            conn,
            """SELECT id FROM friendships
               WHERE status='ACCEPTED'
                 AND ((requester_id=? AND addressee_id=?)
                   OR (requester_id=? AND addressee_id=?))""",
            (user_id, checkin["user_id"], checkin["user_id"], user_id),
        )
        if friendship:
            return checkin
    raise APIError(404, "Checkin not found")


def placeholders(values: list[Any]) -> str:
    return ",".join("?" for _ in values)


def home_feed_page(
    conn: sqlite3.Connection, user_id: str, limit: int = 10, offset: int = 0
) -> dict[str, Any]:
    circle = [
        candidate
        for candidate in [user_id, *friend_ids(conn, user_id)]
        if candidate == user_id or not users_blocked(conn, user_id, candidate)
    ]
    rows = many(
        conn,
        f"""SELECT c.id,c.user_id userId,c.rating,c.note,
                   (c.photo_url IS NOT NULL) hasPhoto,c.status,
                   c.visibility,c.created_at createdAt,u.display_name displayName,u.username,
                   (u.avatar_url IS NOT NULL) hasAvatar,
                   d.id drinkId,d.name drinkName,d.category,
                   (SELECT COUNT(*) FROM reactions WHERE check_in_id=c.id) reactionCount,
                   (SELECT COUNT(*) FROM comments WHERE check_in_id=c.id) commentCount,
                   EXISTS(SELECT 1 FROM reactions mine
                          WHERE mine.check_in_id=c.id AND mine.user_id=?) likedByMe
            FROM check_ins c JOIN users u ON u.id=c.user_id
            JOIN drinks d ON d.id=c.drink_id
            WHERE c.user_id IN ({placeholders(circle)})
              AND c.visibility!='PRIVATE' AND c.status='RATED'
            ORDER BY c.created_at DESC,c.id DESC LIMIT ? OFFSET ?""",
        tuple([user_id] + circle + [limit + 1, offset]),
    )
    has_more = len(rows) > limit
    page = rows[:limit]
    return {"items": page, "hasMore": has_more, "nextOffset": offset + len(page)}


def leaderboard_data(conn: sqlite3.Connection, user_id: str) -> list[dict[str, Any]]:
    circle = [user_id, *friend_ids(conn, user_id)]
    return many(
        conn,
        f"""SELECT u.id,u.display_name displayName,COUNT(c.id) checkInCount,
                   AVG(c.rating) avgRatingGiven
            FROM users u LEFT JOIN check_ins c ON c.user_id=u.id AND c.status='RATED'
            WHERE u.id IN ({placeholders(circle)})
            GROUP BY u.id,u.display_name ORDER BY checkInCount DESC""",
        tuple(circle),
    )


def recompute_drink(conn: sqlite3.Connection, drink_id: str) -> None:
    aggregate = one(
        conn,
        "SELECT COALESCE(AVG(rating), 0) avg, COUNT(rating) count FROM check_ins WHERE drink_id = ?",
        (drink_id,),
    )
    conn.execute(
        "UPDATE drinks SET avg_rating = ?, ratings_count = ? WHERE id = ?",
        (aggregate["avg"], aggregate["count"], drink_id),
    )


def vapid_public_key() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    with VAPID_LOCK:
        VAPID_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
        if VAPID_KEY_PATH.exists():
            private_key = serialization.load_pem_private_key(
                VAPID_KEY_PATH.read_bytes(), password=None
            )
        else:
            private_key = ec.generate_private_key(ec.SECP256R1())
            VAPID_KEY_PATH.write_bytes(
                private_key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.TraditionalOpenSSL,
                    encryption_algorithm=serialization.NoEncryption(),
                )
            )
            try:
                VAPID_KEY_PATH.chmod(0o600)
            except OSError:
                pass
        raw_public_key = private_key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    return b64url(raw_public_key)


def push_message(row: dict[str, Any]) -> str:
    actor = row["actorDisplayName"]
    if row["type"] == "REACTION":
        return f"{actor} pani sinu {row.get('drinkName') or 'joogi'} postitusele südame."
    if row["type"] == "COMMENT":
        return f"{actor} vastas sinu {row.get('drinkName') or 'joogi'} postitusele."
    if row["type"] == "FRIEND_REQUEST":
        return f"{actor} saatis sulle sõbrakutse."
    return f"{actor} võttis sinu sõbrakutse vastu."


def deliver_push(notification_id: str) -> None:
    try:
        from pywebpush import WebPushException, webpush

        with database() as conn:
            notification = one(
                conn,
                """SELECT n.type,n.user_id userId,u.display_name actorDisplayName,
                          d.name drinkName
                   FROM notifications n
                   JOIN users u ON u.id=n.actor_id
                   LEFT JOIN check_ins c ON c.id=n.check_in_id
                   LEFT JOIN drinks d ON d.id=c.drink_id
                   WHERE n.id=?""",
                (notification_id,),
            )
            if not notification:
                return
            subscriptions = many(
                conn,
                "SELECT endpoint,p256dh,auth FROM push_subscriptions WHERE user_id=?",
                (notification["userId"],),
            )
        payload = json.dumps(
            {
                "title": "Sipster",
                "body": push_message(notification),
                "url": "/",
                "tag": notification_id,
            },
            ensure_ascii=False,
        )
        expired: list[str] = []
        for subscription in subscriptions:
            try:
                webpush(
                    subscription_info={
                        "endpoint": subscription["endpoint"],
                        "keys": {
                            "p256dh": subscription["p256dh"],
                            "auth": subscription["auth"],
                        },
                    },
                    data=payload,
                    vapid_private_key=str(VAPID_KEY_PATH),
                    vapid_claims={"sub": VAPID_SUBJECT},
                    ttl=86400,
                    timeout=10,
                )
            except WebPushException as exc:
                if exc.response is not None and exc.response.status_code in (404, 410):
                    expired.append(subscription["endpoint"])
            except Exception:
                continue
        if expired:
            with database() as conn:
                conn.executemany(
                    "DELETE FROM push_subscriptions WHERE endpoint=?",
                    [(endpoint,) for endpoint in expired],
                )
    except Exception:
        return


def queue_push(notification_id: str) -> None:
    threading.Thread(target=deliver_push, args=(notification_id,), daemon=True).start()


def add_notification(
    conn: sqlite3.Connection,
    recipient_id: str,
    actor_id: str,
    kind: str,
    *,
    checkin_id: str | None = None,
    friendship_id: str | None = None,
) -> None:
    if recipient_id == actor_id:
        return
    if kind == "REACTION":
        existing = one(
            conn,
            """SELECT id FROM notifications
               WHERE user_id=? AND actor_id=? AND type='REACTION' AND check_in_id=?""",
            (recipient_id, actor_id, checkin_id),
        )
        if existing:
            conn.execute(
                "UPDATE notifications SET read_at=NULL, created_at=CURRENT_TIMESTAMP WHERE id=?",
                (existing["id"],),
            )
            queue_push(existing["id"])
            return
    notification_id = new_id("ntf")
    conn.execute(
        """INSERT INTO notifications(id,user_id,actor_id,type,check_in_id,friendship_id)
           VALUES(?,?,?,?,?,?)""",
        (notification_id, recipient_id, actor_id, kind, checkin_id, friendship_id),
    )
    queue_push(notification_id)


def membership(conn: sqlite3.Connection, business_id: str, user_id: str) -> dict[str, Any]:
    row = one(
        conn,
        "SELECT * FROM business_members WHERE business_id = ? AND user_id = ?",
        (business_id, user_id),
    )
    if not row:
        raise APIError(403, "Not a member of this business")
    return row


def public_user(row: dict[str, Any]) -> dict[str, Any]:
    try:
        preferences = json.loads(row.get("drink_preferences") or "[]")
    except (json.JSONDecodeError, TypeError):
        preferences = []
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row.get("email"),
        "displayName": row["display_name"],
        "avatarUrl": row.get("avatar_url"),
        "bio": row.get("bio") or "",
        "drinkPreferences": preferences if isinstance(preferences, list) else [],
        "emailVerified": bool(row.get("email_verified_at")),
    }


def issue_email_verification(conn: sqlite3.Connection, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
    conn.execute(
        "DELETE FROM email_verification_tokens WHERE user_id=? AND used_at IS NULL",
        (user_id,),
    )
    conn.execute(
        """INSERT INTO email_verification_tokens(id,user_id,token_hash,expires_at)
           VALUES(?,?,?,?)""",
        (new_id("evt"), user_id, token_hash, expires_at),
    )
    return token


def issue_password_reset(conn: sqlite3.Connection, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    conn.execute(
        "DELETE FROM password_reset_tokens WHERE user_id=? AND used_at IS NULL",
        (user_id,),
    )
    conn.execute(
        """INSERT INTO password_reset_tokens(id,user_id,token_hash,expires_at)
           VALUES(?,?,?,?)""",
        (new_id("prt"), user_id, token_hash, expires_at),
    )
    return token


def send_verification_email(email: str, display_name: str, token: str) -> bool:
    if not RESEND_API_KEY:
        return False
    verify_url = f"{APP_URL}/?verify={token}"
    safe_name = html.escape(display_name)
    safe_url = html.escape(verify_url, quote=True)
    payload = json.dumps(
        {
            "from": EMAIL_FROM,
            "to": [email],
            "subject": "Kinnita oma Sipsteri e-post",
            "html": (
                f"<h2>Tere, {safe_name}!</h2>"
                "<p>Vajuta allolevat nuppu, et kinnitada oma Sipsteri konto e-post.</p>"
                f'<p><a href="{safe_url}" style="display:inline-block;padding:12px 18px;'
                "background:#f1a61b;color:#171712;text-decoration:none;border-radius:10px;"
                'font-weight:bold">Kinnita e-post</a></p>'
                "<p>Link kehtib 24 tundi. Kui sina kontot ei loonud, võid kirja eirata.</p>"
            ),
        }
    ).encode()
    request = Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            return 200 <= response.status < 300
    except Exception:
        return False


def send_password_reset_email(email: str, display_name: str, token: str) -> bool:
    if not RESEND_API_KEY:
        return False
    reset_url = f"{APP_URL}/?reset={token}"
    safe_name = html.escape(display_name)
    safe_url = html.escape(reset_url, quote=True)
    payload = json.dumps(
        {
            "from": EMAIL_FROM,
            "to": [email],
            "subject": "Taasta oma Sipsteri parool",
            "html": (
                f"<h2>Tere, {safe_name}!</h2>"
                "<p>Saime palve sinu Sipsteri konto parooli muutmiseks.</p>"
                f'<p><a href="{safe_url}" style="display:inline-block;padding:12px 18px;'
                "background:#f1a61b;color:#171712;text-decoration:none;border-radius:10px;"
                'font-weight:bold">Määra uus parool</a></p>'
                "<p>Link kehtib ühe tunni. Kui sina seda ei palunud, võid kirja eirata.</p>"
            ),
        },
        ensure_ascii=False,
    ).encode()
    request = Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            return 200 <= response.status < 300
    except Exception:
        return False


class SipsterHandler(BaseHTTPRequestHandler):
    server_version = "SipsterPython/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f'{self.address_string()} - [{self.log_date_time_string()}] {fmt % args}\n')

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._headers()
        self.end_headers()

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PATCH(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def _headers(
        self,
        content_type: str = "application/json; charset=utf-8",
        cache_control: str = "no-store",
    ) -> None:
        self.send_header("Content-Type", content_type)
        origin = self.headers.get("Origin", "").rstrip("/")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Credentials", "true")
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    def respond(
        self, payload: Any = None, status: int = 200, headers: dict[str, str] | None = None
    ) -> None:
        data = b"" if status == 204 else json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self._headers()
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def respond_image(self, data_url: str | None) -> None:
        if not data_url:
            raise APIError(404, "Image not found")
        match = re.fullmatch(r"data:(image/(?:jpeg|png|webp));base64,(.+)", data_url, re.DOTALL)
        if not match:
            raise APIError(404, "Image not found")
        try:
            image_data = base64.b64decode(match.group(2), validate=True)
        except (binascii.Error, ValueError, TypeError) as exc:
            raise APIError(404, "Image not found") from exc
        etag = f'"{hashlib.sha256(image_data).hexdigest()}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self._headers(match.group(1), "private, max-age=0, must-revalidate")
            self.send_header("ETag", etag)
            self.end_headers()
            return
        self.send_response(200)
        self._headers(match.group(1), "private, max-age=0, must-revalidate")
        self.send_header("ETag", etag)
        self.send_header("Content-Length", str(len(image_data)))
        self.end_headers()
        self.wfile.write(image_data)

    def json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0:
            return {}
        if length > 12_000_000:
            raise APIError(413, "Request body too large")
        try:
            value = json.loads(self.rfile.read(length))
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (json.JSONDecodeError, ValueError) as exc:
            raise APIError(400, "Invalid JSON body") from exc

    def authenticate(self) -> str:
        header = self.headers.get("Authorization", "")
        if header.startswith("Bearer "):
            bearer_token = header[7:]
            try:
                return session_user(bearer_token)
            except APIError:
                # Keep previously issued JWT API tokens working during migration.
                return decode_token(bearer_token)
        session_token = self.session_token()
        if session_token:
            return session_user(session_token)
        raise APIError(401, "Missing session")

    def session_token(self) -> str | None:
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        session = cookies.get(SESSION_COOKIE_NAME)
        return session.value if session else None

    def client_ip(self) -> str:
        forwarded = self.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",", 1)[0].strip()
        return self.client_address[0]

    def _dispatch(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
        try:
            if self.command == "GET" and path == "/health":
                with database() as conn:
                    one(conn, "SELECT 1 ok")
                backups = sorted(BACKUP_DIR.glob("pourlog-*.sqlite3"), reverse=True)
                return self.respond(
                    {"ok": True, "database": True, "backup": backups[0].name if backups else None}
                )
            if self.command == "POST" and path == "/auth/register":
                return self.register()
            if self.command == "POST" and path == "/auth/login":
                return self.login()
            if self.command == "POST" and path == "/auth/verify-email":
                return self.verify_email()
            if self.command == "POST" and path == "/auth/logout":
                return self.logout()
            if self.command == "POST" and path == "/auth/forgot-password":
                return self.forgot_password()
            if self.command == "POST" and path == "/auth/reset-password":
                return self.reset_password()

            user_id = self.authenticate()
            if self.command == "GET" and path == "/bootstrap":
                return self.bootstrap(user_id)
            if self.command == "GET" and path == "/me":
                return self.me(user_id)
            if self.command == "PATCH" and path == "/me":
                return self.update_me(user_id)
            if self.command == "DELETE" and path == "/me":
                return self.delete_account(user_id)
            if self.command == "POST" and path == "/auth/resend-verification":
                return self.resend_verification(user_id)
            if path == "/friends" and self.command == "GET":
                return self.get_friends(user_id)
            if path == "/friends/requests" and self.command == "POST":
                return self.friend_request(user_id)
            if path == "/friends/requests/incoming" and self.command == "GET":
                return self.incoming_requests(user_id)
            if path == "/users/search" and self.command == "GET":
                return self.search_users(user_id, query)
            if path == "/blocks" and self.command == "GET":
                return self.get_blocks(user_id)
            if path == "/reports" and self.command == "POST":
                return self.create_report(user_id)

            match = re.fullmatch(r"/users/([^/]+)/block", path)
            if match and self.command in {"POST", "DELETE"}:
                return self.block_user(user_id, match.group(1))
            match = re.fullmatch(r"/users/([^/]+)/avatar", path)
            if match and self.command == "GET":
                return self.user_avatar(user_id, match.group(1))
            match = re.fullmatch(r"/users/([^/]+)", path)
            if match and self.command == "GET":
                return self.get_user_profile(user_id, match.group(1))

            if path == "/notifications" and self.command == "GET":
                return self.notifications(user_id)
            if path == "/notifications/read" and self.command == "PATCH":
                return self.read_notifications(user_id)
            if path == "/push/public-key" and self.command == "GET":
                return self.respond({"publicKey": vapid_public_key()})
            if path == "/push/subscribe" and self.command == "POST":
                return self.subscribe_push(user_id)
            if path == "/push/subscribe" and self.command == "DELETE":
                return self.unsubscribe_push(user_id)

            match = re.fullmatch(r"/friends/requests/([^/]+)/(accept|decline)", path)
            if match and self.command == "POST":
                return self.friend_response(user_id, match.group(1), match.group(2))

            if path == "/drinks/search" and self.command == "GET":
                return self.search_drinks(user_id, query)
            if path == "/drinks" and self.command == "POST":
                return self.create_drink(user_id)
            match = re.fullmatch(r"/drinks/barcode/([^/]+)", path)
            if match and self.command == "GET":
                return self.barcode(user_id, match.group(1))
            match = re.fullmatch(r"/drinks/([^/]+)", path)
            if match and self.command == "GET":
                return self.get_drink(user_id, match.group(1))

            if path == "/checkins" and self.command == "POST":
                return self.create_checkin(user_id)
            if path == "/checkins/pending" and self.command == "GET":
                return self.pending_checkins(user_id)
            match = re.fullmatch(r"/checkins/([^/]+)/rate", path)
            if match and self.command == "PATCH":
                return self.rate_checkin(user_id, match.group(1))
            match = re.fullmatch(r"/checkins/([^/]+)/photo", path)
            if match and self.command == "GET":
                return self.checkin_photo(user_id, match.group(1))
            match = re.fullmatch(r"/checkins/([^/]+)/(reactions|comments)", path)
            if match:
                return self.social(user_id, match.group(1), match.group(2))
            match = re.fullmatch(r"/checkins/([^/]+)", path)
            if match:
                if self.command == "GET":
                    return self.get_checkin(user_id, match.group(1))
                if self.command == "PATCH":
                    return self.update_checkin(user_id, match.group(1))
                if self.command == "DELETE":
                    return self.delete_checkin(user_id, match.group(1))

            if path == "/conversations" and self.command == "GET":
                return self.get_conversations(user_id)
            if path == "/conversations" and self.command == "POST":
                return self.start_conversation(user_id)
            match = re.fullmatch(r"/conversations/([^/]+)/messages", path)
            if match:
                return self.conversation_messages(user_id, match.group(1))

            if path == "/feed" and self.command == "GET":
                return self.feed(user_id, query)
            if path == "/leaderboard" and self.command == "GET":
                return self.leaderboard(user_id)

            if path == "/businesses/search" and self.command == "GET":
                return self.search_businesses(user_id, query)
            if path == "/businesses" and self.command == "POST":
                return self.create_business(user_id)
            match = re.fullmatch(
                r"/businesses/([^/]+)(?:/(members|tier|menu|analytics|sponsor))?", path
            )
            if match:
                return self.business_route(user_id, match.group(1), match.group(2))
            raise APIError(404, "Not found")
        except APIError as exc:
            self.respond(exc.payload, exc.status)
        except sqlite3.IntegrityError as exc:
            self.respond({"error": "Conflict", "details": str(exc)}, 409)
        except Exception as exc:
            self.log_error("Unhandled error: %r", exc)
            self.respond({"error": "Internal server error"}, 500)

    def register(self) -> None:
        check_rate_limit(f"register:ip:{self.client_ip()}", 5, 3600)
        body = self.json_body()
        username = require_text(body, "username", minimum=3, maximum=30)
        email = require_text(body, "email")
        password = require_text(body, "password", minimum=10, maximum=256)
        display_name = require_text(body, "displayName", maximum=60)
        if not re.fullmatch(r"[A-Za-z0-9_]+", username) or "@" not in email:
            raise APIError(400, "Invalid input")
        with database() as conn:
            existing = one(
                conn,
                "SELECT id FROM users WHERE username = ? OR email = ?",
                (username, email),
            )
            if existing:
                raise APIError(409, "Username or email already in use")
            user_id = new_id("usr")
            conn.execute(
                "INSERT INTO users(id,username,email,password_hash,display_name) VALUES(?,?,?,?,?)",
                (user_id, username, email, hash_password(password), display_name),
            )
            verification_token = issue_email_verification(conn, user_id)
            browser_session = issue_session(conn, user_id)
        email_sent = send_verification_email(email, display_name, verification_token)
        auth_token = browser_session
        self.respond(
            {
                "token": auth_token,
                "user": {
                    "id": user_id,
                    "username": username,
                    "email": email,
                    "displayName": display_name,
                    "emailVerified": False,
                },
                "verificationEmailSent": email_sent,
            },
            201,
            {"Set-Cookie": session_cookie(browser_session)},
        )

    def login(self) -> None:
        body = self.json_body()
        username = require_text(body, "username")
        password = require_text(body, "password")
        ip_address = self.client_ip()
        ip_key = f"login:ip:{ip_address}"
        account_key = f"login:account:{username.casefold()}"
        check_rate_limit(ip_key, 30, 900, record=False)
        check_rate_limit(account_key, 10, 900, record=False)
        with database() as conn:
            user = one(conn, "SELECT * FROM users WHERE username = ?", (username,))
            if not user or not verify_password(password, user["password_hash"]):
                user = None
            else:
                browser_session = issue_session(conn, user["id"])
        if not user:
            check_rate_limit(ip_key, 30, 900)
            check_rate_limit(account_key, 10, 900)
            raise APIError(401, "Invalid username or password")
        clear_rate_limit(account_key)
        auth_token = browser_session
        self.respond(
            {
                "token": auth_token,
                "user": public_user(user),
            },
            headers={"Set-Cookie": session_cookie(browser_session)},
        )

    def logout(self) -> None:
        token = self.session_token()
        if token:
            revoke_session(token)
        header = self.headers.get("Authorization", "")
        if header.startswith("Bearer ") and header[7:].count(".") != 2:
            revoke_session(header[7:])
        self.respond({"ok": True}, headers={"Set-Cookie": session_cookie(clear=True)})

    def forgot_password(self) -> None:
        check_rate_limit(f"forgot-password:ip:{self.client_ip()}", 5, 3600)
        email = require_text(self.json_body(), "email", maximum=254).casefold()
        email_key = hashlib.sha256(email.encode()).hexdigest()
        check_rate_limit(f"forgot-password:email:{email_key}", 3, 3600)
        with database() as conn:
            user = one(conn, "SELECT * FROM users WHERE email=?", (email,))
            reset_token = issue_password_reset(conn, user["id"]) if user else None
        if user and reset_token:
            send_password_reset_email(user["email"], user["display_name"], reset_token)
        self.respond(
            {"ok": True, "message": "Kui konto leidub, saatsime parooli taastamise kirja."}
        )

    def reset_password(self) -> None:
        check_rate_limit(f"reset-password:ip:{self.client_ip()}", 10, 3600)
        body = self.json_body()
        token = require_text(body, "token", minimum=20, maximum=256)
        password = require_text(body, "password", minimum=10, maximum=256)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with database() as conn:
            record = one(
                conn,
                "SELECT * FROM password_reset_tokens WHERE token_hash=?",
                (token_hash,),
            )
            if not record or record["used_at"]:
                raise APIError(400, "Parooli taastamise link ei kehti")
            if datetime.fromisoformat(record["expires_at"]) <= datetime.now(timezone.utc):
                raise APIError(400, "Parooli taastamise link on aegunud")
            changed_at = utc_now()
            conn.execute(
                "UPDATE users SET password_hash=? WHERE id=?",
                (hash_password(password), record["user_id"]),
            )
            conn.execute(
                "UPDATE password_reset_tokens SET used_at=? WHERE id=?",
                (changed_at, record["id"]),
            )
            conn.execute("DELETE FROM sessions WHERE user_id=?", (record["user_id"],))
        self.respond({"ok": True})

    def verify_email(self) -> None:
        check_rate_limit(f"verify-email:ip:{self.client_ip()}", 20, 900)
        token = require_text(self.json_body(), "token", minimum=20, maximum=256)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with database() as conn:
            record = one(
                conn,
                "SELECT * FROM email_verification_tokens WHERE token_hash=?",
                (token_hash,),
            )
            if not record or record["used_at"]:
                raise APIError(400, "Kinnituslink ei kehti")
            if datetime.fromisoformat(record["expires_at"]) < datetime.now(timezone.utc):
                raise APIError(400, "Kinnituslink on aegunud")
            verified_at = utc_now()
            conn.execute(
                "UPDATE users SET email_verified_at=? WHERE id=?",
                (verified_at, record["user_id"]),
            )
            conn.execute(
                "UPDATE email_verification_tokens SET used_at=? WHERE id=?",
                (verified_at, record["id"]),
            )
            user = one(conn, "SELECT * FROM users WHERE id=?", (record["user_id"],))
        self.respond({"verified": True, "user": public_user(user)})

    def resend_verification(self, user_id: str) -> None:
        check_rate_limit(f"resend-verification:user:{user_id}", 3, 3600)
        with database() as conn:
            user = one(conn, "SELECT * FROM users WHERE id=?", (user_id,))
            if not user:
                raise APIError(404, "User not found")
            if user.get("email_verified_at"):
                return self.respond({"verified": True, "emailSent": False})
            token = issue_email_verification(conn, user_id)
        email_sent = send_verification_email(user["email"], user["display_name"], token)
        if not email_sent:
            raise APIError(503, "Kinnituskirja saatmine ebaõnnestus")
        self.respond({"verified": False, "emailSent": True})

    def me(self, user_id: str) -> None:
        with database() as conn:
            user = one(conn, "SELECT * FROM users WHERE id = ?", (user_id,))
        if not user:
            raise APIError(404, "User not found")
        self.respond(public_user(user))

    def bootstrap(self, user_id: str) -> None:
        with database() as conn:
            user = one(conn, "SELECT * FROM users WHERE id=?", (user_id,))
            if not user:
                raise APIError(404, "User not found")
            feed = home_feed_page(conn, user_id)
            leaderboard = leaderboard_data(conn, user_id)
            unread = one(
                conn,
                "SELECT COUNT(*) count FROM notifications WHERE user_id=? AND read_at IS NULL",
                (user_id,),
            )
        self.respond(
            {
                "user": public_user(user),
                "feed": feed,
                "leaderboard": leaderboard,
                "notificationCount": unread["count"] if unread else 0,
            }
        )

    def update_me(self, user_id: str) -> None:
        body = self.json_body()
        display_name = optional_text(body, "displayName", 60)
        bio = optional_text(body, "bio", 300)
        avatar_url = body.get("avatarUrl")
        if avatar_url is not None:
            if avatar_url == "":
                avatar_url = None
            elif not isinstance(avatar_url, str) or not avatar_url.startswith("data:image/jpeg;base64,"):
                raise APIError(400, "Invalid profile image")
            elif len(avatar_url) > 700_000:
                raise APIError(413, "Profile image is too large")
        preferences = body.get("drinkPreferences")
        if preferences is not None:
            if (
                not isinstance(preferences, list)
                or len(preferences) > 8
                or any(not isinstance(value, str) or not value.strip() or len(value.strip()) > 30 for value in preferences)
            ):
                raise APIError(400, "Invalid drink preferences")
            preferences = list(dict.fromkeys(value.strip() for value in preferences))
        if not any(key in body for key in ("displayName", "bio", "avatarUrl", "drinkPreferences")):
            raise APIError(400, "Nothing to update")
        with database() as conn:
            current = one(conn, "SELECT * FROM users WHERE id=?", (user_id,))
            if not current:
                raise APIError(404, "User not found")
            conn.execute(
                """UPDATE users SET display_name=?,bio=?,avatar_url=?,drink_preferences=?
                   WHERE id=?""",
                (
                    display_name if "displayName" in body else current["display_name"],
                    bio if "bio" in body else current.get("bio"),
                    avatar_url if "avatarUrl" in body else current.get("avatar_url"),
                    json.dumps(preferences, ensure_ascii=False) if preferences is not None else current.get("drink_preferences"),
                    user_id,
                ),
            )
            updated = one(conn, "SELECT * FROM users WHERE id=?", (user_id,))
        self.respond(public_user(updated))

    def search_users(self, user_id: str, query: dict[str, str]) -> None:
        term = query.get("q", "").strip()
        if len(term) < 2:
            return self.respond([])
        with database() as conn:
            rows = many(
                conn,
                """SELECT u.id,u.username,u.display_name displayName,
                          (u.avatar_url IS NOT NULL) hasAvatar,
                          u.bio,
                          CASE
                            WHEN f.status='ACCEPTED' THEN 'FRIEND'
                            WHEN f.requester_id=? AND f.status='PENDING' THEN 'PENDING_SENT'
                            WHEN f.addressee_id=? AND f.status='PENDING' THEN 'PENDING_RECEIVED'
                            ELSE 'NONE'
                          END relationship
                   FROM users u
                   LEFT JOIN friendships f ON
                     ((f.requester_id=? AND f.addressee_id=u.id)
                       OR (f.addressee_id=? AND f.requester_id=u.id))
                     AND f.status IN ('PENDING','ACCEPTED')
                   WHERE u.id!=?
                     AND (u.username LIKE ? COLLATE NOCASE OR u.display_name LIKE ? COLLATE NOCASE)
                     AND NOT EXISTS (
                       SELECT 1 FROM blocks b
                       WHERE (b.blocker_id=? AND b.blocked_id=u.id)
                          OR (b.blocker_id=u.id AND b.blocked_id=?))
                   ORDER BY CASE WHEN u.username LIKE ? COLLATE NOCASE THEN 0 ELSE 1 END,
                            u.display_name
                   LIMIT 20""",
                (
                    user_id, user_id, user_id, user_id, user_id,
                    f"%{term}%", f"%{term}%", user_id, user_id, f"{term}%",
                ),
            )
        self.respond(rows)

    def get_user_profile(self, user_id: str, username: str) -> None:
        with database() as conn:
            target = one(conn, "SELECT * FROM users WHERE username=?", (username,))
            if not target or users_blocked(conn, user_id, target["id"]):
                raise APIError(404, "User not found")
            friendship = one(
                conn,
                """SELECT requester_id,addressee_id,status FROM friendships
                   WHERE (requester_id=? AND addressee_id=?)
                      OR (requester_id=? AND addressee_id=?)""",
                (user_id, target["id"], target["id"], user_id),
            )
            if target["id"] == user_id:
                relationship = "SELF"
                visibility_clause = "1=1"
            elif friendship and friendship["status"] == "ACCEPTED":
                relationship = "FRIEND"
                visibility_clause = "c.visibility IN ('PUBLIC','FRIENDS')"
            else:
                relationship = (
                    "PENDING_SENT" if friendship and friendship["requester_id"] == user_id
                    else "PENDING_RECEIVED" if friendship else "NONE"
                )
                visibility_clause = "c.visibility='PUBLIC'"
            posts = many(
                conn,
                f"""SELECT c.id,c.user_id userId,c.rating,c.note,
                           (c.photo_url IS NOT NULL) hasPhoto,
                           c.visibility,c.created_at createdAt,d.name drinkName,d.category,
                           (SELECT COUNT(*) FROM reactions WHERE check_in_id=c.id) reactionCount,
                           (SELECT COUNT(*) FROM comments WHERE check_in_id=c.id) commentCount,
                           EXISTS(SELECT 1 FROM reactions mine
                                  WHERE mine.check_in_id=c.id AND mine.user_id=?) likedByMe
                    FROM check_ins c JOIN drinks d ON d.id=c.drink_id
                    WHERE c.user_id=? AND c.status='RATED' AND {visibility_clause}
                    ORDER BY c.created_at DESC LIMIT 12""",
                (user_id, target["id"]),
            )
            stats = one(
                conn,
                f"""SELECT COUNT(*) checkInCount,COALESCE(AVG(c.rating),0) avgRating
                    FROM check_ins c WHERE c.user_id=? AND c.status='RATED'
                      AND {visibility_clause}""",
                (target["id"],),
            )
        profile = public_user(target)
        profile.pop("email", None)
        profile.pop("emailVerified", None)
        profile.pop("avatarUrl", None)
        profile["hasAvatar"] = bool(target.get("avatar_url"))
        profile.update({"relationship": relationship, "stats": stats, "posts": posts})
        self.respond(profile)

    def get_blocks(self, user_id: str) -> None:
        with database() as conn:
            rows = many(
                conn,
                """SELECT u.id,u.username,u.display_name displayName,
                          (u.avatar_url IS NOT NULL) hasAvatar,
                          b.created_at createdAt
                   FROM blocks b JOIN users u ON u.id=b.blocked_id
                   WHERE b.blocker_id=? ORDER BY b.created_at DESC""",
                (user_id,),
            )
        self.respond(rows)

    def user_avatar(self, user_id: str, target_id: str) -> None:
        with database() as conn:
            target = one(conn, "SELECT id,avatar_url FROM users WHERE id=?", (target_id,))
            if not target or users_blocked(conn, user_id, target_id):
                raise APIError(404, "Profile image not found")
        self.respond_image(target.get("avatar_url"))

    def block_user(self, user_id: str, target_id: str) -> None:
        if target_id == user_id:
            raise APIError(400, "Can't block yourself")
        with database() as conn:
            if not one(conn, "SELECT id FROM users WHERE id=?", (target_id,)):
                raise APIError(404, "User not found")
            if self.command == "DELETE":
                conn.execute(
                    "DELETE FROM blocks WHERE blocker_id=? AND blocked_id=?",
                    (user_id, target_id),
                )
                return self.respond(status=204)
            conn.execute(
                "INSERT OR IGNORE INTO blocks(blocker_id,blocked_id) VALUES(?,?)",
                (user_id, target_id),
            )
            conn.execute(
                """DELETE FROM friendships
                   WHERE (requester_id=? AND addressee_id=?)
                      OR (requester_id=? AND addressee_id=?)""",
                (user_id, target_id, target_id, user_id),
            )
            conn.execute(
                """DELETE FROM notifications
                   WHERE (user_id=? AND actor_id=?) OR (user_id=? AND actor_id=?)""",
                (user_id, target_id, target_id, user_id),
            )
        self.respond({"blocked": True})

    def create_report(self, user_id: str) -> None:
        check_rate_limit(f"report:user:{user_id}", 10, 3600)
        body = self.json_body()
        checkin_id = optional_text(body, "checkInId", 80)
        reported_user_id = optional_text(body, "reportedUserId", 80)
        reason = require_text(body, "reason", minimum=3, maximum=500)
        if not checkin_id and not reported_user_id:
            raise APIError(400, "Choose a post or user to report")
        with database() as conn:
            if checkin_id:
                checkin = require_checkin_access(conn, user_id, checkin_id)
                if checkin["user_id"] == user_id:
                    raise APIError(400, "Can't report your own post")
                reported_user_id = checkin["user_id"]
            elif reported_user_id:
                if reported_user_id == user_id:
                    raise APIError(400, "Can't report yourself")
                if not one(conn, "SELECT id FROM users WHERE id=?", (reported_user_id,)):
                    raise APIError(404, "User not found")
            report_id = new_id("rpt")
            conn.execute(
                """INSERT INTO reports(id,reporter_id,check_in_id,reported_user_id,reason)
                   VALUES(?,?,?,?,?)""",
                (report_id, user_id, checkin_id, reported_user_id, reason),
            )
        self.respond({"id": report_id, "status": "OPEN"}, 201)

    def delete_account(self, user_id: str) -> None:
        body = self.json_body()
        confirmation = require_text(body, "confirmation", maximum=30)
        if confirmation != "KUSTUTA":
            raise APIError(400, "Kinnituseks kirjuta KUSTUTA")
        with database() as conn:
            user = one(conn, "SELECT username FROM users WHERE id=?", (user_id,))
            if not user:
                raise APIError(404, "User not found")
            affected_drinks = many(
                conn, "SELECT DISTINCT drink_id FROM check_ins WHERE user_id=?", (user_id,)
            )
            conn.execute("DELETE FROM reactions WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM comments WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM messages WHERE sender_id=?", (user_id,))
            conn.execute(
                "DELETE FROM conversations WHERE user_a_id=? OR user_b_id=?",
                (user_id, user_id),
            )
            conn.execute(
                "DELETE FROM friendships WHERE requester_id=? OR addressee_id=?",
                (user_id, user_id),
            )
            conn.execute("DELETE FROM business_members WHERE user_id=?", (user_id,))
            conn.execute("UPDATE businesses SET claimed_by_id=NULL WHERE claimed_by_id=?", (user_id,))
            conn.execute("UPDATE drinks SET created_by_id=NULL WHERE created_by_id=?", (user_id,))
            conn.execute("DELETE FROM check_ins WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM users WHERE id=?", (user_id,))
            for drink in affected_drinks:
                recompute_drink(conn, drink["drink_id"])
        self.respond(
            {"deleted": True}, headers={"Set-Cookie": session_cookie(clear=True)}
        )

    def friend_request(self, user_id: str) -> None:
        username = require_text(self.json_body(), "username")
        with database() as conn:
            target = one(conn, "SELECT id FROM users WHERE username = ?", (username,))
            if not target:
                raise APIError(404, "No user with that username")
            if target["id"] == user_id:
                raise APIError(400, "Can't friend yourself")
            if users_blocked(conn, user_id, target["id"]):
                raise APIError(404, "No user with that username")
            reverse = one(
                conn,
                "SELECT * FROM friendships WHERE requester_id = ? AND addressee_id = ?",
                (target["id"], user_id),
            )
            if reverse:
                if reverse["status"] == "ACCEPTED":
                    return self.respond({"status": "ACCEPTED", "note": "Already friends"})
                conn.execute(
                    "UPDATE friendships SET status='ACCEPTED', responded_at=? WHERE id=?",
                    (utc_now(), reverse["id"]),
                )
                return self.respond({"status": "ACCEPTED"})
            existing = one(
                conn,
                "SELECT status FROM friendships WHERE requester_id = ? AND addressee_id = ?",
                (user_id, target["id"]),
            )
            if existing:
                return self.respond({"status": existing["status"], "note": "Request already exists"})
            friendship_id = new_id("frq")
            conn.execute(
                "INSERT INTO friendships(id,requester_id,addressee_id,status) VALUES(?,?,?,'PENDING')",
                (friendship_id, user_id, target["id"]),
            )
            add_notification(
                conn,
                target["id"],
                user_id,
                "FRIEND_REQUEST",
                friendship_id=friendship_id,
            )
        self.respond({"status": "PENDING"}, 201)

    def friend_response(self, user_id: str, request_id: str, action: str) -> None:
        with database() as conn:
            request = one(
                conn,
                "SELECT * FROM friendships WHERE id = ? AND addressee_id = ?",
                (request_id, user_id),
            )
            if not request:
                raise APIError(404, "Request not found")
            status = "ACCEPTED" if action == "accept" else "DECLINED"
            conn.execute(
                "UPDATE friendships SET status=?, responded_at=? WHERE id=?",
                (status, utc_now(), request_id),
            )
            if status == "ACCEPTED":
                add_notification(
                    conn,
                    request["requester_id"],
                    user_id,
                    "FRIEND_ACCEPTED",
                    friendship_id=request_id,
                )
        self.respond({"status": status})

    def notifications(self, user_id: str) -> None:
        with database() as conn:
            rows = many(
                conn,
                """SELECT n.id,n.type,n.check_in_id checkInId,n.friendship_id friendshipId,
                          n.created_at createdAt,n.read_at readAt,
                          u.display_name actorDisplayName,u.username actorUsername,
                          d.name drinkName
                   FROM notifications n
                   JOIN users u ON u.id=n.actor_id
                   LEFT JOIN check_ins c ON c.id=n.check_in_id
                   LEFT JOIN drinks d ON d.id=c.drink_id
                   WHERE n.user_id=?
                   ORDER BY n.created_at DESC LIMIT 100""",
                (user_id,),
            )
        self.respond(rows)

    def read_notifications(self, user_id: str) -> None:
        with database() as conn:
            conn.execute(
                "UPDATE notifications SET read_at=? WHERE user_id=? AND read_at IS NULL",
                (utc_now(), user_id),
            )
        self.respond(status=204)

    def subscribe_push(self, user_id: str) -> None:
        body = self.json_body()
        endpoint = require_text(body, "endpoint", maximum=4096)
        keys = body.get("keys")
        if not isinstance(keys, dict):
            raise APIError(400, "Push subscription keys required")
        p256dh = require_text(keys, "p256dh", maximum=512)
        auth = require_text(keys, "auth", maximum=512)
        if not endpoint.startswith("https://"):
            raise APIError(400, "Invalid push endpoint")
        with database() as conn:
            conn.execute(
                """INSERT INTO push_subscriptions(id,user_id,endpoint,p256dh,auth)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(endpoint) DO UPDATE SET
                     user_id=excluded.user_id,p256dh=excluded.p256dh,auth=excluded.auth,
                     updated_at=CURRENT_TIMESTAMP""",
                (new_id("psh"), user_id, endpoint, p256dh, auth),
            )
        self.respond({"subscribed": True}, 201)

    def unsubscribe_push(self, user_id: str) -> None:
        endpoint = require_text(self.json_body(), "endpoint", maximum=4096)
        with database() as conn:
            conn.execute(
                "DELETE FROM push_subscriptions WHERE endpoint=? AND user_id=?",
                (endpoint, user_id),
            )
        self.respond(status=204)

    def incoming_requests(self, user_id: str) -> None:
        with database() as conn:
            rows = many(
                conn,
                """SELECT f.id friendship_id, u.id user_id, u.username, u.display_name
                   FROM friendships f JOIN users u ON u.id=f.requester_id
                   WHERE f.addressee_id=? AND f.status='PENDING'
                   ORDER BY f.created_at DESC""",
                (user_id,),
            )
        self.respond(rows)

    def get_friends(self, user_id: str) -> None:
        with database() as conn:
            rows = many(
                conn,
                """SELECT u.id,u.username,u.display_name displayName,
                          (u.avatar_url IS NOT NULL) hasAvatar
                   FROM friendships f
                   JOIN users u ON u.id=CASE WHEN f.requester_id=? THEN f.addressee_id ELSE f.requester_id END
                   WHERE (f.requester_id=? OR f.addressee_id=?) AND f.status='ACCEPTED'
                   ORDER BY u.display_name""",
                (user_id, user_id, user_id),
            )
        self.respond(rows)

    def search_drinks(self, user_id: str, query: dict[str, str]) -> None:
        term = query.get("q", "").strip()
        category = query.get("category", "").upper() or None
        if not term:
            return self.respond([])
        with database() as conn:
            friends = friend_ids(conn, user_id)
            params: list[Any] = [f"%{term}%"]
            category_clause = ""
            if category:
                category_clause = " AND d.category=?"
                params.append(category)
            sponsored = many(
                conn,
                """SELECT sp.id placementId,d.id,d.name,d.brand,d.category,d.region,
                          d.avg_rating avgRating,d.ratings_count ratingsCount,b.name sponsorName
                   FROM sponsored_placements sp JOIN drinks d ON d.id=sp.drink_id
                   JOIN businesses b ON b.id=sp.business_id
                   WHERE d.name LIKE ? COLLATE NOCASE
                     AND datetime('now') BETWEEN datetime(sp.starts_at) AND datetime(sp.ends_at)
                   GROUP BY d.id ORDER BY sp.created_at DESC LIMIT 3""",
                (f"%{term}%",),
            )
            if sponsored:
                conn.executemany(
                    "UPDATE sponsored_placements SET impressions=impressions+1 WHERE id=?",
                    [(row["placementId"],) for row in sponsored],
                )
            organic = many(
                conn,
                f"""SELECT d.id,d.name,d.brand,d.category,d.region,d.avg_rating avgRating,
                           d.ratings_count ratingsCount
                    FROM drinks d WHERE d.name LIKE ? COLLATE NOCASE {category_clause}
                    ORDER BY d.ratings_count DESC,d.name LIMIT 20""",
                tuple(params),
            )
            sponsored_ids = {row["id"] for row in sponsored}
            drinks = []
            for row in sponsored:
                row.pop("placementId", None)
                row["sponsored"] = True
                drinks.append(row)
            drinks.extend(row for row in organic if row["id"] not in sponsored_ids)
            drinks = drinks[:20]
            ratings: dict[str, list[dict[str, Any]]] = {}
            if friends and drinks:
                drink_ids = [row["id"] for row in drinks]
                sql = f"""SELECT c.drink_id drinkId,u.display_name displayName,c.rating
                          FROM check_ins c JOIN users u ON u.id=c.user_id
                          WHERE c.drink_id IN ({placeholders(drink_ids)})
                            AND c.user_id IN ({placeholders(friends)})
                            AND c.status='RATED'
                            AND c.visibility IN ('PUBLIC','FRIENDS')
                            AND c.rating IS NOT NULL
                          ORDER BY c.created_at DESC"""
                for row in many(conn, sql, tuple(drink_ids + friends)):
                    ratings.setdefault(row.pop("drinkId"), []).append(row)
            for drink in drinks:
                friend_ratings = ratings.get(drink["id"], [])
                drink["friendsAvgRating"] = (
                    sum(row["rating"] for row in friend_ratings) / len(friend_ratings)
                    if friend_ratings
                    else None
                )
                drink["friendsWhoRated"] = friend_ratings
        self.respond(drinks)

    def get_drink(self, user_id: str, drink_id: str) -> None:
        with database() as conn:
            drink = one(
                conn,
                """SELECT id,name,brand,category,region,avg_rating avgRating,
                          ratings_count ratingsCount,barcode,label_image_url labelImageUrl
                   FROM drinks WHERE id=?""",
                (drink_id,),
            )
            if not drink:
                raise APIError(404, "Drink not found")
            friends = friend_ids(conn, user_id)
            friend_access = ""
            params: list[Any] = [drink_id, user_id]
            if friends:
                friend_access = (
                    f" OR (c.user_id IN ({placeholders(friends)}) "
                    "AND c.visibility IN ('PUBLIC','FRIENDS'))"
                )
                params.extend(friends)
            rated = many(
                conn,
                f"""SELECT u.display_name displayName,c.rating,c.note,c.created_at createdAt
                    FROM check_ins c JOIN users u ON u.id=c.user_id
                    WHERE c.drink_id=? AND c.status='RATED' AND c.rating IS NOT NULL
                      AND (c.user_id=?{friend_access})
                    ORDER BY c.created_at DESC""",
                tuple(params),
            )
            drink["friendsWhoRated"] = rated
        self.respond(drink)

    def create_drink(self, user_id: str) -> None:
        body = self.json_body()
        name = require_text(body, "name")
        category = str(body.get("category", "")).upper()
        if category not in DRINK_CATEGORIES:
            raise APIError(400, "Invalid input")
        brand = optional_text(body, "brand")
        region = optional_text(body, "region")
        barcode = optional_text(body, "barcode")
        with database() as conn:
            existing = one(
                conn,
                "SELECT id FROM drinks WHERE name=? AND brand IS ?",
                (name, brand),
            )
            if existing:
                return self.respond({"id": existing["id"], "reused": True})
            drink_id = new_id("drk")
            conn.execute(
                """INSERT INTO drinks(id,name,brand,category,region,barcode,created_by_id)
                   VALUES(?,?,?,?,?,?,?)""",
                (drink_id, name, brand, category, region, barcode, user_id),
            )
        self.respond({"id": drink_id, "reused": False}, 201)

    def barcode(self, user_id: str, code: str) -> None:
        del user_id
        with database() as conn:
            drink = one(
                conn,
                """SELECT id,name,brand,category,avg_rating avgRating,ratings_count ratingsCount
                   FROM drinks WHERE barcode=?""",
                (code,),
            )
        if not drink:
            raise APIError(404, "No catalog match for that barcode yet", matched=False)
        self.respond({"matched": True, "drink": drink})

    def create_checkin(self, user_id: str) -> None:
        body = self.json_body()
        drink_id = require_text(body, "drinkId")
        business_id = optional_text(body, "businessId")
        photo_url = optional_text(body, "photoUrl")
        note = optional_text(body, "note", 500)
        visibility = body.get("visibility", "FRIENDS")
        rating = body.get("rating")
        if rating is not None and (not isinstance(rating, (int, float)) or not 1 <= rating <= 5):
            raise APIError(400, "Invalid input")
        if visibility not in VISIBILITIES:
            raise APIError(400, "Invalid input")
        if rating is None and not photo_url:
            raise APIError(400, "Provide a rating, a photo, or both")
        with database() as conn:
            if not one(conn, "SELECT id FROM drinks WHERE id=?", (drink_id,)):
                raise APIError(404, "Drink not found")
            if business_id and not one(conn, "SELECT id FROM businesses WHERE id=?", (business_id,)):
                raise APIError(404, "Business not found")
            checkin_id = new_id("chk")
            status = "RATED" if rating is not None else "PENDING_RATING"
            conn.execute(
                """INSERT INTO check_ins
                   (id,user_id,drink_id,business_id,photo_url,rating,note,status,visibility,rated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    checkin_id,
                    user_id,
                    drink_id,
                    business_id,
                    photo_url,
                    rating,
                    note,
                    status,
                    visibility,
                    utc_now() if rating is not None else None,
                ),
            )
            if rating is not None:
                recompute_drink(conn, drink_id)
        self.respond({"id": checkin_id, "status": status}, 201)

    def pending_checkins(self, user_id: str) -> None:
        with database() as conn:
            rows = many(
                conn,
                """SELECT c.id,c.photo_url photoUrl,c.note,c.created_at createdAt,
                          d.id drinkId,d.name drinkName,d.category
                   FROM check_ins c JOIN drinks d ON d.id=c.drink_id
                   WHERE c.user_id=? AND c.status='PENDING_RATING' ORDER BY c.created_at""",
                (user_id,),
            )
        self.respond(rows)

    def rate_checkin(self, user_id: str, checkin_id: str) -> None:
        body = self.json_body()
        rating = body.get("rating")
        note = optional_text(body, "note", 500)
        if not isinstance(rating, (int, float)) or not 1 <= rating <= 5:
            raise APIError(400, "rating (1-5) required")
        with database() as conn:
            checkin = one(
                conn,
                "SELECT * FROM check_ins WHERE id=? AND user_id=?",
                (checkin_id, user_id),
            )
            if not checkin:
                raise APIError(404, "Checkin not found")
            conn.execute(
                """UPDATE check_ins SET rating=?,note=COALESCE(?,note),status='RATED',rated_at=?
                   WHERE id=?""",
                (rating, note, utc_now(), checkin_id),
            )
            recompute_drink(conn, checkin["drink_id"])
        self.respond({"id": checkin_id, "status": "RATED", "rating": rating})

    def get_checkin(self, user_id: str, checkin_id: str) -> None:
        with database() as conn:
            require_checkin_access(conn, user_id, checkin_id)
            row = one(
                conn,
                """SELECT c.id,c.user_id userId,c.photo_url photoUrl,c.rating,c.note,c.status,c.visibility,
                          c.created_at createdAt,u.display_name displayName,u.username,
                          u.avatar_url avatarUrl,
                          d.id drinkId,d.name drinkName,d.category
                   FROM check_ins c JOIN users u ON u.id=c.user_id
                   JOIN drinks d ON d.id=c.drink_id WHERE c.id=?""",
                (checkin_id,),
            )
        if not row:
            raise APIError(404, "Checkin not found")
        self.respond(row)

    def checkin_photo(self, user_id: str, checkin_id: str) -> None:
        with database() as conn:
            require_checkin_access(conn, user_id, checkin_id)
            checkin = one(conn, "SELECT photo_url FROM check_ins WHERE id=?", (checkin_id,))
        self.respond_image(checkin.get("photo_url") if checkin else None)

    def update_checkin(self, user_id: str, checkin_id: str) -> None:
        body = self.json_body()
        if not any(key in body for key in ("rating", "note", "visibility")):
            raise APIError(400, "Nothing to update")
        rating = body.get("rating")
        if "rating" in body and (
            not isinstance(rating, (int, float)) or isinstance(rating, bool) or not 1 <= rating <= 5
        ):
            raise APIError(400, "rating (1-5) required")
        note = optional_text(body, "note", 500) if "note" in body else None
        visibility = body.get("visibility")
        if "visibility" in body and visibility not in VISIBILITIES:
            raise APIError(400, "Invalid visibility")
        with database() as conn:
            checkin = one(
                conn,
                "SELECT * FROM check_ins WHERE id=? AND user_id=?",
                (checkin_id, user_id),
            )
            if not checkin:
                raise APIError(404, "Checkin not found")
            next_rating = rating if "rating" in body else checkin["rating"]
            conn.execute(
                """UPDATE check_ins SET rating=?,note=?,visibility=?,status='RATED',
                          rated_at=COALESCE(rated_at,?) WHERE id=?""",
                (
                    next_rating,
                    note if "note" in body else checkin["note"],
                    visibility if "visibility" in body else checkin["visibility"],
                    utc_now(),
                    checkin_id,
                ),
            )
            recompute_drink(conn, checkin["drink_id"])
        self.respond(
            {
                "id": checkin_id,
                "rating": next_rating,
                "note": note if "note" in body else checkin["note"],
                "visibility": visibility if "visibility" in body else checkin["visibility"],
            }
        )

    def delete_checkin(self, user_id: str, checkin_id: str) -> None:
        with database() as conn:
            checkin = one(
                conn,
                "SELECT drink_id FROM check_ins WHERE id=? AND user_id=?",
                (checkin_id, user_id),
            )
            if not checkin:
                raise APIError(404, "Checkin not found")
            conn.execute("DELETE FROM check_ins WHERE id=?", (checkin_id,))
            recompute_drink(conn, checkin["drink_id"])
        self.respond(status=204)

    def social(self, user_id: str, checkin_id: str, kind: str) -> None:
        with database() as conn:
            require_checkin_access(conn, user_id, checkin_id)
            if kind == "reactions":
                if self.command == "GET":
                    return self.respond(
                        many(
                            conn,
                            """SELECT r.emoji,u.display_name displayName FROM reactions r
                               JOIN users u ON u.id=r.user_id WHERE r.check_in_id=?
                               ORDER BY r.created_at""",
                            (checkin_id,),
                        )
                    )
                if self.command == "DELETE":
                    conn.execute(
                        "DELETE FROM reactions WHERE check_in_id=? AND user_id=?",
                        (checkin_id, user_id),
                    )
                    conn.execute(
                        """DELETE FROM notifications
                           WHERE type='REACTION' AND check_in_id=? AND actor_id=?""",
                        (checkin_id, user_id),
                    )
                    return self.respond(status=204)
                if self.command == "POST":
                    emoji = require_text(self.json_body(), "emoji", maximum=8)
                    checkin = one(
                        conn,
                        "SELECT user_id FROM check_ins WHERE id=?",
                        (checkin_id,),
                    )
                    conn.execute(
                        """INSERT INTO reactions(id,check_in_id,user_id,emoji) VALUES(?,?,?,?)
                           ON CONFLICT(check_in_id,user_id)
                           DO UPDATE SET emoji=excluded.emoji,created_at=CURRENT_TIMESTAMP""",
                        (new_id("rxn"), checkin_id, user_id, emoji),
                    )
                    add_notification(
                        conn,
                        checkin["user_id"],
                        user_id,
                        "REACTION",
                        checkin_id=checkin_id,
                    )
                    return self.respond({"checkInId": checkin_id, "emoji": emoji}, 201)
            if kind == "comments":
                if self.command == "GET":
                    return self.respond(
                        many(
                            conn,
                            """SELECT c.id,c.body,c.created_at createdAt,u.display_name displayName
                               FROM comments c JOIN users u ON u.id=c.user_id
                               WHERE c.check_in_id=? ORDER BY c.created_at""",
                            (checkin_id,),
                        )
                    )
                if self.command == "POST":
                    text = require_text(self.json_body(), "body", maximum=500)
                    comment_id = new_id("cmt")
                    checkin = one(
                        conn,
                        "SELECT user_id FROM check_ins WHERE id=?",
                        (checkin_id,),
                    )
                    conn.execute(
                        "INSERT INTO comments(id,check_in_id,user_id,body) VALUES(?,?,?,?)",
                        (comment_id, checkin_id, user_id, text),
                    )
                    add_notification(
                        conn,
                        checkin["user_id"],
                        user_id,
                        "COMMENT",
                        checkin_id=checkin_id,
                    )
                    return self.respond({"id": comment_id}, 201)
        raise APIError(404, "Not found")

    def start_conversation(self, user_id: str) -> None:
        username = require_text(self.json_body(), "username")
        with database() as conn:
            target = one(conn, "SELECT id FROM users WHERE username=?", (username,))
            if not target:
                raise APIError(404, "No user with that username")
            if target["id"] == user_id:
                raise APIError(400, "Can't start a conversation with yourself")
            if users_blocked(conn, user_id, target["id"]):
                raise APIError(404, "No user with that username")
            user_a, user_b = sorted((user_id, target["id"]))
            existing = one(
                conn,
                "SELECT id FROM conversations WHERE user_a_id=? AND user_b_id=?",
                (user_a, user_b),
            )
            if existing:
                return self.respond({"id": existing["id"]})
            conversation_id = new_id("cnv")
            conn.execute(
                "INSERT INTO conversations(id,user_a_id,user_b_id) VALUES(?,?,?)",
                (conversation_id, user_a, user_b),
            )
        self.respond({"id": conversation_id}, 201)

    def get_conversations(self, user_id: str) -> None:
        with database() as conn:
            rows = many(
                conn,
                """SELECT c.id,other.id otherUserId,other.display_name otherDisplayName,
                          other.username otherUsername,
                          (SELECT body FROM messages WHERE conversation_id=c.id
                           ORDER BY created_at DESC LIMIT 1) lastMessage,
                          (SELECT created_at FROM messages WHERE conversation_id=c.id
                           ORDER BY created_at DESC LIMIT 1) lastMessageAt
                   FROM conversations c
                   JOIN users other ON other.id=CASE WHEN c.user_a_id=? THEN c.user_b_id ELSE c.user_a_id END
                   WHERE c.user_a_id=? OR c.user_b_id=?
                   ORDER BY lastMessageAt DESC""",
                (user_id, user_id, user_id),
            )
        self.respond(rows)

    def conversation_messages(self, user_id: str, conversation_id: str) -> None:
        with database() as conn:
            conversation = one(
                conn,
                """SELECT * FROM conversations WHERE id=?
                   AND (user_a_id=? OR user_b_id=?)""",
                (conversation_id, user_id, user_id),
            )
            if not conversation:
                raise APIError(404, "Conversation not found")
            other_user_id = (
                conversation["user_b_id"]
                if conversation["user_a_id"] == user_id
                else conversation["user_a_id"]
            )
            if users_blocked(conn, user_id, other_user_id):
                raise APIError(404, "Conversation not found")
            if self.command == "GET":
                return self.respond(
                    many(
                        conn,
                        """SELECT id,sender_id senderId,body,created_at createdAt,read_at readAt
                           FROM messages WHERE conversation_id=? ORDER BY created_at""",
                        (conversation_id,),
                    )
                )
            if self.command == "POST":
                body = require_text(self.json_body(), "body", maximum=2000)
                message_id = new_id("msg")
                conn.execute(
                    "INSERT INTO messages(id,conversation_id,sender_id,body) VALUES(?,?,?,?)",
                    (message_id, conversation_id, user_id, body),
                )
                return self.respond({"id": message_id}, 201)
        raise APIError(404, "Not found")

    def feed(self, user_id: str, query: dict[str, str]) -> None:
        paginated = query.get("page") == "1"
        try:
            default_limit = "10" if paginated else "30"
            limit = min(max(int(query.get("limit", default_limit)), 1), 30)
            offset = (
                min(max(int(query.get("offset", "0")), 0), 10_000)
                if paginated
                else 0
            )
        except ValueError:
            limit, offset = (10, 0) if paginated else (30, 0)
        if paginated:
            with database() as conn:
                page = home_feed_page(conn, user_id, limit, offset)
            return self.respond(page)
        with database() as conn:
            circle = [
                candidate
                for candidate in [user_id, *friend_ids(conn, user_id)]
                if candidate == user_id or not users_blocked(conn, user_id, candidate)
            ]
            photo_column = "c.photo_url photoUrl"
            avatar_column = "u.avatar_url avatarUrl"
            rows = many(
                conn,
                f"""SELECT c.id,c.user_id userId,c.rating,c.note,{photo_column},c.status,
                           c.visibility,c.created_at createdAt,u.display_name displayName,u.username,
                           {avatar_column},
                           d.id drinkId,d.name drinkName,d.category,
                           (SELECT COUNT(*) FROM reactions WHERE check_in_id=c.id) reactionCount,
                           (SELECT COUNT(*) FROM comments WHERE check_in_id=c.id) commentCount,
                           EXISTS(SELECT 1 FROM reactions mine
                                  WHERE mine.check_in_id=c.id AND mine.user_id=?) likedByMe
                    FROM check_ins c JOIN users u ON u.id=c.user_id
                    JOIN drinks d ON d.id=c.drink_id
                    WHERE c.user_id IN ({placeholders(circle)})
                      AND c.visibility!='PRIVATE' AND c.status='RATED'
                    ORDER BY c.created_at DESC,c.id DESC LIMIT ? OFFSET ?""",
                tuple([user_id] + circle + [limit, offset]),
            )
        self.respond(rows)

    def leaderboard(self, user_id: str) -> None:
        with database() as conn:
            rows = leaderboard_data(conn, user_id)
        self.respond(rows)

    def create_business(self, user_id: str) -> None:
        body = self.json_body()
        name = require_text(body, "name")
        category = str(body.get("category", "")).upper()
        if category not in BUSINESS_CATEGORIES:
            raise APIError(400, "Invalid input")
        address = optional_text(body, "address")
        latitude, longitude = body.get("latitude"), body.get("longitude")
        if latitude is not None and not isinstance(latitude, (int, float)):
            raise APIError(400, "Invalid latitude")
        if longitude is not None and not isinstance(longitude, (int, float)):
            raise APIError(400, "Invalid longitude")
        business_id = new_id("biz")
        with database() as conn:
            conn.execute(
                """INSERT INTO businesses
                   (id,name,category,address,latitude,longitude,claimed_by_id)
                   VALUES(?,?,?,?,?,?,?)""",
                (business_id, name, category, address, latitude, longitude, user_id),
            )
            conn.execute(
                """INSERT INTO business_members(id,business_id,user_id,role)
                   VALUES(?,?,?,'OWNER')""",
                (new_id("bmb"), business_id, user_id),
            )
        self.respond({"id": business_id, "tier": "FREE"}, 201)

    def search_businesses(self, user_id: str, query: dict[str, str]) -> None:
        del user_id
        term = query.get("q", "").strip()
        if not term:
            return self.respond([])
        with database() as conn:
            rows = many(
                conn,
                """SELECT id,name,category,address,tier FROM businesses
                   WHERE name LIKE ? COLLATE NOCASE
                   ORDER BY CASE tier WHEN 'PRO' THEN 0 WHEN 'BASIC' THEN 1 ELSE 2 END,name
                   LIMIT 20""",
                (f"%{term}%",),
            )
        self.respond(rows)

    def business_route(self, user_id: str, business_id: str, action: str | None) -> None:
        with database() as conn:
            business = one(conn, "SELECT * FROM businesses WHERE id=?", (business_id,))
            if not business:
                raise APIError(404, "Business not found")
            if action is None and self.command == "GET":
                menu = many(
                    conn,
                    """SELECT m.id,m.price_cents priceCents,m.currency,d.id drinkId,
                              d.name drinkName,d.category,d.avg_rating avgRating
                       FROM menu_items m JOIN drinks d ON d.id=m.drink_id
                       WHERE m.business_id=? AND m.is_active=1 ORDER BY d.name""",
                    (business_id,),
                )
                return self.respond(
                    {
                        "id": business["id"],
                        "name": business["name"],
                        "category": business["category"],
                        "address": business["address"],
                        "latitude": business["latitude"],
                        "longitude": business["longitude"],
                        "tier": business["tier"],
                        "menu": menu,
                    }
                )
            member = membership(conn, business_id, user_id)
            if action == "members" and self.command == "POST":
                if member["role"] != "OWNER":
                    raise APIError(403, "Only an owner can add members")
                body = self.json_body()
                username = require_text(body, "username")
                role = body.get("role", "MANAGER")
                if role not in {"OWNER", "MANAGER"}:
                    raise APIError(400, "Invalid role")
                target = one(conn, "SELECT id FROM users WHERE username=?", (username,))
                if not target:
                    raise APIError(404, "No user with that username")
                conn.execute(
                    """INSERT INTO business_members(id,business_id,user_id,role) VALUES(?,?,?,?)
                       ON CONFLICT(business_id,user_id) DO UPDATE SET role=excluded.role""",
                    (new_id("bmb"), business_id, target["id"], role),
                )
                return self.respond({"ok": True}, 201)
            if action == "tier" and self.command == "PATCH":
                if member["role"] != "OWNER":
                    raise APIError(403, "Only an owner can change billing")
                tier = self.json_body().get("tier")
                if tier not in TIERS:
                    raise APIError(400, "tier must be FREE, BASIC, or PRO")
                conn.execute("UPDATE businesses SET tier=? WHERE id=?", (tier, business_id))
                return self.respond({"id": business_id, "tier": tier})
            if action == "menu" and self.command == "POST":
                if business["tier"] == "FREE":
                    raise APIError(402, "Menu publishing requires the BASIC or PRO tier")
                body = self.json_body()
                drink_id = require_text(body, "drinkId")
                price = body.get("priceCents")
                currency = body.get("currency", "USD")
                if price is not None and (not isinstance(price, int) or price <= 0):
                    raise APIError(400, "Invalid priceCents")
                if not isinstance(currency, str) or len(currency) != 3:
                    raise APIError(400, "Invalid currency")
                if not one(conn, "SELECT id FROM drinks WHERE id=?", (drink_id,)):
                    raise APIError(404, "Drink not found")
                conn.execute(
                    """INSERT INTO menu_items(id,business_id,drink_id,price_cents,currency)
                       VALUES(?,?,?,?,?)
                       ON CONFLICT(business_id,drink_id)
                       DO UPDATE SET price_cents=excluded.price_cents,
                                     currency=excluded.currency,is_active=1""",
                    (new_id("mnu"), business_id, drink_id, price, currency.upper()),
                )
                return self.respond({"ok": True}, 201)
            if action == "analytics" and self.command == "GET":
                totals = one(
                    conn,
                    """SELECT COUNT(*) checkInCount,AVG(rating) avgRating,
                              COUNT(DISTINCT user_id) uniqueDrinkers
                       FROM check_ins WHERE business_id=? AND status='RATED'""",
                    (business_id,),
                )
                top = many(
                    conn,
                    """SELECT d.id,d.name,COUNT(c.id) checkInCount,AVG(c.rating) avgRatingHere
                       FROM check_ins c JOIN drinks d ON d.id=c.drink_id
                       WHERE c.business_id=? AND c.status='RATED'
                       GROUP BY d.id,d.name ORDER BY checkInCount DESC LIMIT 10""",
                    (business_id,),
                )
                return self.respond({**totals, "topDrinks": top})
            if action == "sponsor" and self.command == "POST":
                if business["tier"] != "PRO":
                    raise APIError(402, "Sponsored placements require the PRO tier")
                body = self.json_body()
                drink_id = require_text(body, "drinkId")
                days = body.get("days", 30)
                if not isinstance(days, int) or not 1 <= days <= 90:
                    raise APIError(400, "days must be between 1 and 90")
                if not one(conn, "SELECT id FROM drinks WHERE id=?", (drink_id,)):
                    raise APIError(404, "Drink not found")
                placement_id = new_id("spo")
                ends_at = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
                conn.execute(
                    """INSERT INTO sponsored_placements(id,business_id,drink_id,ends_at)
                       VALUES(?,?,?,?)""",
                    (placement_id, business_id, drink_id, ends_at),
                )
                return self.respond({"id": placement_id}, 201)
        raise APIError(404, "Not found")


def run(host: str | None = None, port: int = PORT) -> None:
    host = host or os.environ.get("HOST", "0.0.0.0")
    init_db()
    create_backup()
    threading.Thread(target=backup_worker, daemon=True).start()
    server = ThreadingHTTPServer((host, port), SipsterHandler)
    print(f"Sipster API listening on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()


if __name__ == "__main__":
    run()
