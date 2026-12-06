import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


DB_PATH = Path(__file__).resolve().with_name("payments.db")


@contextmanager
def connect(db_path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(db_path, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
    except Exception:
        connection.rollback()
        raise
    else:
        connection.commit()
    finally:
        connection.close()


def init_db(db_path: Path = DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS payments (
                order_id TEXT PRIMARY KEY,
                amount_raw INTEGER NOT NULL,
                status TEXT NOT NULL,
                lock_signature TEXT,
                release_signature TEXT,
                refund_signature TEXT,
                refund_reason TEXT,
                refunded_at REAL,
                control_notified INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                refund_at REAL
            )
            """
        )
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(payments)").fetchall()
        }
        for name, declaration in (
            ("refund_reason", "TEXT"),
            ("refunded_at", "REAL"),
            ("control_notified", "INTEGER NOT NULL DEFAULT 0"),
            ("refund_at", "REAL"),
        ):
            if name not in columns:
                connection.execute(
                    f"ALTER TABLE payments ADD COLUMN {name} {declaration}"
                )


def get_payment(order_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    with connect(db_path) as connection:
        row = connection.execute(
            "SELECT * FROM payments WHERE order_id = ?", (order_id,)
        ).fetchone()
    return dict(row) if row is not None else None


def create_payment(
    order_id: str,
    amount_raw: int,
    created_at: float,
    db_path: Path = DB_PATH,
    *,
    refund_at: float | None = None,
) -> bool:
    try:
        with connect(db_path) as connection:
            connection.execute(
                """
                INSERT INTO payments
                    (order_id, amount_raw, status, created_at, refund_at)
                VALUES (?, ?, 'LOCKING', ?, ?)
                """,
                (order_id, amount_raw, created_at, refund_at),
            )
        return True
    except sqlite3.IntegrityError:
        return False


def set_lock_signature(
    order_id: str, signature: str, db_path: Path = DB_PATH
) -> None:
    with connect(db_path) as connection:
        connection.execute(
            """
            UPDATE payments
            SET lock_signature = ?, status = 'LOCKED'
            WHERE order_id = ? AND status = 'LOCKING'
            """,
            (signature, order_id),
        )


def claim_transition(
    order_id: str, target: str, db_path: Path = DB_PATH
) -> bool:
    if target not in {"RELEASING", "REFUNDING"}:
        raise ValueError(f"Unsupported payment transition: {target}")
    with connect(db_path) as connection:
        cursor = connection.execute(
            "UPDATE payments SET status = ? WHERE order_id = ? AND status = 'LOCKED'",
            (target, order_id),
        )
    return cursor.rowcount == 1


def finish_transition(
    order_id: str,
    target: str,
    signature: str,
    db_path: Path = DB_PATH,
    *,
    reason: str | None = None,
) -> None:
    if target == "RELEASING":
        terminal_status, signature_column = "RELEASED", "release_signature"
    elif target == "REFUNDING":
        terminal_status, signature_column = "REFUNDED", "refund_signature"
    else:
        raise ValueError(f"Unsupported payment transition: {target}")
    with connect(db_path) as connection:
        if target == "REFUNDING":
            connection.execute(
                """
                UPDATE payments
                SET status = ?, refund_signature = ?, refund_reason = ?,
                    refunded_at = ?, control_notified = 0
                WHERE order_id = ?
                """,
                (terminal_status, signature, reason, time.time(), order_id),
            )
        else:
            connection.execute(
                f"UPDATE payments SET status = ?, {signature_column} = ? WHERE order_id = ?",
                (terminal_status, signature, order_id),
            )


def restore_locked(order_id: str, target: str, db_path: Path = DB_PATH) -> None:
    if target not in {"RELEASING", "REFUNDING"}:
        raise ValueError(f"Unsupported payment transition: {target}")
    with connect(db_path) as connection:
        connection.execute(
            "UPDATE payments SET status = 'LOCKED' WHERE order_id = ? AND status = ?",
            (order_id, target),
        )


def list_expired_locks(
    now: float, timeout_seconds: int, db_path: Path = DB_PATH
) -> list[dict[str, Any]]:
    with connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT * FROM payments
            WHERE status = 'LOCKED'
                AND (
                    (refund_at IS NOT NULL AND refund_at <= ?)
                    OR (refund_at IS NULL AND created_at <= ?)
                )
            """,
            (now, now - timeout_seconds),
        ).fetchall()
    return [dict(row) for row in rows]


def list_unnotified_refunds(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT * FROM payments
            WHERE status = 'REFUNDED' AND refund_signature IS NOT NULL
                AND control_notified = 0
            """
        ).fetchall()
    return [dict(row) for row in rows]


def mark_control_notified(order_id: str, db_path: Path = DB_PATH) -> None:
    with connect(db_path) as connection:
        connection.execute(
            "UPDATE payments SET control_notified = 1 WHERE order_id = ? AND status = 'REFUNDED'",
            (order_id,),
        )
