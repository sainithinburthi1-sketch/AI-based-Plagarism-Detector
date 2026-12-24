"""Opt-in integration smoke check using the real pretrained model."""
import os
import pytest
from plagiarism_engine import compare_documents


@pytest.mark.skipif(os.getenv("RUN_SEMANTIC_TEST") != "1", reason="Requires the pretrained model")
def test_real_model_detects_paraphrase():
    data = compare_documents("A child is riding a bicycle.",
        [{"id":"demo","name":"demo","text":"A young kid is riding a bike.","type":"local"}])
    assert data["engine"] == "hybrid"
    assert data["sentence_results"][0]["match_kind"] == "semantic_similarity"
