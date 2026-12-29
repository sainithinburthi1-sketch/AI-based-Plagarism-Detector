"""Bounded matching. Keep independent lexical and semantic winners for each query."""
import hashlib
import logging
import os
import re

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

LOG = logging.getLogger(__name__)


def vectors(model, texts, identity, cache=None, doc=None):
    if cache and doc and doc.get("type") == "local" and doc.get("id"):
        key = hashlib.sha256(repr((identity, texts)).encode()).hexdigest()
        cached = cache.read(doc["id"], key)
        if cached is not None:
            return np.frombuffer(cached, dtype="<f4").reshape(len(texts), -1)
    else:
        cache = None
    values = np.asarray(model.encode(texts, batch_size=32, convert_to_numpy=True,
                                     normalize_embeddings=True), dtype="<f4")
    if cache:
        cache.write(doc["id"], key, values)
    return values


def nearest(q, r):
    if os.getenv("VECTOR_SEARCH") == "faiss":
        import faiss
        index = faiss.IndexFlatIP(r.shape[1])
        index.add(r)
        distances, indices = index.search(q, 1)
        return indices[:, 0], np.clip(distances[:, 0], 0, 1)
    matrix = q @ r.T
    return matrix.argmax(1), np.clip(matrix.max(1), 0, 1)


# Keep Indic vowel signs and combining marks attached to their words.
WORDS = re.compile(r"[\w\u0900-\u0963\u0966-\u097f\u0c00-\u0c7f]+")


def winners(queries, refs, spans, batch, model, identity, cache, lock):
    # Fit once so that moving documents between batches cannot change IDF.
    tf = TfidfVectorizer(ngram_range=(1, 3), tokenizer=WORDS.findall, token_pattern=None, dtype=np.float32)
    try:
        tf.fit(queries + refs)
        query_matrix = tf.transform(queries)
    except ValueError:
        tf = None
    rows = np.arange(len(queries))
    lexical, semantic = [None] * len(rows), [None] * len(rows)
    q = None
    for start, stop, doc in spans:
        for offset in range(start, stop, batch):
            texts = refs[offset:min(stop, offset + batch)]
            scores = ((query_matrix @ tf.transform(texts).T).toarray() if tf is not None
                      else np.zeros((len(rows), len(texts))))
            li = scores.argmax(1)
            if model is not None:
                try:
                    with lock:
                        if q is None:
                            q = vectors(model, queries, identity)
                        r = vectors(model, texts, identity, cache, doc)
                    si, sim = nearest(q, r)
                    cross = np.clip(np.einsum("ij,ij->i", q, r[li]), 0, 1)
                    for i in rows:
                        if semantic[i] is None or sim[i] > semantic[i][2]:
                            semantic[i] = (offset + int(si[i]), float(scores[i, si[i]]), float(sim[i]))
                except Exception:
                    LOG.warning("Semantic batch failed. Using lexical scores for the entire scan.")
                    model = None
            for i in rows:
                if lexical[i] is None or scores[i, li[i]] > lexical[i][1]:
                    lexical[i] = (offset + int(li[i]), float(scores[i, li[i]]),
                                  float(cross[i]) if model is not None else None)
    return lexical, semantic if model is not None else None
