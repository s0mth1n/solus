"""Optional local embedding lane (benchmark B3).

all-MiniLM-L6-v2 exported to ONNX, running on-device via onnxruntime.
Everything here is optional: with no model or no onnxruntime the module
reports unavailable and every caller falls back to FTS recall.

The model is never bundled or auto-downloaded (owner rule: no surprise
network fetches). The owner downloads it once from HuggingFace
(sentence-transformers/all-MiniLM-L6-v2 -> onnx/model.onnx +
tokenizer.json) into one of the model dirs, or points
STICK_EMBED_MODEL at it.

Idea: every serious local-memory agent pairs lexical recall with a
vector lane (surveyed memory rebuild step 5 deliberately shipped FTS
only; B3 closes that gap). Code here is original.
"""

from __future__ import annotations

import json
import math
import os
import re

DIMS = 384
MAX_TOKENS = 128

_session = None
_vocab = None
_model_path: str | None = None
_checked = False
_ok = False


def _model_dir(data_dir: str | None = None) -> str | None:
    global _model_path
    if _model_path:
        return _model_path
    cands = []
    env = os.environ.get("STICK_EMBED_MODEL")
    if env:
        cands.append(env)
    if data_dir:
        cands.append(os.path.join(data_dir, "models",
                                  "all-MiniLM-L6-v2"))
    cands.append(os.path.expanduser(
        "~/.local/share/stick/models/all-MiniLM-L6-v2"))
    for d in cands:
        if os.path.isfile(os.path.join(d, "model.onnx")) and \
                os.path.isfile(os.path.join(d, "tokenizer.json")):
            _model_path = d
            return d
    return None


def set_model_dir(path: str | None) -> None:
    """Explicit override (config, tests). None re-enables discovery."""
    global _model_path, _session, _vocab, _checked, _ok
    _model_path = path
    _session = None
    _vocab = None
    _checked = False
    _ok = False


def _load(data_dir: str | None = None):
    global _session, _vocab, _checked, _ok
    if _checked:
        return _ok
    _checked = True
    d = _model_dir(data_dir)
    if not d:
        return False
    try:
        import onnxruntime
    except ImportError:
        return False
    try:
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 2
        _session = onnxruntime.InferenceSession(
            os.path.join(d, "model.onnx"), sess_options=opts,
            providers=["CPUExecutionProvider"])
        with open(os.path.join(d, "tokenizer.json")) as f:
            _vocab = json.load(f)["model"]["vocab"]
        _ok = True
    except Exception:
        _session = None
        _vocab = None
    return _ok


def available(data_dir: str | None = None) -> bool:
    return _load(data_dir)


_BASIC_RE = re.compile(r"[a-z0-9]+|[^\s]", re.I)


def _tokenize(text: str) -> list[int]:
    """WordPiece over the model vocab: lowercase, split words and
    punctuation, greedy longest match with ## continuations."""
    vocab = _vocab
    ids = [vocab.get("[CLS]", 101)]
    for word in _BASIC_RE.findall(text.lower())[:MAX_TOKENS]:
        if len(ids) >= MAX_TOKENS - 1:
            break
        if word in vocab:
            ids.append(vocab[word])
            continue
        pieces = []
        start = 0
        ok = True
        while start < len(word):
            end = len(word)
            cur = None
            while end > start:
                piece = word[start:end] if start == 0 else \
                    "##" + word[start:end]
                if piece in vocab:
                    cur = vocab[piece]
                    break
                end -= 1
            if cur is None:
                ok = False
                break
            pieces.append(cur)
            start = end
        if ok:
            ids.extend(pieces)
        else:
            ids.append(vocab.get("[UNK]", 100))
        if len(ids) >= MAX_TOKENS - 1:
            ids = ids[:MAX_TOKENS - 1]
            break
    ids.append(vocab.get("[SEP]", 102))
    return ids


def embed(texts: list[str], data_dir: str | None = None
          ) -> list[list[float]] | None:
    """One 384-d vector per text, mean-pooled and L2-normalised.
    None when the lane is unavailable."""
    if not texts or not _load(data_dir):
        return None
    try:
        import numpy as np
    except ImportError:
        return None
    try:
        batch_ids = [_tokenize(t[:2000]) for t in texts]
        n = max(len(t) for t in batch_ids)
        input_ids = np.zeros((len(batch_ids), n), dtype=np.int64)
        mask = np.zeros((len(batch_ids), n), dtype=np.int64)
        for i, ids in enumerate(batch_ids):
            input_ids[i, :len(ids)] = ids
            mask[i, :len(ids)] = 1
        feeds = {"input_ids": input_ids, "attention_mask": mask}
        names = {i.name for i in _session.get_inputs()}
        if "token_type_ids" in names:
            feeds["token_type_ids"] = np.zeros_like(input_ids)
        out = _session.run(None, feeds)[0]  # (B, T, 384) hidden states
        m = mask[..., None].astype(np.float32)
        pooled = (out * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
        norm = np.linalg.norm(pooled, axis=1, keepdims=True)
        pooled = pooled / np.clip(norm, 1e-9, None)
        return [[float(x) for x in row] for row in pooled]
    except Exception:
        return None


def cosine(a: list[float], b: list[float]) -> float:
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / math.sqrt(na * nb)
