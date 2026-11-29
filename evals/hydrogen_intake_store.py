"""Persist intake sources, immutable extractions and append-only reviews in ClickHouse."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

import clickhouse_connect

from evals.hydrogen_intake_validation import Upload

DATABASE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_DOCUMENT_COLUMNS = (
    "document_id", "document_type", "filename", "media_type", "model_version", "created_at",
)
_SUMMARY_COLUMNS_SQL = ", ".join(_DOCUMENT_COLUMNS)
_INSERT_SETTINGS = {"async_insert": 0, "insert_deduplicate": 1}


class ClickHouseIntakeStore:
    """Keep one immutable source-and-extraction row plus ordered review events."""

    def __init__(self, client: clickhouse_connect.driver.Client, database: str) -> None:
        """Bind to an explicit, validated database and fixed intake tables."""
        if DATABASE_NAME.fullmatch(database) is None:
            raise ValueError("Invalid ClickHouse intake database name.")
        self.client = client
        self.database = database
        self.documents = f"`{database}`.intake_documents"
        self.reviews = f"`{database}`.intake_reviews"

    def initialize(self) -> None:
        """Create only the intake namespace and tables if missing."""
        self.client.command(f"CREATE DATABASE IF NOT EXISTS `{self.database}`")
        self.client.command(f"""
            CREATE TABLE IF NOT EXISTS {self.documents} (
                document_id String,
                document_type LowCardinality(String),
                filename String,
                media_type LowCardinality(String),
                model_version LowCardinality(String),
                created_at DateTime64(6, 'UTC'),
                page_count UInt16,
                extraction String,
                source_sha256 String,
                source String
            ) ENGINE = MergeTree
            ORDER BY document_id
            SETTINGS non_replicated_deduplication_window = 1000
        """)
        self.client.command(f"""
            CREATE TABLE IF NOT EXISTS {self.reviews} (
                document_id String,
                revision UInt64,
                review_id String,
                decision LowCardinality(String),
                reviewer String,
                note String,
                reviewed_at DateTime64(6, 'UTC')
            ) ENGINE = MergeTree
            ORDER BY (document_id, revision)
            SETTINGS non_replicated_deduplication_window = 1000
        """)

    def check_schema(self) -> None:
        """Validate access to the hosted tables without granting runtime DDL rights."""
        self.client.query(f"SELECT document_id FROM {self.documents} LIMIT 0")
        self.client.query(f"SELECT document_id FROM {self.reviews} LIMIT 0")

    @staticmethod
    def _timestamp(value: datetime) -> str:
        """Expose timestamp strings in UTC even with a naive backend driver type."""
        return value.replace(tzinfo=value.tzinfo or timezone.utc).astimezone(timezone.utc).isoformat()

    def _review(self, row: tuple) -> dict | None:
        """Return a review from the left-joined or latest review row."""
        if not row[0]:
            return None
        review_id, decision, reviewer, note, reviewed_at = row
        return {
            "review_id": review_id,
            "decision": decision,
            "reviewer": reviewer,
            "note": note,
            "reviewed_at": self._timestamp(reviewed_at),
        }

    def _summary(self, row: tuple, review: dict | None) -> dict:
        """Convert the selected summary columns to the public wire shape."""
        summary = dict(zip(_DOCUMENT_COLUMNS, row[:len(_DOCUMENT_COLUMNS)], strict=True))
        summary["created_at"] = self._timestamp(summary["created_at"])
        summary["review"] = review
        return summary

    def list_documents(self) -> list[dict]:
        """Return newest summaries and latest review events without reading source bytes."""
        rows = self.client.query(f"""
            SELECT {", ".join(f"d.{column}" for column in _DOCUMENT_COLUMNS)},
                   r.review_id, r.decision, r.reviewer, r.note, r.reviewed_at
            FROM {self.documents} AS d
            LEFT JOIN (
                SELECT document_id, review_id, decision, reviewer, note, reviewed_at
                FROM {self.reviews}
                ORDER BY revision DESC
                LIMIT 1 BY document_id
            ) AS r ON d.document_id = r.document_id
            ORDER BY d.created_at DESC, d.document_id
        """).result_rows
        return [self._summary(row, self._review(row[len(_DOCUMENT_COLUMNS):])) for row in rows]

    def get_document(self, document_id: str) -> dict | None:
        """Read one extraction and its latest append-only review."""
        rows = self.client.query(
            f"""
            SELECT {_SUMMARY_COLUMNS_SQL}, page_count, extraction
            FROM {self.documents} WHERE document_id = {{id:String}}
            ORDER BY created_at LIMIT 1
            """,
            parameters={"id": document_id},
        ).result_rows
        if not rows:
            return None
        row = rows[0]
        latest = self.client.query(
            f"""
            SELECT review_id, decision, reviewer, note, reviewed_at
            FROM {self.reviews} WHERE document_id = {{id:String}}
            ORDER BY revision DESC LIMIT 1
            """,
            parameters={"id": document_id},
        ).result_rows
        return {
            **self._summary(row, self._review(latest[0]) if latest else None),
            "page_count": row[-2],
            **json.loads(row[-1]),
        }

    def get_source(self, document_id: str) -> tuple[bytes, str] | None:
        """Return the exact source bytes, verifying the stored SHA-256."""
        rows = self.client.query(
            f"""
            SELECT source, media_type, source_sha256 FROM {self.documents}
            WHERE document_id = {{id:String}} ORDER BY created_at LIMIT 1
            """,
            parameters={"id": document_id},
            column_formats={"source": "bytes"},
        ).result_rows
        if not rows:
            return None
        source, media_type, source_sha256 = rows[0]
        if hashlib.sha256(source).hexdigest() != source_sha256:
            raise RuntimeError("Intake source failed its integrity check.")
        return source, media_type

    def save_document(self, upload: Upload, document: dict) -> None:
        """Insert the immutable extraction and original bytes as a single row."""
        summary = [document[column] for column in _DOCUMENT_COLUMNS]
        summary[-1] = datetime.fromisoformat(summary[-1])
        self.client.insert(
            "intake_documents",
            [[
                *summary,
                document["page_count"],
                json.dumps({"fields": document["fields"], "transactions": document["transactions"]}),
                upload.source_sha256,
                upload.source,
            ]],
            database=self.database,
            column_names=(*_DOCUMENT_COLUMNS, "page_count", "extraction", "source_sha256", "source"),
            settings={**_INSERT_SETTINGS, "insert_deduplication_token": upload.document_id},
        )

    def append_review(self, document_id: str, review: dict) -> None:
        """Append the next event under the API's single-process review lock."""
        [(revision,)] = self.client.query(
            f"SELECT max(revision) + 1 FROM {self.reviews} WHERE document_id = {{id:String}}",
            parameters={"id": document_id},
        ).result_rows
        self.client.insert(
            "intake_reviews",
            [[
                document_id, revision, review["review_id"], review["decision"], review["reviewer"],
                review["note"], datetime.fromisoformat(review["reviewed_at"]),
            ]],
            database=self.database,
            column_names=("document_id", "revision", "review_id", "decision", "reviewer", "note", "reviewed_at"),
            settings={**_INSERT_SETTINGS, "insert_deduplication_token": review["review_id"]},
        )


