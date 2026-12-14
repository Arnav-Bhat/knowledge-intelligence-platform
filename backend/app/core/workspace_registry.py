"""SQLite-backed workspace registry with hashed token storage and revocation."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from app.core.config import settings
from app.services.intelligence.history_sources import redact_archived_sources

BROWSER_COOKIE = "kip_browser_session"
BROWSER_SESSION_TTL = 30 * 24 * 60 * 60
_WORKSPACE_ID_REGEX = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def hash_token(token: str) -> str:
    """Compute deterministic SHA-256 hex digest of access token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class WorkspaceRegistry:
    """Thread-safe persistent registry managing tenant workspaces and credentials."""

    def __init__(self, db_path: str | None = None) -> None:
        self._db_path = db_path or settings.workspace_db_path
        self._lock = threading.Lock()
        self._ensure_storage()

    @contextmanager
    def _get_connection(self):
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _ensure_storage(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self._db_path)), exist_ok=True)
        with self._lock, self._get_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workspaces (
                    workspace_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    token_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    revoked_at TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_workspaces_active
                ON workspaces (workspace_id, is_active)
                """
            )

            conn.executescript("""
                CREATE TABLE IF NOT EXISTS browser_grants (
                    session_hash TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    PRIMARY KEY (session_hash, workspace_id),
                    FOREIGN KEY (workspace_id) REFERENCES workspaces(workspace_id)
                );
                CREATE TABLE IF NOT EXISTS recovery_tokens (
                    token_hash TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (workspace_id) REFERENCES workspaces(workspace_id)
                );
                CREATE TABLE IF NOT EXISTS workspace_history (
                    workspace_id TEXT NOT NULL, entry_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    updated_at TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY (workspace_id, entry_id)
                );
                CREATE TABLE IF NOT EXISTS conversations (
                    workspace_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL, payload TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    PRIMARY KEY (workspace_id, conversation_id)
                );
                CREATE INDEX IF NOT EXISTS idx_conversations_recent
                    ON conversations (workspace_id, updated_at DESC);
                CREATE TABLE IF NOT EXISTS demo_workspaces (
                    workspace_id TEXT PRIMARY KEY REFERENCES workspaces(workspace_id)
                        ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS demo_limits (
                    scope TEXT NOT NULL, expires_at INTEGER NOT NULL,
                    used INTEGER NOT NULL,
                    PRIMARY KEY(scope, expires_at)
                );
                UPDATE workspaces SET name = 'My workspace'
                WHERE name = 'Free Demo' AND workspace_id IN (
                    SELECT workspace_id FROM demo_workspaces
                );
            """)

    def conversation_connection(self):
        """Open a transactional connection to the workspace-owned conversation table."""
        return self._get_connection()

    def browser_workspaces(self, session_token: str | None) -> list[dict[str, Any]]:
        if not session_token:
            return []
        with self._lock, self._get_connection() as conn:
            rows = conn.execute(
                """SELECT w.workspace_id, w.name, w.created_at,
                          w.revoked_at, w.is_active, d.expires_at AS demo_expires_at
                   FROM browser_grants g JOIN workspaces w USING (workspace_id)
                   LEFT JOIN demo_workspaces d USING (workspace_id)
                   WHERE g.session_hash = ? AND g.expires_at > ? AND w.is_active
                     AND (d.expires_at IS NULL OR d.expires_at > ?)
                   ORDER BY w.name, w.workspace_id""",
                (hash_token(session_token), int(time.time()), int(time.time())),
            ).fetchall()
        return [dict(row) for row in rows]

    def grant_browser(self, workspace_id: str, prior_session: str | None) -> str:
        now = int(time.time())
        active = self.browser_workspaces(prior_session)
        token = prior_session if prior_session and active else secrets.token_urlsafe(48)
        token_hash = hash_token(token)
        with self._lock, self._get_connection() as conn:
            conn.execute("DELETE FROM browser_grants WHERE expires_at <= ?", (now,))
            conn.execute(
                """INSERT INTO browser_grants VALUES (?, ?, ?)
                   ON CONFLICT (session_hash, workspace_id) DO UPDATE
                   SET expires_at = excluded.expires_at""",
                (token_hash, workspace_id, now + BROWSER_SESSION_TTL),
            )
            conn.execute(
                """DELETE FROM browser_grants
                   WHERE session_hash = ? AND workspace_id IN (
                       SELECT workspace_id FROM browser_grants WHERE session_hash = ?
                       ORDER BY expires_at DESC, rowid DESC LIMIT -1 OFFSET 30
                   )""",
                (token_hash, token_hash),
            )
        return token

    def disconnect_browser(self, workspace_id: str, session_token: str | None) -> None:
        if session_token:
            with self._lock, self._get_connection() as conn:
                conn.execute(
                    "DELETE FROM browser_grants "
                    "WHERE session_hash = ? AND workspace_id = ?",
                    (hash_token(session_token), workspace_id),
                )

    def create_recovery_token(self, workspace_id: str) -> str:
        token = f"kip_sec_{secrets.token_urlsafe(32)}"
        with self._lock, self._get_connection() as conn:
            conn.execute(
                "INSERT INTO recovery_tokens VALUES (?, ?, ?)",
                (hash_token(token), workspace_id, datetime.now(UTC).isoformat()),
            )
            conn.execute(
                """DELETE FROM recovery_tokens WHERE token_hash IN (
                    SELECT token_hash FROM recovery_tokens WHERE workspace_id = ?
                    ORDER BY created_at DESC LIMIT -1 OFFSET 10)""",
                (workspace_id,),
            )
        return token

    def save_history(
        self, workspace_id: str, entry_id: str, kind: str, payload: dict
    ) -> None:
        with self._lock, self._get_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            redact_archived_sources(conn, workspace_id, payload)
            conn.execute(
                """INSERT INTO workspace_history VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (workspace_id, entry_id) DO UPDATE SET
                   kind = excluded.kind, updated_at = excluded.updated_at,
                   payload = excluded.payload""",
                (
                    workspace_id,
                    entry_id,
                    kind,
                    datetime.now(UTC).isoformat(),
                    json.dumps(payload),
                ),
            )
            conn.execute(
                """DELETE FROM workspace_history
                   WHERE workspace_id = ? AND kind = ? AND entry_id IN (
                      SELECT entry_id FROM workspace_history
                      WHERE workspace_id = ? AND kind = ?
                      ORDER BY updated_at DESC LIMIT -1 OFFSET 30
                   )""",
                (workspace_id, kind, workspace_id, kind),
            )

    def list_history(self, workspace_id: str, kind: str) -> list[dict[str, Any]]:
        with self._lock, self._get_connection() as conn:
            rows = conn.execute(
                """SELECT entry_id, updated_at, payload FROM workspace_history
                   WHERE workspace_id = ? AND kind = ? ORDER BY updated_at DESC""",
                (workspace_id, kind),
            ).fetchall()
        return [
            {
                "entry_id": row["entry_id"],
                "updated_at": row["updated_at"],
                "payload": json.loads(row["payload"]),
            }
            for row in rows
        ]

    def create_workspace(
        self,
        name: str,
        workspace_id: str | None = None,
        *,
        demo_expires_at: int | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Provision a new workspace, generate a secret token, and persist hashed token.

        Returns (metadata_dict, secret_token). The raw secret token is returned
        only once and never stored in plaintext.
        """
        clean_name = name.strip() if name else "Unnamed Workspace"
        if not clean_name:
            clean_name = "Unnamed Workspace"

        if workspace_id is not None and workspace_id.strip():
            candidate_id = workspace_id.strip()
            if not _WORKSPACE_ID_REGEX.match(candidate_id):
                raise ValueError(
                    "Invalid workspace_id format. Must be 8-128 chars [A-Za-z0-9_-]."
                )
        else:
            prefix = "demo" if demo_expires_at is not None else "ws"
            candidate_id = f"{prefix}_{secrets.token_hex(12)}"

        secret_token = f"kip_sec_{secrets.token_urlsafe(32)}"
        token_digest = hash_token(secret_token)
        now_iso = datetime.now(UTC).isoformat()

        with self._lock, self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT workspace_id FROM workspaces WHERE workspace_id = ?",
                (candidate_id,),
            )
            if cursor.fetchone():
                raise ValueError(f"Workspace '{candidate_id}' already exists.")

            conn.execute(
                """
                INSERT INTO workspaces
                    (workspace_id, name, token_hash, created_at, revoked_at, is_active)
                VALUES (?, ?, ?, ?, NULL, 1)
                """,
                (candidate_id, clean_name, token_digest, now_iso),
            )
            if demo_expires_at is not None:
                conn.execute(
                    "INSERT INTO demo_workspaces VALUES (?, ?)",
                    (candidate_id, demo_expires_at),
                )

        metadata = {
            "workspace_id": candidate_id,
            "name": clean_name,
            "created_at": now_iso,
            "is_active": True,
        }
        return metadata, secret_token

    def demo_expiry(self, workspace_id: str) -> int | None:
        if not workspace_id.startswith("demo_"):
            return None
        with self._get_connection() as db:
            row = db.execute(
                "SELECT expires_at FROM demo_workspaces WHERE workspace_id=?",
                (workspace_id,),
            ).fetchone()
        return row["expires_at"] if row else None

    def renew_demo(self, workspace_id: str, lease_seconds: int) -> int | None:
        now = int(time.time())
        with self._get_connection() as db:
            row = db.execute(
                """UPDATE demo_workspaces SET expires_at=MAX(expires_at, ?)
                   WHERE workspace_id=? AND expires_at > ? RETURNING expires_at""",
                (now + lease_seconds, workspace_id, now),
            ).fetchone()
        return row["expires_at"] if row else None

    def verify_token(self, workspace_id: str, token: str | None) -> bool:
        """Verify that token matches the stored token hash for an active workspace."""
        if not workspace_id or not token:
            return False

        with self._lock, self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT token_hash, is_active
                FROM workspaces
                WHERE workspace_id = ?
                """,
                (workspace_id.strip(),),
            )

            row = cursor.fetchone()

            if not row or not row["is_active"]:
                return False
            presented_hash = hash_token(token.strip())
            if hmac.compare_digest(row["token_hash"], presented_hash):
                return True
            return (
                conn.execute(
                    "SELECT 1 FROM recovery_tokens "
                    "WHERE workspace_id = ? AND token_hash = ?",
                    (workspace_id.strip(), presented_hash),
                ).fetchone()
                is not None
            )

    def revoke_workspace(self, workspace_id: str) -> bool:
        """Revoke a workspace's credentials and deactivate access.

        Returns True if revoked, False if workspace does not exist.
        """
        now_iso = datetime.now(UTC).isoformat()
        with self._lock, self._get_connection() as conn:
            cursor = conn.execute(
                """
                UPDATE workspaces
                SET is_active = 0, revoked_at = ?
                WHERE workspace_id = ? AND is_active = 1
                """,
                (now_iso, workspace_id.strip()),
            )
            return cursor.rowcount > 0

    def rename_workspace(self, workspace_id: str, name: str) -> dict[str, Any] | None:
        with self._lock, self._get_connection() as conn:
            renamed = conn.execute(
                "UPDATE workspaces SET name=? WHERE workspace_id=? AND is_active=1",
                (name, workspace_id),
            ).rowcount
        return self.get_workspace(workspace_id) if renamed else None

    def get_workspace(self, workspace_id: str) -> dict[str, Any] | None:
        """Retrieve workspace record metadata (without token hash)."""
        with self._lock, self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT workspace_id, name, created_at, revoked_at, is_active
                FROM workspaces
                WHERE workspace_id = ?
                """,
                (workspace_id.strip(),),
            )
            row = cursor.fetchone()

        if not row:
            return None

        return {
            "workspace_id": row["workspace_id"],
            "name": row["name"],
            "created_at": row["created_at"],
            "revoked_at": row["revoked_at"],
            "is_active": bool(row["is_active"]),
        }

    def list_workspaces(self) -> list[dict[str, Any]]:
        """List all registered workspaces."""
        with self._lock, self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT workspace_id, name, created_at, revoked_at, is_active
                FROM workspaces
                ORDER BY created_at DESC
                """
            )
            rows = cursor.fetchall()

        return [
            {
                "workspace_id": r["workspace_id"],
                "name": r["name"],
                "created_at": r["created_at"],
                "revoked_at": r["revoked_at"],
                "is_active": bool(r["is_active"]),
            }
            for r in rows
        ]


_default_registry: WorkspaceRegistry | None = None


def get_workspace_registry() -> WorkspaceRegistry:
    """Return singleton workspace registry."""
    global _default_registry  # noqa: PLW0603
    if _default_registry is None:
        _default_registry = WorkspaceRegistry()
    return _default_registry
