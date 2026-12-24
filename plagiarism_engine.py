"""Explainable similarity screening, not an authorship or misconduct verdict."""
import logging
import os
import re
import threading
import unicodedata

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

LOG = logging.getLogger(__name__)
MODEL_NAME = os.getenv("SEMANTIC_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
MODEL_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
MAX_QUERY_SENTENCES = 250
MAX_REFERENCE_SENTENCES = int(os.getenv("MAX_REFERENCE_SENTENCES", "3000"))
MAX_SENTENCE_CHARS = 700
_ST_MODEL = None
_ST_MODEL_FAILED = False
_MODEL_LOCK = threading.RLock()


def get_sentence_transformer_model():
    global _ST_MODEL, _ST_MODEL_FAILED
    if os.getenv("SEMANTIC_ENABLED", "1") == "0":
        return None
    with _MODEL_LOCK:
        if _ST_MODEL is None and not _ST_MODEL_FAILED:
            try:
                if os.getenv("SEMANTIC_BACKEND", "torch") == "onnx":
                    from lightweight_model import OnnxMiniLM
                    _ST_MODEL = OnnxMiniLM(os.environ["SEMANTIC_ONNX_DIR"])
                else:
                    import torch
                    from sentence_transformers import SentenceTransformer
                    torch.set_num_threads(min(4, os.cpu_count() or 1))
                    kwargs = {"revision": MODEL_REVISION} if MODEL_NAME == "sentence-transformers/all-MiniLM-L6-v2" else {}
                    _ST_MODEL = SentenceTransformer(MODEL_NAME, device="cpu", **kwargs)
            except Exception:
                LOG.warning("Semantic model unavailable; using lexical fallback.")
                _ST_MODEL_FAILED = True
        return _ST_MODEL


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def split_into_sentences(text):
    if not text or not text.strip():
        return []
    chunks = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n\s*\n+", text.strip()):
        sentence = " ".join(sentence.split())
        if not sentence:
            continue
        # Split very long paragraphs, without discarding words.
        while len(sentence) > MAX_SENTENCE_CHARS:
            end = sentence.rfind(" ", 0, MAX_SENTENCE_CHARS + 1)
            end = end if end > 0 else MAX_SENTENCE_CHARS
            chunks.append(sentence[:end])
            sentence = sentence[end:].strip()
        if sentence:
            chunks.append(sentence)
    return chunks


def compute_st_similarity(query_sentences, ref_sentences):
    model = get_sentence_transformer_model()
    if model is None:
        return None
    try:
        with _MODEL_LOCK:
            q = model.encode(query_sentences, batch_size=32, convert_to_numpy=True, normalize_embeddings=True)
            r = model.encode(ref_sentences, batch_size=32, convert_to_numpy=True, normalize_embeddings=True)
        return np.clip(q @ r.T, 0.0, 1.0)
    except Exception:
        LOG.warning("Semantic encoding failed; using lexical fallback.")
        return None


def compute_tfidf_similarity(query_sentences, ref_sentences):
    if not query_sentences or not ref_sentences:
        return np.zeros((len(query_sentences), len(ref_sentences)), dtype=np.float32)
    try:
        vectorizer = TfidfVectorizer(analyzer="word", ngram_range=(1, 3), token_pattern=r"(?u)\b\w+\b", dtype=np.float32)
        matrix = vectorizer.fit_transform(query_sentences + ref_sentences)
        return cosine_similarity(matrix[:len(query_sentences)], matrix[len(query_sentences):])
    except ValueError:  # punctuation-only text / empty vocabulary
        return np.zeros((len(query_sentences), len(ref_sentences)), dtype=np.float32)


def compare_documents(query_text, reference_docs, exact_threshold=0.88, paraphrase_threshold=0.74, use_semantic=True, fallback_threshold=0.40):
    if not (0 < paraphrase_threshold < exact_threshold <= 1 and 0 < fallback_threshold < exact_threshold):
        raise ValueError("Thresholds must satisfy 0 < paraphrase < near-copy <= 100%.")
    queries = split_into_sentences(query_text)
    if not queries:
        raise ValueError("No analyzable text.")
    if len(queries) > MAX_QUERY_SENTENCES:
        raise ValueError(f"Too many sentences or text chunks (maximum {MAX_QUERY_SENTENCES}).")
    refs, meta, exact_index = [], [], {}
    truncated = False
    for doc in reference_docs:
        for sentence in split_into_sentences(doc.get("text", "")):
            if len(refs) >= MAX_REFERENCE_SENTENCES:
                truncated = True
                break
            exact_index.setdefault(normalize(sentence), len(refs))
            refs.append(sentence)
            meta.append(doc)
        if truncated:
            break

    base = {"total_sentences": len(queries), "reference_count": len(reference_docs),
            "reference_sentences": len(refs), "references_truncated": truncated,
            "thresholds": {"near_copy": round(exact_threshold * 100, 2), "paraphrase": round(paraphrase_threshold * 100, 2), "lexical_fallback": round(fallback_threshold * 100, 2)}}
    if not refs:
        return {**base, "analysis_status": "insufficient_sources", "engine": "none",
                "overall_score": None, "plagiarized_percent": None, "exact_match_percent": None,
                "paraphrased_percent": None, "unique_percent": None,
                "exact_count": 0, "paraphrase_count": 0, "unique_count": 0,
                "sentence_results": [{"index": i, "text": s, "status": "unassessed",
                                      "similarity": None, "match_kind": "unassessed",
                                      "matched_sentence": "", "matched_source": "",
                                      "matched_source_type": "", "matched_url": ""} for i, s in enumerate(queries)],
                "sources_summary": []}

    lex = compute_tfidf_similarity(queries, refs)
    sem = compute_st_similarity(queries, refs) if use_semantic else None
    engine = "hybrid" if sem is not None else "tfidf"
    active_threshold = paraphrase_threshold if sem is not None else fallback_threshold
    base["thresholds"]["active_similarity"] = round(active_threshold * 100, 2)
    results, sources = [], {}
    counts = {"exact": 0, "paraphrased": 0, "unique": 0}
    words_total = sum(max(1, len(s.split())) for s in queries)
    matched_words = 0
    for i, sentence in enumerate(queries):
        # Normalized exact text is distinct from a high semantic similarity.
        idx = exact_index.get(normalize(sentence))
        if idx is not None:
            status, kind, best = "exact", "verbatim", 1.0
        else:
            idx = int(np.argmax(lex[i]))
            if float(lex[i, idx]) >= exact_threshold:
                status, kind, best = "exact", "near_copy", float(lex[i, idx])
            else:
                if sem is not None:
                    # Separate semantic score from lexical evidence to preserve genuine paraphrases.
                    idx = int(np.argmax(sem[i]))
                    best = float(sem[i, idx])
                    if best >= paraphrase_threshold:
                        status, kind = "paraphrased", "semantic_similarity"
                    else:
                        idx = int(np.argmax(lex[i]))
                        best = float(lex[i, idx])
                        status, kind = ("paraphrased", "lexical_similarity") if best >= paraphrase_threshold else ("unique", "no_match")
                else:
                    best = float(lex[i, idx])
                    status, kind = ("paraphrased", "lexical_similarity") if best >= active_threshold else ("unique", "no_match")
        counts[status] += 1
        doc = meta[idx]
        matched = status != "unique"
        score = round(100 * min(1.0, max(0.0, best)), 1)
        result = {"index": i, "text": sentence, "status": status, "match_kind": kind,
                  "similarity": score, "lexical_similarity": round(float(lex[i, idx]) * 100, 1),
                  "semantic_similarity": round(float(sem[i, idx]) * 100, 1) if sem is not None else None,
                  "matched_sentence": refs[idx] if matched else "",
                  "matched_source": doc.get("name", "Unknown") if matched else "",
                  "matched_source_type": doc.get("type", "local") if matched else "",
                  "matched_url": doc.get("url", "") if matched else "",
                  "source_coverage": doc.get("coverage", "full_document") if matched else ""}
        results.append(result)
        if matched:
            matched_words += max(1, len(sentence.split()))
            source_key = (doc.get("type", "local"), doc.get("id") or doc.get("url") or doc.get("name"))
            item = sources.setdefault(source_key, {"name": result["matched_source"], "doc_type": result["matched_source_type"],
                                                   "url": result["matched_url"], "coverage": result["source_coverage"],
                                                   "match_count": 0, "highest_sim": 0.0, "total_sim": 0.0})
            item["match_count"] += 1
            item["highest_sim"] = max(item["highest_sim"], score)
            item["total_sim"] += score
    total = len(queries)
    summary = []
    for item in sources.values():
        item["avg_sim"] = round(item.pop("total_sim") / item["match_count"], 1)
        summary.append(item)
    summary.sort(key=lambda x: (-x["match_count"], -x["highest_sim"], x["name"]))
    flagged = round(100 * (counts["exact"] + counts["paraphrased"]) / total, 1)
    return {**base, "analysis_status": "partial" if truncated else "compared", "engine": engine,
            "overall_score": round(100 * matched_words / words_total, 1),
            "plagiarized_percent": flagged,
            "exact_match_percent": round(100 * counts["exact"] / total, 1),
            "paraphrased_percent": round(100 * counts["paraphrased"] / total, 1),
            "unique_percent": round(100 * counts["unique"] / total, 1),
            "exact_count": counts["exact"], "paraphrase_count": counts["paraphrased"],
            "unique_count": counts["unique"], "sentence_results": results, "sources_summary": summary}
