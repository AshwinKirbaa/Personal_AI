
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from mail_agent.models import (
    Importance,
    MailCategory,
    PendingAlert,
    StoredEmail,
    SyncState,
)


class Storage:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection
        self._db.row_factory = sqlite3.Row

    @classmethod
    def open(cls, path: Path) -> "Storage":
        path.parent.mkdir(parents=True, exist_ok=True)
        return cls(sqlite3.connect(path))

    def initialize(self) -> None:
        self._db.executescript(
            """
            PRAGMA journal_mode = WAL;
            PRAGMA foreign_keys = ON;

            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER NOT NULL
            );

            INSERT INTO schema_version(version)
            SELECT 1 WHERE NOT EXISTS (
                SELECT 1 FROM schema_version
            );

            CREATE TABLE IF NOT EXISTS emails (
                message_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                subject TEXT NOT NULL,
                received_at TEXT NOT NULL,
                category TEXT NOT NULL,
                importance TEXT NOT NULL,
                summary TEXT NOT NULL,
                relevant_content TEXT NOT NULL,
                gmail_url TEXT NOT NULL,
                deadline TEXT,
                required_action TEXT,
                safety_warnings TEXT NOT NULL,
                attachment_findings TEXT NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS email_fts USING fts5(
                message_id UNINDEXED,
                content
            );

            CREATE TABLE IF NOT EXISTS sync_state (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                cursor TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS processed_messages (
                message_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                first_seen_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                leased_until TEXT,
                next_retry_at TEXT,
                notify INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS pending_alerts (
                message_id TEXT PRIMARY KEY
                    REFERENCES emails(message_id) ON DELETE CASCADE,
                available_at TEXT NOT NULL,
                leased_until TEXT,
                attempts INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        cols = {
            row["name"]
            for row in self._db.execute("PRAGMA table_info(processed_messages)").fetchall()
        }
        if "next_retry_at" not in cols:
            self._db.execute("ALTER TABLE processed_messages ADD COLUMN next_retry_at TEXT")
        if "notify" not in cols:
            self._db.execute(
                "ALTER TABLE processed_messages ADD COLUMN notify INTEGER NOT NULL DEFAULT 1"
            )
        email_cols = {
            row["name"]
            for row in self._db.execute("PRAGMA table_info(emails)").fetchall()
        }
        for col_name, col_def in (
            ("title", "TEXT"),
            ("objective", "TEXT"),
            ("why_it_matters", "TEXT"),
            ("key_points_json", "TEXT"),
            ("deadline_text", "TEXT"),
            ("deadline_evidence", "TEXT"),
            ("outcome", "TEXT"),
            ("risks_json", "TEXT"),
            ("detail_points_json", "TEXT"),
        ):
            if col_name not in email_cols:
                self._db.execute(f"ALTER TABLE emails ADD COLUMN {col_name} {col_def}")
        self._db.commit()

    def get_sync_state(self) -> SyncState | None:
        row = self._db.execute(
            """
            SELECT cursor, updated_at
            FROM sync_state
            WHERE singleton = 1
            """
        ).fetchone()

        if row is None:
            return None

        return SyncState(
            cursor=row["cursor"],
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def advance_cursor(self, cursor: str, updated_at: datetime) -> None:
        with self._db:
            self._db.execute(
                """
                INSERT INTO sync_state(singleton, cursor, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(singleton) DO UPDATE SET
                    cursor = excluded.cursor,
                    updated_at = excluded.updated_at
                """,
                (cursor, updated_at.isoformat()),
            )

    def save_processed_email(
        self,
        email: StoredEmail,
        next_cursor: str,
        alert_required: bool,
        available_at: datetime | None = None,
    ) -> bool:
        now = datetime.now(UTC).isoformat()

        with self._db:
            cursor = self._db.execute(
                """
                INSERT OR IGNORE INTO emails (
                    message_id,
                    thread_id,
                    sender,
                    subject,
                    received_at,
                    category,
                    importance,
                    summary,
                    relevant_content,
                    gmail_url,
                    deadline,
                    required_action,
                    safety_warnings,
                    attachment_findings,
                    title,
                    objective,
                    why_it_matters,
                    key_points_json,
                    deadline_text,
                    deadline_evidence,
                    outcome,
                    risks_json,
                    detail_points_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    email.message_id,
                    email.thread_id,
                    email.sender,
                    email.subject,
                    email.received_at.isoformat(),
                    email.category.value,
                    email.importance.value,
                    email.summary,
                    email.relevant_content,
                    email.gmail_url,
                    email.deadline.isoformat() if email.deadline else None,
                    email.required_action,
                    json.dumps(email.safety_warnings),
                    json.dumps(email.attachment_findings),
                    email.title,
                    email.objective,
                    email.why_it_matters,
                    json.dumps(email.key_points),
                    email.deadline_text,
                    email.deadline_evidence,
                    email.outcome,
                    json.dumps(email.risks_or_uncertainties),
                    json.dumps(email.detail_points),
                ),
            )

            inserted = cursor.rowcount == 1

            if inserted:
                content = "\n".join(
                    (
                        email.sender,
                        email.subject,
                        email.summary,
                        email.relevant_content,
                        *email.attachment_findings,
                    )
                )

                self._db.execute(
                    """
                    INSERT INTO email_fts(message_id, content)
                    VALUES (?, ?)
                    """,
                    (email.message_id, content),
                )

                if alert_required:
                    alert_time = available_at or email.received_at

                    self._db.execute(
                        """
                        INSERT INTO pending_alerts(message_id, available_at)
                        VALUES (?, ?)
                        """,
                        (email.message_id, alert_time.isoformat()),
                    )

            self._db.execute(
                """
                INSERT INTO sync_state(singleton, cursor, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(singleton) DO UPDATE SET
                    cursor = excluded.cursor,
                    updated_at = excluded.updated_at
                """,
                (next_cursor, now),
            )

        return inserted

    def claim_pending_alert(
        self,
        now: datetime,
        lease_for: timedelta = timedelta(minutes=2),
    ) -> PendingAlert | None:
        now_text = now.isoformat()

        with self._db:
            row = self._db.execute(
                """
                SELECT message_id, available_at, attempts
                FROM pending_alerts
                WHERE available_at <= ?
                  AND (leased_until IS NULL OR leased_until <= ?)
                ORDER BY available_at, message_id
                LIMIT 1
                """,
                (now_text, now_text),
            ).fetchone()

            if row is None:
                return None

            attempts = row["attempts"] + 1

            self._db.execute(
                """
                UPDATE pending_alerts
                SET leased_until = ?, attempts = ?
                WHERE message_id = ?
                """,
                (
                    (now + lease_for).isoformat(),
                    attempts,
                    row["message_id"],
                ),
            )

        return PendingAlert(
            message_id=row["message_id"],
            available_at=datetime.fromisoformat(row["available_at"]),
            attempts=attempts,
        )

    def complete_alert(self, message_id: str) -> None:
        with self._db:
            self._db.execute(
                "DELETE FROM pending_alerts WHERE message_id = ?",
                (message_id,),
            )

    def release_alert(
        self,
        message_id: str,
        available_at: datetime,
    ) -> None:
        with self._db:
            self._db.execute(
                """
                UPDATE pending_alerts
                SET available_at = ?, leased_until = NULL
                WHERE message_id = ?
                """,
                (available_at.isoformat(), message_id),
            )

    def pending_alert_count(self) -> int:
        return int(
            self._db.execute(
                "SELECT COUNT(*) FROM pending_alerts"
            ).fetchone()[0]
        )

    def search(self, query: str, limit: int) -> list[StoredEmail]:
        if not query.strip() or limit <= 0:
            return []

        rows = self._db.execute(
            """
            SELECT e.*
            FROM email_fts f
            JOIN emails e ON e.message_id = f.message_id
            WHERE email_fts MATCH ?
            ORDER BY e.received_at DESC, e.message_id DESC
            LIMIT ?
            """,
            (query, limit),
        ).fetchall()

        return [self._stored_email(row) for row in rows]

    def get_email(self, message_id: str) -> StoredEmail | None:
        row = self._db.execute(
            "SELECT * FROM emails WHERE message_id = ?",
            (message_id,),
        ).fetchone()

        return None if row is None else self._stored_email(row)

    def delete_all_local_data(self) -> None:
        with self._db:
            self._db.execute("DELETE FROM pending_alerts")
            self._db.execute("DELETE FROM processed_messages")
            self._db.execute("DELETE FROM email_fts")
            self._db.execute("DELETE FROM emails")
            self._db.execute("DELETE FROM sync_state")

    def claim_message_processing(
        self,
        message_id: str,
        now: datetime,
        lease_duration: timedelta = timedelta(minutes=5),
        max_attempts: int = 3,
    ) -> bool:
        now_str = now.isoformat()
        lease_until = (now + lease_duration).isoformat()
        with self._db:
            row = self._db.execute(
                "SELECT status, attempts, leased_until FROM processed_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
            if row is None:
                self._db.execute(
                    """
                    INSERT INTO processed_messages (message_id, status, attempts, first_seen_at, updated_at, leased_until)
                    VALUES (?, 'CLAIMED', 1, ?, ?, ?)
                    """,
                    (message_id, now_str, now_str, lease_until),
                )
                return True
            status = row["status"]
            attempts = row["attempts"]
            leased_until = row["leased_until"]
            if status in ("COMPLETED", "DELIVERED", "FAILED"):
                return False
            if attempts >= max_attempts:
                return False
            if leased_until and leased_until > now_str:
                return False
            self._db.execute(
                """
                UPDATE processed_messages
                SET status = 'CLAIMED', attempts = attempts + 1, updated_at = ?, leased_until = ?, next_retry_at = NULL
                WHERE message_id = ?
                """,
                (now_str, lease_until, message_id),
            )
            return True

    def mark_message_delivered(self, message_id: str, now: datetime) -> None:
        now_str = now.isoformat()
        with self._db:
            self._db.execute(
                """
                INSERT INTO processed_messages (message_id, status, attempts, first_seen_at, updated_at, leased_until)
                VALUES (?, 'DELIVERED', 1, ?, ?, NULL)
                ON CONFLICT(message_id) DO UPDATE SET
                    status = 'DELIVERED',
                    updated_at = excluded.updated_at,
                    leased_until = NULL
                """,
                (message_id, now_str, now_str),
            )

    def mark_message_completed(self, message_id: str, now: datetime) -> None:
        now_str = now.isoformat()
        with self._db:
            self._db.execute(
                """
                INSERT INTO processed_messages (message_id, status, attempts, first_seen_at, updated_at, leased_until)
                VALUES (?, 'COMPLETED', 1, ?, ?, NULL)
                ON CONFLICT(message_id) DO UPDATE SET
                    status = 'COMPLETED',
                    updated_at = excluded.updated_at,
                    leased_until = NULL
                """,
                (message_id, now_str, now_str),
            )

    def mark_message_retry(
        self,
        message_id: str,
        now: datetime,
        next_retry_at: datetime,
        *,
        notify: bool = True,
    ) -> None:
        now_str = now.isoformat()
        retry_str = next_retry_at.isoformat()
        with self._db:
            self._db.execute(
                """
                UPDATE processed_messages
                SET status = 'RETRY', updated_at = ?, leased_until = NULL, next_retry_at = ?, notify = ?
                WHERE message_id = ?
                """,
                (now_str, retry_str, 1 if notify else 0, message_id),
            )

    def get_retryable_messages(
        self,
        now: datetime,
        max_attempts: int = 3,
    ) -> list[tuple[str, bool]]:
        now_str = now.isoformat()
        rows = self._db.execute(
            """
            SELECT message_id, notify
            FROM processed_messages
            WHERE status = 'RETRY'
              AND attempts < ?
              AND (next_retry_at IS NULL OR next_retry_at <= ?)
            ORDER BY updated_at ASC
            """,
            (max_attempts, now_str),
        ).fetchall()
        return [(row["message_id"], bool(row["notify"])) for row in rows]

    def get_message_attempts(self, message_id: str) -> int:
        row = self._db.execute(
            "SELECT attempts FROM processed_messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        return int(row["attempts"]) if row is not None else 0

    def mark_message_failed(self, message_id: str, now: datetime) -> None:
        now_str = now.isoformat()
        with self._db:
            self._db.execute(
                """
                UPDATE processed_messages
                SET status = 'FAILED', updated_at = ?, leased_until = NULL, next_retry_at = NULL
                WHERE message_id = ?
                """,
                (now_str, message_id),
            )

    def is_message_delivered(self, message_id: str) -> bool:
        row = self._db.execute(
            "SELECT status FROM processed_messages WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        return row is not None and row["status"] in ("DELIVERED", "COMPLETED")

    def prune_processed_messages(self, older_than_days: int = 60, now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        cutoff = (now - timedelta(days=older_than_days)).isoformat()
        with self._db:
            cur = self._db.execute(
                "DELETE FROM processed_messages WHERE updated_at < ? AND status IN ('DELIVERED', 'COMPLETED', 'FAILED')",
                (cutoff,),
            )
            return cur.rowcount

    @staticmethod
    def _stored_email(row: sqlite3.Row) -> StoredEmail:
        return StoredEmail(
            message_id=row["message_id"],
            thread_id=row["thread_id"],
            sender=row["sender"],
            subject=row["subject"],
            received_at=datetime.fromisoformat(row["received_at"]),
            category=MailCategory(row["category"]),
            importance=Importance(row["importance"]),
            summary=row["summary"],
            relevant_content=row["relevant_content"],
            gmail_url=row["gmail_url"],
            deadline=(
                datetime.fromisoformat(row["deadline"])
                if row["deadline"]
                else None
            ),
            required_action=row["required_action"],
            safety_warnings=tuple(json.loads(row["safety_warnings"])),
            attachment_findings=tuple(
                json.loads(row["attachment_findings"])
            ),
            title=row["title"] if "title" in row.keys() else None,
            objective=row["objective"] if "objective" in row.keys() else None,
            why_it_matters=row["why_it_matters"] if "why_it_matters" in row.keys() else None,
            key_points=tuple(json.loads(row["key_points_json"])) if "key_points_json" in row.keys() and row["key_points_json"] else (),
            deadline_text=row["deadline_text"] if "deadline_text" in row.keys() else None,
            deadline_evidence=row["deadline_evidence"] if "deadline_evidence" in row.keys() else None,
            outcome=row["outcome"] if "outcome" in row.keys() else None,
            risks_or_uncertainties=tuple(json.loads(row["risks_json"])) if "risks_json" in row.keys() and row["risks_json"] else (),
            detail_points=tuple(json.loads(row["detail_points_json"])) if "detail_points_json" in row.keys() and row["detail_points_json"] else (),
        )
