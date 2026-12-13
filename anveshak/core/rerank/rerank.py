"""The cross-encoder, and loading both models from files whose checksums are pinned."""

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any, Protocol

import structlog
from prometheus_client import Gauge
from tokenizers import Tokenizer

from anveshak.core.retrieval.embed import OnnxEmbedder, feed, prepare

_BATCH = 32
MODELS_LOADED = Gauge("anv_models_loaded", "Local models in use: 0, 1 or 2")
log = structlog.get_logger(__name__)


class Reranker(Protocol):
    version: str

    async def scores(self, query: str, passages: list[str]) -> list[float]: ...


class OnnxReranker:
    def __init__(self, session: Any, tokenizer: Tokenizer, version: str) -> None:
        prepare(tokenizer, 256)
        self.session, self.tokenizer, self.version = session, tokenizer, version

    async def scores(self, query: str, passages: list[str]) -> list[float]:
        """One logit per passage, in the order given."""
        return await asyncio.to_thread(self._score, [(query, passage) for passage in passages])

    def _score(self, pairs: list[tuple[str, str]]) -> list[float]:
        scores: list[float] = []
        for start in range(0, len(pairs), _BATCH):
            (logits, *_), _ = feed(self.session, self.tokenizer, pairs[start : start + _BATCH])
            scores.extend(float(score) for score in logits[:, 0])
        return scores


def file_sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _load(model_dir: Path, key: str, model: dict[str, Any], build: type) -> Any:
    import onnxruntime  # slow to import, and only needed when there are files to load

    paths = {entry["path"]: model_dir / key / entry["path"] for entry in model["files"]}
    for entry in model["files"]:
        if file_sha256(paths[entry["path"]]) != entry["sha256"]:
            raise ValueError(f"{key}/{entry['path']} does not match its pinned checksum")
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 2
    weights = next(path for name, path in paths.items() if name.endswith(".onnx"))
    session = onnxruntime.InferenceSession(str(weights), options, providers=["CPUExecutionProvider"])
    tokenizer = Tokenizer.from_file(str(next(p for n, p in paths.items() if n.endswith("tokenizer.json"))))
    digest = next(e["sha256"] for e in model["files"] if e["path"].endswith(".onnx"))
    return build(session, tokenizer, f"{model['repo'].rsplit('/', 1)[-1]}+{digest[:12]}")


def load_models(model_dir: Path, manifest: Path) -> tuple[OnnxEmbedder | None, OnnxReranker | None]:
    """A model that is missing, altered or unreadable is None: search then does without it and says so."""
    loaded: list[Any] = []
    for key, build in (("embedder", OnnxEmbedder), ("reranker", OnnxReranker)):
        try:
            model = json.loads(manifest.read_text(encoding="utf-8"))[key]
            loaded.append(_load(model_dir, key, model, build))
        # onnxruntime raises its own types, and none of them may stop the service
        except Exception as error:  # noqa: BLE001
            log.warning("model_not_loaded", model=key, error=str(error))
            loaded.append(None)
    MODELS_LOADED.set(sum(model is not None for model in loaded))
    return loaded[0], loaded[1]
