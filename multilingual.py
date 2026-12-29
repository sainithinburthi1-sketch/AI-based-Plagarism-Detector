"""Small-batch multilingual MiniLM for memory-constrained deployments."""
from pathlib import Path

import numpy as np


class MultilingualEncoder:
    def __init__(self, directory):
        import onnxruntime as ort
        import sentencepiece as sp
        root = Path(directory)
        self.tokenizer = sp.SentencePieceProcessor(model_file=str(root/"tokens.model"))
        self.words = root/"words.bin"
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 1
        opts.enable_cpu_mem_arena = opts.enable_mem_pattern = False
        self.session = ort.InferenceSession(str(root/"encoder.onnx"), sess_options=opts,
                                            providers=["CPUExecutionProvider"])
        self.inputs = {item.name for item in self.session.get_inputs()}

    def encode(self, texts, **kwargs):
        chunks = []
        for start in range(0, len(texts), 4):
            batch = [[0, *self.tokenizer.encode(t)[:126], 2] for t in texts[start:start+4]]
            ids = np.full((len(batch), max(map(len,batch))), 1, dtype=np.int64)
            for i, tokens in enumerate(batch):
                ids[i, :len(tokens)] = tokens
            mask = (ids != 1).astype(np.int64)
            # Each small read releases its mapping before inference.
            table = np.memmap(self.words, dtype=np.uint8, mode="r", shape=(250037,384))
            vectors = np.asarray(table[ids])
            del table
            inputs = {"input_ids":ids, "attention_mask":mask, "token_type_ids":np.zeros_like(ids),
                      "/embeddings/word_embeddings/Gather_output_0_quantized":vectors}
            hidden = self.session.run(None,{k:inputs[k] for k in self.inputs})[0]
            pooled = (hidden * mask[:,:,None].astype(np.float32)).sum(axis=1)
            chunks.append(pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True),1e-12))
        return np.concatenate(chunks)
