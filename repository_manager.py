"""Transactional, user-scoped persistence for SQLite and PostgreSQL."""
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import (JSON, LargeBinary, Column, Float, ForeignKey, Integer, MetaData, String,
                        Table, Text, create_engine, delete, event, func, insert, select)
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash, check_password_hash

from plagiarism_engine import split_into_sentences

metadata = MetaData()
users = Table("users", metadata,
              Column("id", String(32), primary_key=True),
              Column("username", String(80), unique=True, nullable=False),
              Column("password_hash", Text, nullable=False))
documents = Table("documents", metadata,
                  Column("id", String(32), primary_key=True),
                  Column("user_id", String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False),
                  Column("filename", String(255), nullable=False),
                  Column("text", Text, nullable=False),
                  Column("word_count", Integer, nullable=False),
                  Column("sentence_count", Integer, nullable=False),
                  Column("size_bytes", Integer, nullable=False),
                  Column("added_at", Float, nullable=False))
scans = Table("scans", metadata,
              Column("id", String(32), primary_key=True),
              Column("user_id", String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False),
              Column("created_at", Float, nullable=False),
              Column("result", JSON, nullable=False))

MAX_DOCUMENTS = 40
MAX_SCANS = 50


class Repository:
    def __init__(self, url):
        # Most hosted PostgreSQL services expose the postgres:// alias.
        if url.startswith("postgres://"):
            url = "postgresql+psycopg://" + url[len("postgres://"):]
        elif url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        self.engine = create_engine(url, pool_pre_ping=True)
        if self.engine.dialect.name == "sqlite":
            @event.listens_for(self.engine, "connect")
            def sqlite_config(connection, _record):
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.close()
        if USE_PGVECTOR and self.engine.dialect.name != "postgresql":
            raise ValueError("PGVECTOR_CACHE requires PostgreSQL and the vector extension.")
        if AUTO_VECTOR:
            with self.engine.begin() as conn:
                conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
        metadata.create_all(self.engine)

    @staticmethod
    def _doc_values(user_id, filename, text, size_bytes):
        return dict(id=uuid4().hex, user_id=user_id, filename=filename[:255], text=text,
                    word_count=len(text.split()), sentence_count=len(split_into_sentences(text)),
                    size_bytes=size_bytes, added_at=datetime.now(timezone.utc).timestamp())

    def register(self, username, password):
        uid = uuid4().hex
        try:
            with self.engine.begin() as conn:
                conn.execute(insert(users).values(id=uid, username=username, password_hash=generate_password_hash(password)))
                # Samples are copied into each private library so the demo works immediately.
                for path in sorted((Path(__file__).parent / "sample_documents").glob("*.txt")):
                    text = path.read_text(encoding="utf-8")
                    conn.execute(insert(documents).values(**self._doc_values(uid, path.name, text, len(text.encode()))))
        except IntegrityError:
            return None
        return uid

    def authenticate(self, username, password):
        with self.engine.connect() as conn:
            user = conn.execute(select(users).where(users.c.username == username)).mappings().first()
        if user and check_password_hash(user["password_hash"], password):
            return dict(id=user["id"], username=user["username"])
        return None

    def has_user(self, uid):
        with self.engine.connect() as conn:
            return conn.execute(select(users.c.id).where(users.c.id == uid)).scalar_one_or_none() is not None

    def add_document(self, uid, filename, text, size_bytes):
        values = self._doc_values(uid, filename, text, size_bytes)
        with self.engine.begin() as conn:
            # Serialize quota modifications per user on PostgreSQL; SQLite serializes writes.
            if self.engine.dialect.name == "postgresql":
                conn.execute(select(users.c.id).where(users.c.id == uid).with_for_update()).first()
            count = conn.execute(select(func.count()).select_from(documents).where(documents.c.user_id == uid)).scalar_one()
            if count >= MAX_DOCUMENTS:
                raise ValueError(f"Reference library is limited to {MAX_DOCUMENTS} documents.")
            conn.execute(insert(documents).values(**values))
        return {k: v for k, v in values.items() if k not in {"user_id", "text"}}

    def list_documents(self, uid):
        cols = [c for c in documents.c if c.name not in {"user_id", "text"}]
        with self.engine.connect() as conn:
            return [dict(row) for row in conn.execute(select(*cols).where(documents.c.user_id == uid)
                    .order_by(documents.c.added_at)).mappings()]

    def references(self, uid):
        with self.engine.connect() as conn:
            rows = conn.execute(select(documents.c.id, documents.c.filename, documents.c.text)
                                .where(documents.c.user_id == uid).order_by(documents.c.added_at)).mappings()
            return [{"id": row["id"], "name": row["filename"], "text": row["text"], "type": "local", "url": ""}
                    for row in rows]

    def delete_document(self, uid, doc_id):
        with self.engine.begin() as conn:
            return bool(conn.execute(delete(documents).where(documents.c.id == doc_id, documents.c.user_id == uid)).rowcount)

    def save_scan(self, uid, result):
        with self.engine.begin() as conn:
            if self.engine.dialect.name == "postgresql":
                conn.execute(select(users.c.id).where(users.c.id == uid).with_for_update()).first()
            conn.execute(insert(scans).values(id=result["scan_id"], user_id=uid,
                          created_at=datetime.now(timezone.utc).timestamp(), result=result))
            old = select(scans.c.id).where(scans.c.user_id == uid).order_by(scans.c.created_at.desc(), scans.c.id.desc()).offset(MAX_SCANS)
            conn.execute(delete(scans).where(scans.c.id.in_(old)))

    def get_scan(self, uid, scan_id):
        with self.engine.connect() as conn:
            return conn.execute(select(scans.c.result).where(scans.c.user_id == uid, scans.c.id == scan_id)).scalar_one_or_none()

    def history(self, uid):
        with self.engine.connect() as conn:
            results = conn.execute(select(scans.c.result).where(scans.c.user_id == uid)
                                   .order_by(scans.c.created_at.desc(), scans.c.id.desc())).scalars()
            return [{**{key: res.get(key) for key in ("scan_id", "filename", "overall_score", "exact_match_percent",
                    "paraphrased_percent", "unique_percent", "timestamp", "analysis_status", "engine")},
                     "top_source": res["sources_summary"][0]["name"] if res["sources_summary"] else "None"}
                    for res in results]

    def clear_history(self, uid):
        with self.engine.begin() as conn:
            conn.execute(delete(scans).where(scans.c.user_id == uid))


