"""Measure pairwise paraphrase screening on genuine GLUE/MRPC labels.

MRPC labels paraphrase equivalence, not misconduct. This benchmark does not
evaluate plagiarism coverage, web search, citation handling, or document scores.
Data is fetched separately; raw corpus files are not distributed in this repo.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import os

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, balanced_accuracy_score, confusion_matrix, precision_recall_fscore_support, f1_score
from plagiarism_engine import MODEL_REVISION, normalize, compute_tfidf_similarity

DATASET_REVISION = "bcdcba79d07bc864c1c254ccfcedcce55bcc9a8c"
MODEL = "sentence-transformers/all-MiniLM-L6-v2"
HASHES = {"validation": "33c007dbf5bfa8463d87a13e6226df8c0fcf2596c2cd39d0f3bb79754e00f50f",
          "test": "a623ed1cbdf445b11f8e249acbf649d7d3a5ee58c918554c40cbd8307e488693"}


def dataset(split, directory):
    import requests
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"mrpc-{split}.parquet"
    if not path.exists():
        url = f"https://huggingface.co/datasets/nyu-mll/glue/resolve/{DATASET_REVISION}/mrpc/{split}-00000-of-00001.parquet"
        response = requests.get(url, timeout=(20, 90))
        response.raise_for_status()
        path.write_bytes(response.content)
    if hashlib.sha256(path.read_bytes()).hexdigest() != HASHES[split]:
        raise RuntimeError(f"Dataset checksum mismatch: {path}")
    frame = pd.read_parquet(path)
    if not frame.label.isin([0, 1]).all():
        raise RuntimeError("Dataset labels unavailable")
    return frame


def scores(frame, model):
    a, b = frame.sentence1.tolist(), frame.sentence2.tolist()
    lexical = np.array([float(compute_tfidf_similarity([x], [y])[0,0]) for x, y in zip(a,b)])
    exact = np.array([normalize(x) == normalize(y) for x,y in zip(a,b)])
    if model is None:
        semantic = None
    else:
        em = model.encode(a+b, batch_size=64, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)
        semantic = np.clip(np.sum(em[:len(a)] * em[len(a):],axis=1),0,1)
    return lexical, semantic, exact


def predict(scored, threshold, mode):
    lexical, semantic, exact = scored
    predicted = exact | (lexical >= .88) | (lexical >= threshold)
    if mode == "hybrid":
        predicted = predicted | (semantic >= threshold)
    return predicted.astype(int)


def metrics(y, pred):
    p,r,f,_ = precision_recall_fscore_support(y,pred,average="binary",zero_division=0)
    tn,fp,fn,tp = confusion_matrix(y,pred,labels=[0,1]).ravel()
    return {"accuracy": round(float(accuracy_score(y,pred)),4),"precision":round(float(p),4),
            "recall":round(float(r),4),"f1":round(float(f),4),
            "macro_f1":round(float(f1_score(y,pred,average="macro")),4),
            "balanced_accuracy":round(float(balanced_accuracy_score(y,pred)),4),
            "true_negative":int(tn),"false_positive":int(fp),"false_negative":int(fn),"true_positive":int(tp)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir",type=Path,default=Path("evaluation"))
    parser.add_argument("--model-path",default=None,help="Optional local copy of pinned model")
    parser.add_argument("--lexical-only",action="store_true")
    parser.add_argument("--output",type=Path,default=Path("evaluation/mrpc_results.json"))
    args=parser.parse_args()
    model=None
    if not args.lexical_only:
        import torch
        torch.set_num_threads(min(4,os.cpu_count() or 1))
        from sentence_transformers import SentenceTransformer
        model=SentenceTransformer(args.model_path or MODEL,device="cpu",**({} if args.model_path else {"revision":MODEL_REVISION}))
    validation, test=dataset("validation",args.data_dir),dataset("test",args.data_dir)
    print("Computing validation pairs:",len(validation),flush=True)
    v=scores(validation,model)
    print("Computing held-out test pairs:",len(test),flush=True)
    t=scores(test,model)
    report={"dataset":"GLUE/MRPC (Microsoft Research Paraphrase Corpus)","dataset_revision":DATASET_REVISION,
            "model":MODEL if model else None,"model_revision":MODEL_REVISION if model else None,
            "task":"Binary pairwise paraphrase equivalence, not plagiarism detection",
            "validation_pairs":len(validation),"validation_positive":int(validation.label.sum()),
            "test_pairs":len(test),"test_positive":int(test.label.sum()),"threshold_selection":"Macro-F1 on validation; evaluated once on held-out test",
            "near_copy_threshold":.88,"results":{}}
    for mode in ["tfidf"] + (["hybrid"] if model else []):
        choices=[round(i/100,2) for i in range(40,88)]
        threshold=max(choices,key=lambda x:(f1_score(validation.label,predict(v,x,mode),average="macro"),-abs(x-.68)))
        report["results"][mode]={"default_threshold":.68,"default_test":metrics(test.label,predict(t,.68,mode)),
                                 "calibrated_threshold":threshold,"validation":metrics(validation.label,predict(v,threshold,mode)),
                                 "calibrated_test":metrics(test.label,predict(t,threshold,mode))}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report,indent=2),flush=True)

if __name__=="__main__":main()
