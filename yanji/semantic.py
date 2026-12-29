"""Optional, local-only BGE reranking. The model is pinned and never fetched at runtime."""

import hashlib
import os
from functools import lru_cache
from pathlib import Path

from .contracts import Unavailable

REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
FILES = {
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    "onnx/model_quantized.onnx": "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
}


def checked(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


@lru_cache(maxsize=1)
def encoder():
    root = os.getenv("YANJI_EMBEDDINGS")
    if not root:
        raise Unavailable("未配置本地 BGE 模型")
    try:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        for name, expected in FILES.items():
            if checked(Path(root) / Path(name).name) != expected:
                raise Unavailable("BGE 模型版本不匹配")
        tokenizer = Tokenizer.from_file(str(Path(root) / "tokenizer.json"))
        tokenizer.enable_padding()
        tokenizer.enable_truncation(max_length=384)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        session = ort.InferenceSession(
            str(Path(root) / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"]
        )
    except (ImportError, OSError) as exc:
        raise Unavailable("未安装检索依赖或模型文件") from exc

    def embed(texts):
        batch = tokenizer.encode_batch(texts)
        keys = {
            "input_ids": "ids",
            "attention_mask": "attention_mask",
            "token_type_ids": "type_ids",
        }
        inputs = {
            k: np.asarray([getattr(b, a) for b in batch], dtype=np.int64) for k, a in keys.items()
        }
        vectors = session.run(None, inputs)[0][:, 0, :]
        return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-8)

    return embed


def fuse(docs, query, lexical):
    """Reciprocal rank fusion with a small-corpus floor on dense-only additions."""
    if not docs:
        return []
    embed = encoder()
    vector = embed(["为这个句子生成表示以用于检索相关文章：" + query])[0]
    scores = []
    for i in range(0, len(docs), 8):
        vectors = embed([d["title"] + " " + d["text"] for d in docs[i : i + 8]])
        scores.extend((vectors @ vector).tolist())
    lex = {id(d): 1 / (5 + i) for i, d in enumerate(lexical)}
    fused = []
    for i, k in enumerate(sorted(range(len(docs)), key=lambda j: -scores[j])):
        doc = docs[k]
        base = lex.get(id(doc), 0)
        # Cosine values are model dependent. A high lexical score still keeps rare identifiers.
        if not base and (i >= 3 or scores[k] < 0.58 or scores[k] < max(scores) - 0.09):
            continue
        dense = 1 / (5 + i) if scores[k] >= 0.45 else 0
        fused.append((base + dense, doc))
    return [d for _, d in sorted(fused, key=lambda x: -x[0])]
