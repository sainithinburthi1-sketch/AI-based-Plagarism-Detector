"""Keep the quantized vocabulary on disk and gather only the requested rows."""
import base64
import hashlib
import json
import sys
from pathlib import Path
from urllib.request import urlopen

import onnx
from onnx import TensorProto, helper, numpy_helper
from sentencepiece import sentencepiece_model_pb2 as sp

revision = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"
root = Path(sys.argv[1])
root.mkdir(exist_ok=True, parents=True)
base = f"https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/resolve/{revision}/"


def fetch(name, checksum):
    path = root / Path(name).name
    if not path.exists():
        with urlopen(base+name, timeout=180) as resp:
            path.write_bytes(resp.read())
    if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
        raise RuntimeError(f"Checksum mismatch for {name}")
    return path


path = fetch("onnx/model_quint8_avx2.onnx","98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f")
vocab = fetch("tokenizer.json","2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8")
model = onnx.load(path)
graph = model.graph
weight = next(i for i in graph.initializer if i.name == "embeddings.word_embeddings.weight_quantized")
gather, = [n for n in graph.node if weight.name in n.input]
assert gather.op_type == "Gather" and list(weight.dims) == [250037,384]
numpy_helper.to_array(weight).tofile(root/"words.bin")
graph.input.append(helper.make_tensor_value_info(gather.output[0], TensorProto.UINT8, ["batch_size","sequence_length",384]))
graph.node.remove(gather)
graph.initializer.remove(weight)
onnx.checker.check_model(model)
onnx.save(model,root/"encoder.onnx")

# Reconstruct the pinned Unigram tokenizer with SentencePiece's compact runtime.
source = json.loads(vocab.read_text())
spec = sp.ModelProto()
spec.normalizer_spec.precompiled_charsmap = base64.b64decode(source["normalizer"]["precompiled_charsmap"])
spec.trainer_spec.unk_id = 3
spec.trainer_spec.bos_id = 0
spec.trainer_spec.eos_id = 2
spec.trainer_spec.pad_id = 1
for i,(token,score) in enumerate(source["model"]["vocab"]):
    spec.pieces.add(piece=token,score=score,type=2 if i==3 else 3 if i<3 else 1)
(root/"tokens.model").write_bytes(spec.SerializeToString())