def stats(files):
    return {"total_files": len(files), "total_words": sum(f["word_count"] for f in files),
            "total_sentences": sum(f["sentence_count"] for f in files),
            "total_size_mb": round(sum(f["size_bytes"] for f in files) / 1024 ** 2, 2)}



embedding_cache = Table("embedding_cache", metadata,
    Column("doc_id", String(32), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True),
    Column("digest", String(64), primary_key=True),
    Column("vectors", LargeBinary, nullable=False))


AUTO_VECTOR = os.getenv("PGVECTOR_CACHE") == "auto" and os.getenv("DATABASE_URL", "").startswith("postgres")
USE_PGVECTOR = os.getenv("PGVECTOR_CACHE") == "1" or AUTO_VECTOR
if USE_PGVECTOR:
    from pgvector.sqlalchemy import Vector
    vector_rows = Table("reference_vectors", metadata,
        Column("doc_id", String(32), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True),
        Column("digest", String(64), primary_key=True),
        Column("position", Integer, primary_key=True),
        Column("embedding", Vector(), nullable=False))


class EmbeddingCache:
    """Only IDs from the server's user-scoped document query can reach this cache."""
    def __init__(self, engine):
        self.engine = engine

    def read(self, doc_id, digest):
        with self.engine.connect() as conn:
            if USE_PGVECTOR:
                rows = conn.scalars(select(vector_rows.c.embedding).where(
                    vector_rows.c.doc_id == doc_id, vector_rows.c.digest == digest
                ).order_by(vector_rows.c.position)).all()
                if rows:
                    import numpy as np
                    return np.asarray(rows, dtype="<f4").tobytes()
                return None
            return conn.scalar(select(embedding_cache.c.vectors).where(
                embedding_cache.c.doc_id == doc_id, embedding_cache.c.digest == digest))

    def write(self, doc_id, digest, values):
        try:
            with self.engine.begin() as conn:
                if USE_PGVECTOR:
                    conn.execute(insert(vector_rows), [
                        dict(doc_id=doc_id, digest=digest, position=i, embedding=row)
                        for i, row in enumerate(values)])
                else:
                    conn.execute(insert(embedding_cache).values(
                        doc_id=doc_id, digest=digest, vectors=values.tobytes()))
        except IntegrityError:
            # Another scan populated the batch or the document was removed.
            pass
