"""`python -m scripts.models`: nothing is downloaded without a yes, and only the expected bytes are kept."""

import hashlib
import json

import httpx
import pytest

from scripts.models import check, fetch

CONTENT = b"weights"
DIGEST = hashlib.sha256(CONTENT).hexdigest()
SIZE = len(CONTENT)


def setup(tmp_path, digest=None, size=SIZE):
    model = {
        "repo": "owner/name",
        "revision": "abc",
        "files": [{"path": "onnx/m.onnx", "bytes": size, "sha256": digest}],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"embedder": model}), encoding="utf-8")
    asked: list[str] = []

    def serve(request):
        asked.append(str(request.url))
        return httpx.Response(200, content=CONTENT)

    return path, tmp_path / "models", asked, httpx.MockTransport(serve)


def test_without_a_yes_nothing_is_asked_for(tmp_path):
    path, models, asked, transport = setup(tmp_path)

    assert fetch(path, models, ask=lambda _: "no", transport=transport) == 1
    assert asked == [] and not models.exists()


def test_a_yes_downloads_the_pinned_revision_and_records_its_hash(tmp_path):
    path, models, asked, transport = setup(tmp_path)

    assert fetch(path, models, ask=lambda _: "yes", transport=transport) == 0
    assert asked == ["https://huggingface.co/owner/name/resolve/abc/onnx/m.onnx"]
    assert (models / "embedder" / "onnx" / "m.onnx").read_bytes() == CONTENT
    assert json.loads(path.read_text(encoding="utf-8"))["embedder"]["files"][0]["sha256"] == DIGEST
    assert check(path, models) == 0


@pytest.mark.parametrize("digest, size", [("0" * 64, len(CONTENT)), (DIGEST, 3)])
def test_a_file_that_is_not_what_was_pinned_is_removed(tmp_path, digest, size):
    path, models, _, transport = setup(tmp_path, digest, size)

    assert fetch(path, models, ask=lambda _: "yes", transport=transport) == 1
    assert [p for p in models.rglob("*") if p.is_file()] == []


def test_check_fails_on_a_changed_or_missing_file(tmp_path):
    path, models, _, transport = setup(tmp_path)
    assert check(path, models) == 1
    fetch(path, models, ask=lambda _: "yes", transport=transport)

    (models / "embedder" / "onnx" / "m.onnx").write_bytes(b"tampered")

    assert check(path, models) == 1
