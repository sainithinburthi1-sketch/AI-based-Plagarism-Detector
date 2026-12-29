"""Small deterministic document regression set. No claim of population accuracy."""
import json
import os
import sys
from pathlib import Path
from time import perf_counter
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from plagiarism_engine import compare_documents, get_sentence_transformer_model, split_into_sentences

bike = "A child is riding a bicycle."
weather = "The weather station measures wind speed every hour."
sea = "A fishing boat sailed out of the harbour."
rain = "Heavy rain flooded the city streets."
sources = [{"name": "sports", "text": bike}, {"name": "climate", "text": weather+" "+rain}]
cases = [
    ("copied", weather+" "+rain, [1,1]),
    ("rewritten", "A young kid is riding a bike. Intense rainfall left the streets of the city underwater.", [1,1]),
    ("unrelated", sea+" The bakery closes at six.", [0,0]),
    ("partial", sea+" "+bike, [0,1]),
    ("citation", "The weather station measures wind speed every hour [3].", [1]),
    ("multi-source", bike+" "+weather, [1,1]),
    ("topic overlap", "The weather station was sold at auction.", [0]),
    ("large library", sea+" "+rain, [0,1]),
]


def run():
    model = get_sentence_transformer_model()
    if model is None:
        raise RuntimeError("A working encoder is required")
    output = {}
    for mode in ["lexical", "encoder", "hybrid"]:
        summary = {}
        start = perf_counter()
        for name, text, truth in cases:
            docs = sources
            if name == "large library":
                docs = [{"name":"filler", "text":"The city museum is closed. "*501}] + sources
            if mode == "encoder":
                queries = split_into_sentences(text)
                refs = [s for d in docs for s in split_into_sentences(d["text"])]
                embeddings = model.encode(queries+refs, normalize_embeddings=True, convert_to_numpy=True)
                pred = ((embeddings[:len(queries)] @ embeddings[len(queries):].T).max(1) >= .74).astype(int).tolist()
            else:
                scan = compare_documents(text, docs, use_semantic=mode=="hybrid")
                if mode == "hybrid":
                    assert scan["engine"] == "hybrid"
                pred = [int(s["status"] in ("exact", "paraphrased")) for s in scan["sentence_results"]]
            assert len(pred) == len(truth)
            summary[name] = pred == truth
        output[mode] = {"elapsed_seconds":round(perf_counter()-start,3), "cases":summary,
                        "passed":sum(summary.values())}
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    run()
