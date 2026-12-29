import numpy as np
import pytest

import plagiarism_engine as engine


def ref(text, name="Reference", uid="1"):
    return {"id": uid, "name": name, "text": text, "type": "local"}


def test_verbatim_and_unrelated():
    r = engine.compare_documents("The solar panel generates electricity. Whales swim in the ocean.",
                                 [ref("The solar panel generates electricity.")], use_semantic=False)
    assert r["engine"] == "tfidf"
    assert r["sentence_results"][0]["match_kind"] == "verbatim"
    assert r["sentence_results"][1]["status"] == "unique"
    assert r["exact_count"] == 1
    assert r["plagiarized_percent"] == 50
    assert r["overall_score"] == 50


def test_no_sources_not_unique():
    r = engine.compare_documents("A document to check.", [], use_semantic=False)
    assert r["analysis_status"] == "insufficient_sources"
    assert r["overall_score"] is None and r["unique_percent"] is None
    assert r["sentence_results"][0]["status"] == "unassessed"


def test_semantic_is_not_exact(monkeypatch):
    class Model:
        def encode(self, texts, **kwargs):
            return np.ones((len(texts), 1))
    monkeypatch.setattr(engine, "get_sentence_transformer_model", Model)
    r = engine.compare_documents("A child rides a bicycle.", [ref("A youngster pedals a bike.")])
    assert r["sentence_results"][0]["match_kind"] == "semantic_similarity"
    assert r["exact_count"] == 0 and r["paraphrase_count"] == 1


def test_near_copy_is_lexical(monkeypatch):

    r = engine.compare_documents("The cat sat on the mat!", [ref("The cat sat on the mat.")], use_semantic=False)
    assert r["sentence_results"][0]["match_kind"] == "near_copy"


def test_model_failure_fallback(monkeypatch):
    monkeypatch.setattr(engine, "get_sentence_transformer_model", lambda: None)
    r = engine.compare_documents("Identical text is present.", [ref("Identical text is present.")])
    assert r["engine"] == "tfidf" and r["overall_score"] == 100


def test_punctuation_only():
    r = engine.compare_documents("?!", [ref("...")], use_semantic=False)
    assert r["overall_score"] == 0


def test_normalization_preserves_punctuation():
    assert engine.normalize("  HELLO    world! ") == "hello world!"
    assert engine.normalize("Let's eat, Grandma.") != engine.normalize("Let's eat Grandma.")


def test_reference_limit(monkeypatch):
    monkeypatch.setattr(engine, "MAX_REFERENCE_SENTENCES", 1)
    r = engine.compare_documents("First source.", [ref("First source. Second source.")], use_semantic=False)
    assert not r["references_truncated"] and r["analysis_status"] == "compared"
    assert r["reference_sentences"] == 2
    for docs in [[ref("Other. " * 500), ref("Target.")], [ref("Target."), ref("Other. " * 500)]]:
        r = engine.compare_documents("Target.", docs, use_semantic=False)
        assert r["overall_score"] == 100 and r["documents_compared"] == 2
        assert r["reference_sentences"] == 501


def test_reject_inverted_thresholds():
    with pytest.raises(ValueError):
        engine.compare_documents("text", [ref("text")], exact_threshold=.6, paraphrase_threshold=.7)


def test_source_ids_distinguish_same_name():
    r = engine.compare_documents("First unique phrase. Second distinct phrase.",
                                 [ref("First unique phrase.", uid="1"), ref("Second distinct phrase.", uid="2")], use_semantic=False)
    assert len(r["sources_summary"]) == 2


def test_long_sentence_chunking():
    chunks = engine.split_into_sentences("word " * 901)
    assert max(map(len, chunks)) <= engine.MAX_SENTENCE_CHARS
    assert sum(len(c.split()) for c in chunks) == 901


def test_names_citations_and_indic():
    assert engine.split_into_sentences("Dr. Rao measured rice yield. It rose.") == [
        "Dr. Rao measured rice yield.", "It rose."]
    assert len(engine.split_into_sentences("पहला वाक्य। दूसरा वाक्य।")) == 2
    assert engine.CITATION.search("As reported by Rao (2022).")
    assert engine.CITATION.search("An earlier finding [12, 15].")


def test_cache_reuses_reference_only(app, monkeypatch):
    from repository_manager import EmbeddingCache
    repo = app.extensions["repository"]
    uid = repo.register("cache", "example-password")
    calls = []

    class Model:
        def encode(self, texts, **kwargs):
            calls.append(texts)
            return np.ones((len(texts), 1))

    monkeypatch.setattr(engine, "get_sentence_transformer_model", Model)
    for _ in range(2):
        result = engine.compare_documents("Query.", repo.references(uid), cache=EmbeddingCache(repo.engine))
        assert result["engine"] == "hybrid"
    assert len(calls) == 4
    assert calls[-1] == ["Query."]


@pytest.mark.parametrize("text", ["వర్షం పంటలకు ఉపయోగపడుతుంది।", "आज तेज बारिश हुई।"])
def test_indic_document(text):
    r = engine.compare_documents(text, [ref(text)], use_semantic=False)
    assert r["overall_score"] == 100
    assert r["sentence_results"][0]["match_kind"] == "verbatim"
