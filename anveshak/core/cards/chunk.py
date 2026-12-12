"""Page text cut into overlapping pieces small enough to embed and to cite."""

from dataclasses import dataclass

CHUNK_WORDS = 190  # about 256 tokens
OVERLAP = 0.12


@dataclass(frozen=True)
class Chunk:
    ord: int
    text: str


def chunk(text: str, words: int = CHUNK_WORDS, overlap: float = OVERLAP) -> list[Chunk]:
    found: list[str] = []
    breaks: set[int] = set()  # word positions where a paragraph ends
    for paragraph in text.split("\n\n"):
        found += paragraph.split()
        breaks.add(len(found))

    chunks: list[Chunk] = []
    shared, start = int(words * overlap), 0
    while start < len(found):
        end = min(start + words, len(found))
        if end < len(found):  # end at a paragraph when one ends in the last fifth
            end = next((b for b in range(end, start + int(words * 0.8), -1) if b in breaks), end)
        chunks.append(Chunk(len(chunks), " ".join(found[start:end])))
        if end == len(found):
            break
        start = end - shared
    return chunks
