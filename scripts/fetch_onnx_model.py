"""Retrieve the pinned, quantized MiniLM model during the deployment build."""
import hashlib
from pathlib import Path
import sys
from urllib.request import urlopen

REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
BASE = f"https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/{REVISION}/"
FILES = {
    "tokenizer.json": ("tokenizer.json", "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037"),
    "onnx/model_quint8_avx2.onnx": ("model.onnx", "b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21"),
}
target = Path(sys.argv[1])
target.mkdir(parents=True, exist_ok=True)
for upstream, (filename, expected) in FILES.items():
    with urlopen(BASE + upstream, timeout=120) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != expected:
        raise RuntimeError(f"Checksum mismatch: {upstream}")
    (target / filename).write_bytes(data)
    print(f"Verified {filename}", flush=True)