_EVENT_COLUMNS = (
    "event_id", "dataset", "subject_kind", "subject_id", "action", "at", "parser", "model",
    "version_document_id", "detail",
)
MAX_LISTED_EVENTS = 500


class ClickHouseEvidenceEvents:
    """Append-only Evidence library history: re-extractions and new versions of stored files."""

    def __init__(self, client: clickhouse_connect.driver.Client, database: str) -> None:
        """Bind to the intake database; the table is checked lazily so intake never depends on it."""
        if DATABASE_NAME.fullmatch(database) is None:
            raise ValueError("Invalid ClickHouse intake database name.")
        self.client = client
        self.database = database
        self.table = f"`{database}`.evidence_events"
        self._ready = False

    def initialize(self) -> None:
        """Create the event table if missing (local runs with DDL rights only)."""
        self.client.command(f"""
            CREATE TABLE IF NOT EXISTS {self.table} (
                event_id String,
                dataset LowCardinality(String),
                subject_kind LowCardinality(String),
                subject_id String,
                action LowCardinality(String),
                at DateTime64(6, 'UTC'),
                parser String,
                model String,
                version_document_id String,
                detail String
            ) ENGINE = MergeTree
            ORDER BY (dataset, at, event_id)
            SETTINGS non_replicated_deduplication_window = 1000
        """)
        self._ready = True

    def ready(self) -> None:
        """Confirm read access once; raise when the hosted table was never created."""
        if not self._ready:
            self.client.query(f"SELECT event_id FROM {self.table} LIMIT 0")
            self._ready = True

    def list_events(self, dataset: str) -> list[dict]:
        """Return the newest events of one dataset in time order."""
        rows = self.client.query(
            f"""
            SELECT {", ".join(_EVENT_COLUMNS)} FROM {self.table}
            WHERE dataset = {{dataset:String}}
            ORDER BY at DESC, event_id LIMIT {MAX_LISTED_EVENTS}
            """,
            parameters={"dataset": dataset},
        ).result_rows
        events = []
        for row in reversed(rows):
            event = dict(zip(_EVENT_COLUMNS, row, strict=True))
            event["at"] = ClickHouseIntakeStore._timestamp(event["at"])
            events.append(event)
        return events

    def append_event(self, event: dict) -> None:
        """Insert one event; the event ID doubles as the deduplication token."""
        values = [event[column] for column in _EVENT_COLUMNS]
        values[_EVENT_COLUMNS.index("at")] = datetime.fromisoformat(event["at"])
        self.client.insert(
            "evidence_events",
            [values],
            database=self.database,
            column_names=_EVENT_COLUMNS,
            settings={**_INSERT_SETTINGS, "insert_deduplication_token": event["event_id"]},
        )
