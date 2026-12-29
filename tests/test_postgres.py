"""Opt-in integration test against a disposable database with pgvector."""
import os
from uuid import uuid4
import numpy as np
import pytest
from sqlalchemy import delete
from repository_manager import Repository, EmbeddingCache, users


@pytest.mark.skipif(os.getenv("PGVECTOR_CACHE") != "1", reason="Requires configured pgvector database")
def test_vector_round_trip_and_cascade():
    repo = Repository(os.environ["DATABASE_URL"])
    uid = repo.register(uuid4().hex, uuid4().hex)
    try:
        doc = repo.references(uid)[0]["id"]
        cache = EmbeddingCache(repo.engine)
        values = np.array([[1, 0], [0, 1]], dtype="<f4")
        cache.write(doc, "batch", values)
        assert cache.read(doc, "batch") == values.tobytes()
        assert cache.read(doc, "other") is None
        assert repo.delete_document(uid, doc)
        assert cache.read(doc, "batch") is None
    finally:
        with repo.engine.begin() as db:
            db.execute(delete(users).where(users.c.id == uid))
        repo.engine.dispose()
