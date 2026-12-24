"""CPU-friendly ONNX inference for the same pinned MiniLM encoder."""
from pathlib import Path
import numpy as np


class OnnxMiniLM:
    def __init__(self, model_dir):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        root = Path(model_dir)
        self.tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False
        options.enable_mem_pattern = False
        self.session = ort.InferenceSession(str(root / "model.onnx"),
                                            sess_options=options,
                                            providers=["CPUExecutionProvider"])
        self.inputs = {item.name for item in self.session.get_inputs()}

    def encode(self, texts, batch_size=8, normalize_embeddings=True, **kwargs):
        batches = []
        size = min(max(1, batch_size), 8)
        for start in range(0, len(texts), size):
            tokens = self.tokenizer.encode_batch(list(texts[start:start + size]))
            masks = np.array([item.attention_mask for item in tokens], dtype=np.int64)
            data = {
                "input_ids": np.array([item.ids for item in tokens], dtype=np.int64),
                "attention_mask": masks,
                "token_type_ids": np.array([item.type_ids for item in tokens], dtype=np.int64),
            }
            hidden = self.session.run(None, {k: v for k, v in data.items() if k in self.inputs})[0]
            mask = masks[:, :, None].astype(np.float32)
            embeddings = (hidden * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1)
            if normalize_embeddings:
                embeddings /= np.maximum(np.linalg.norm(embeddings, axis=1, keepdims=True), 1e-12)
            batches.append(embeddings)
        return np.concatenate(batches, axis=0) if batches else np.empty((0, 384), dtype=np.float32)
