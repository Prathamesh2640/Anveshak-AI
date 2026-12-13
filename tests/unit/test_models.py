"""The ONNX wrappers, on a fake session and a tokenizer built in memory: no model file is needed."""

import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pytest
from structlog.testing import capture_logs
from tokenizers import Tokenizer, models, pre_tokenizers

from anveshak.core.rerank.rerank import OnnxReranker, load_models
from anveshak.core.retrieval.embed import OnnxEmbedder

VOCAB = {word: i for i, word in enumerate(["[PAD]", "[UNK]", "query", "passage", ":", "sql", "a", "b"])}


def tokenizer():
    built = Tokenizer(models.WordLevel(VOCAB, unk_token="[UNK]"))
    built.pre_tokenizer = pre_tokenizers.Whitespace()
    return built


class Session:
    """Stands in for onnxruntime: hidden states made of the token ids, a logit of one per real token."""

    def __init__(self, logits=False):
        self.logits, self.seen = logits, []

    def get_inputs(self):
        return [SimpleNamespace(name=name) for name in ("input_ids", "attention_mask", "token_type_ids")]

    def run(self, outputs, feeds):
        ids, mask = feeds["input_ids"], feeds["attention_mask"]
        assert ids.dtype == np.int64 and feeds["token_type_ids"].shape == ids.shape
        self.seen.append(ids)
        if self.logits:
            return [mask.sum(axis=1, keepdims=True).astype(np.float32)]
        hidden = np.zeros((*ids.shape, 384), dtype=np.float32)
        hidden[..., 0] = np.where(mask == 1, ids, 1000)  # padding would show if it were counted
        hidden[..., 1] = 1
        return [hidden]


async def test_text_is_prefixed_and_padding_is_left_out_of_the_mean():
    session = Session()
    embedder = OnnxEmbedder(session, tokenizer(), "v")

    alone = await embedder.queries(["sql"])
    padded = await embedder.queries(["sql", "a b a b a b"])
    await embedder.passages(["sql"])

    assert np.allclose(alone[0], padded[0])
    assert padded.shape == (2, 384) and padded.dtype == np.float32
    assert np.allclose(np.linalg.norm(padded, axis=1), 1)
    assert session.seen[0][0][:2].tolist() == [VOCAB["query"], VOCAB[":"]]
    assert session.seen[-1][0][:2].tolist() == [VOCAB["passage"], VOCAB[":"]]


async def test_no_text_gives_no_vectors_and_calls_nothing():
    session = Session()

    assert (await OnnxEmbedder(session, tokenizer(), "v").passages([])).shape == (0, 384)
    assert await OnnxReranker(session, tokenizer(), "v").scores("sql", []) == []
    assert session.seen == []


async def test_pairs_are_scored_in_batches_and_cut_to_length():
    session = Session(logits=True)
    passages = ["sql"] * 69 + ["a " * 1000]

    scores = await OnnxReranker(session, tokenizer(), "v").scores("sql", passages)

    assert [len(ids) for ids in session.seen] == [32, 32, 6]
    assert session.seen[-1].shape[1] == 256
    assert len(scores) == 70 and scores[0] == 2 and scores[-1] == 256


def manifest(tmp_path, content: bytes, digest: str | None):
    files = [{"path": name, "bytes": len(content), "sha256": digest} for name in ("m.onnx", "tokenizer.json")]
    for key in ("embedder", "reranker"):
        (tmp_path / key).mkdir()
        for entry in files:
            (tmp_path / key / entry["path"]).write_bytes(content)
    path = tmp_path / "manifest.json"
    model = {"repo": "owner/name", "revision": "r", "files": files}
    path.write_text(json.dumps({"embedder": model, "reranker": model}), encoding="utf-8")
    return path


@pytest.mark.parametrize("digest", [None, "0" * 64, hashlib.sha256(b"not a model").hexdigest()])
def test_a_missing_wrong_or_broken_file_means_no_model_and_no_crash(tmp_path, digest):
    path = manifest(tmp_path, b"not a model", digest)  # even the right hash cannot make junk load

    with capture_logs() as logs:
        assert load_models(tmp_path, path) == (None, None)
    refused_by_checksum = ["pinned checksum" in entry["error"] for entry in logs]
    assert [entry["event"] for entry in logs] == ["model_not_loaded"] * 2
    assert refused_by_checksum == [digest != hashlib.sha256(b"not a model").hexdigest()] * 2
    assert load_models(tmp_path / "nowhere", path) == (None, None)
    assert load_models(tmp_path, tmp_path / "no-manifest.json") == (None, None)
