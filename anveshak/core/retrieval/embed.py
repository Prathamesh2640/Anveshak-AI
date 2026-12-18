"""Text to vectors with multilingual-e5-small on ONNX Runtime. No PyTorch, and no text leaves the machine."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

import numpy as np
from tokenizers import Tokenizer

DIMENSIONS = 384
_BATCH = 32
MODEL_CALLS = 2  # at once in one model: more would only slow each of them


class Embedder(Protocol):
    version: str

    async def queries(self, texts: list[str]) -> np.ndarray: ...

    def whole(self, query: str) -> bool:
        """False when the model would not read all of a query: two that differ past there get one vector."""
        ...

    async def passages(self, texts: list[str]) -> np.ndarray: ...


def _as_query(text: str) -> str:
    return f"query: {text}"  # what the model was trained to see


def feed(session: Any, tokenizer: Tokenizer, batch: list[Any]) -> tuple[list[np.ndarray], np.ndarray]:
    """The model's output for one padded batch, and the mask that says which tokens are real."""
    encoded = tokenizer.encode_batch(batch)
    ids = np.array([e.ids for e in encoded], dtype=np.int64)
    mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
    feeds = {"input_ids": ids, "attention_mask": mask}
    if any(i.name == "token_type_ids" for i in session.get_inputs()):
        feeds["token_type_ids"] = np.array([e.type_ids for e in encoded], dtype=np.int64)
    return session.run(None, feeds), mask


def prepare(tokenizer: Tokenizer, max_length: int) -> None:
    pad = tokenizer.token_to_id("<pad>") or 0  # the mask hides padding, so only XLM-R's id differs
    tokenizer.enable_truncation(max_length)
    tokenizer.enable_padding(pad_id=pad)


class OnnxEmbedder:
    def __init__(self, session: Any, tokenizer: Tokenizer, version: str) -> None:
        prepare(tokenizer, 512)
        self.session, self.tokenizer, self.version = session, tokenizer, version
        # its own threads: a caller who gives up does not stop the thread, so the limit is on threads
        self._threads = ThreadPoolExecutor(MODEL_CALLS)

    async def queries(self, texts: list[str]) -> np.ndarray:
        return await self._in_thread([_as_query(text) for text in texts])

    def whole(self, query: str) -> bool:
        return not self.tokenizer.encode(_as_query(query)).overflowing

    async def passages(self, texts: list[str]) -> np.ndarray:
        return await self._in_thread([f"passage: {text}" for text in texts])

    async def _in_thread(self, texts: list[str]) -> np.ndarray:
        return await asyncio.get_running_loop().run_in_executor(self._threads, self._embed, texts)

    def _embed(self, texts: list[str]) -> np.ndarray:
        vectors = [np.zeros((0, DIMENSIONS), dtype=np.float32)]
        for start in range(0, len(texts), _BATCH):
            (hidden, *_), mask = feed(self.session, self.tokenizer, texts[start : start + _BATCH])
            weights = mask[..., None].astype(np.float32)
            mean = (hidden * weights).sum(axis=1) / weights.sum(axis=1)
            vectors.append(mean / np.linalg.norm(mean, axis=1, keepdims=True))
        return np.concatenate(vectors).astype(np.float32)
