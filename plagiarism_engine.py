"""Explainable similarity screening, not an authorship or misconduct verdict."""
import logging
import os
import re
import threading
import unicodedata

from matching import winners
import pysbd
from functools import lru_cache
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

LOG = logging.getLogger(__name__)
MODEL_NAME = os.getenv("SEMANTIC_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
MODEL_REVISION = ("1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
                  if MODEL_NAME == "sentence-transformers/all-MiniLM-L6-v2"
                  else os.getenv("SEMANTIC_REVISION"))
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
                if os.getenv("SEMANTIC_BACKEND") == "multilingual_onnx":
                    from multilingual import MultilingualEncoder
                    _ST_MODEL = MultilingualEncoder(os.environ["SEMANTIC_ONNX_DIR"])
                elif os.getenv("SEMANTIC_BACKEND", "torch") == "onnx":
                    from lightweight_model import OnnxMiniLM
                    _ST_MODEL = OnnxMiniLM(os.environ["SEMANTIC_ONNX_DIR"])
                else:
                    import torch
                    from sentence_transformers import SentenceTransformer
                    torch.set_num_threads(min(4, os.cpu_count() or 1))
                    kwargs = {"revision": MODEL_REVISION} if MODEL_REVISION else {}
                    _ST_MODEL = SentenceTransformer(MODEL_NAME, device="cpu", **kwargs)
            except Exception:
                LOG.warning("Semantic model unavailable; using lexical fallback.")
                _ST_MODEL_FAILED = True
        return _ST_MODEL


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


CITATION = re.compile(r"\[\d+(?:\s*[,–-]\s*\d+)*\]|\([^()\n]{0,90}\b(?:19|20)\d{2}[a-z]?\)")


@lru_cache(maxsize=1)
def tokenizer():
    import spacy
    pipeline = spacy.blank("en")
    pipeline.add_pipe("sentencizer")
    return pipeline


def segments(text):
    splitter = pysbd.Segmenter(language="en", clean=False)
    for block in re.split(r"\n\s*\n+|(?<=[।॥])\s*", text.strip()):
        if not block.strip():
            continue
        if os.getenv("SENTENCE_ENGINE") == "spacy":
            yield from (span.text for span in tokenizer()(block).sents)
        else:
            yield from splitter.segment(block)


def split_into_sentences(text):
    if not text or not text.strip():
        return []
    chunks = []
    for sentence in segments(text):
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


def compute_tfidf_similarity(query_sentences, ref_sentences):
    if not query_sentences or not ref_sentences:
        return np.zeros((len(query_sentences), len(ref_sentences)), dtype=np.float32)
    try:
        vectorizer = TfidfVectorizer(analyzer="word", ngram_range=(1, 3), token_pattern=r"(?u)\b\w+\b", dtype=np.float32)
        matrix = vectorizer.fit_transform(query_sentences + ref_sentences)
        return cosine_similarity(matrix[:len(query_sentences)], matrix[len(query_sentences):])
    except ValueError:  # punctuation-only text / empty vocabulary
        return np.zeros((len(query_sentences), len(ref_sentences)), dtype=np.float32)


def compare_documents(query_text, reference_docs, exact_threshold=0.88, paraphrase_threshold=0.74, use_semantic=True, fallback_threshold=0.40, cache=None):
    if not (0 < paraphrase_threshold < exact_threshold <= 1 and 0 < fallback_threshold < exact_threshold):
        raise ValueError("Thresholds must satisfy 0 < paraphrase < near-copy <= 100%.")
    queries = split_into_sentences(query_text)
    if not queries:
        raise ValueError("No analyzable text.")
    if len(queries) > MAX_QUERY_SENTENCES:
        raise ValueError(f"Too many sentences or text chunks (maximum {MAX_QUERY_SENTENCES}).")
    refs, meta, exact_index = [], [], {}
    spans = []
    for doc in reference_docs:
        start = len(refs)
        for sentence in split_into_sentences(doc.get("text", "")):
            exact_index.setdefault(normalize(sentence), len(refs))
            refs.append(sentence)
            meta.append(doc)
        if len(refs) > start:
            spans.append((start, len(refs), doc))

    base = {"total_sentences": len(queries), "reference_count": len(reference_docs),
            "reference_sentences": len(refs), "references_truncated": False, "documents_compared": len(spans),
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

    model = get_sentence_transformer_model() if use_semantic else None
    identity = (MODEL_NAME, MODEL_REVISION, "e8f8c211" if os.getenv("SEMANTIC_BACKEND") == "multilingual_onnx" else "", os.getenv("SEMANTIC_BACKEND", "torch"),
                os.getenv("EMBEDDING_VERSION", "1"))
    lexical, semantic = winners(queries, refs, spans, max(1, MAX_REFERENCE_SENTENCES),
                                model, identity, cache, _MODEL_LOCK)
    engine = "hybrid" if semantic is not None else "tfidf"
    active_threshold = paraphrase_threshold if semantic is not None else fallback_threshold
    base["model"] = ("MiniLM ONNX" if os.getenv("SEMANTIC_BACKEND") == "onnx"
                     else os.path.basename(MODEL_NAME)) if semantic is not None else None
    base["thresholds"]["active_similarity"] = round(active_threshold * 100, 2)
    if semantic is not None and os.getenv("SEMANTIC_BACKEND") == "multilingual_onnx":
        base["model"] = "Multilingual MiniLM L12 (ONNX)"
    base["vector_search"] = os.getenv("VECTOR_SEARCH", "numpy") if semantic is not None else None
    results, sources = [], {}
    counts = {"exact": 0, "paraphrased": 0, "unique": 0}
    words_total = sum(max(1, len(s.split())) for s in queries)
    matched_words = 0
    for i, sentence in enumerate(queries):
        # Normalized exact text is distinct from a high semantic similarity.
        idx, lex, sem = lexical[i]
        best = lex
        exact = exact_index.get(normalize(sentence))
        if exact is not None:
            idx, lex, sem = exact, 1.0, None
            status, kind, best = "exact", "verbatim", 1.0
        elif lex >= exact_threshold:
            status, kind = "exact", "near_copy"
        elif semantic is not None and semantic[i][2] >= paraphrase_threshold:
            idx, lex, sem = semantic[i]
            status, kind, best = "paraphrased", "semantic_similarity", sem
        elif lex >= active_threshold:
            status, kind = "paraphrased", "lexical_similarity"
        else:
            status, kind = "unique", "no_match"
        counts[status] += 1
        doc = meta[idx]
        matched = status != "unique"
        score = round(100 * min(1.0, max(0.0, best)), 1)
        result = {"index": i, "text": sentence, "status": status, "match_kind": kind,
                  "citation_hint": bool(CITATION.search(sentence)), "similarity": score, "lexical_similarity": round(lex * 100, 1),
                  "semantic_similarity": round(sem * 100, 1) if sem is not None else None,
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
    return {**base, "analysis_status": "compared", "engine": engine,
            "overall_score": round(100 * matched_words / words_total, 1),
            "plagiarized_percent": flagged,
            "exact_match_percent": round(100 * counts["exact"] / total, 1),
            "paraphrased_percent": round(100 * counts["paraphrased"] / total, 1),
            "unique_percent": round(100 * counts["unique"] / total, 1),
            "exact_count": counts["exact"], "paraphrase_count": counts["paraphrased"],
            "unique_count": counts["unique"], "sentence_results": results, "sources_summary": summary}
