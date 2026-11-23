"""LocalStorage：原子写、键校验、零拷贝 materialize 与协议契约。"""
from __future__ import annotations

import io

import pytest

from finrag_saturn.adapters.storage.local import LocalStorage
from finrag_saturn.core.exceptions import NotFoundError, ProviderError
from finrag_saturn.core.protocols import StorageProvider


@pytest.fixture()
def storage(tmp_path) -> LocalStorage:
    return LocalStorage(tmp_path / "objects")


def test_backend_and_protocol(storage: LocalStorage) -> None:
    assert storage.backend == "local"
    assert isinstance(storage, StorageProvider)
    assert storage.root.is_dir()


def test_root_not_usable_raises_provider_error(tmp_path) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(ProviderError):
        LocalStorage(blocker)


def test_put_open_exists_delete_roundtrip(storage: LocalStorage) -> None:
    key = "finrag/ab/abc"
    storage.put(key, io.BytesIO(b"hello"), content_type="text/plain")
    assert storage.exists(key) is True
    with storage.open(key) as handle:
        assert handle.read() == b"hello"
    assert (storage.root / key).is_file()

    storage.delete(key)
    assert storage.exists(key) is False
    storage.delete(key)  # 幂等删除
    with pytest.raises(NotFoundError):
        storage.open(key)


def test_put_same_key_is_idempotent(storage: LocalStorage) -> None:
    storage.put("k/x", io.BytesIO(b"first"))
    storage.put("k/x", io.BytesIO(b"second"))
    with storage.open("k/x") as handle:
        assert handle.read() == b"first"


def test_put_failure_cleans_partial_file(storage: LocalStorage) -> None:
    class BrokenReader:
        def read(self, size: int = -1) -> bytes:
            raise OSError("disk gone")

    with pytest.raises(ProviderError):
        storage.put("k/broken", BrokenReader())  # type: ignore[arg-type]
    assert not storage.exists("k/broken")
    leftovers = [p for p in storage.root.rglob("*.part")]
    assert leftovers == []


@pytest.mark.parametrize(
    "key",
    [
        "",
        "/etc/passwd",
        "C:/windows/system32",
        "C:relative.txt",
        "a\\b.txt",
        "a/../b.txt",
        "../escape.txt",
        "a//b.txt",
        "./a.txt",
    ],
)
def test_rejects_illegal_keys(storage: LocalStorage, key: str) -> None:
    with pytest.raises(ProviderError):
        storage.put(key, io.BytesIO(b"x"))


def test_materialize_is_zero_copy_and_keeps_file(storage: LocalStorage, tmp_path) -> None:
    storage.put("finrag/cd/report", io.BytesIO(b"payload"))
    dest = tmp_path / "downloads"
    with storage.materialize("finrag/cd/report", dest, filename="../../恶意.txt") as path:
        # Local 零拷贝：直接给出存储路径，filename 不参与解析。
        assert path == (storage.root / "finrag/cd/report").resolve()
        assert path.read_bytes() == b"payload"
    assert path.is_file()
    assert not dest.exists()


def test_materialize_missing_raises_not_found(storage: LocalStorage, tmp_path) -> None:
    with pytest.raises(NotFoundError):
        with storage.materialize("missing", tmp_path / "x"):
            pass


def test_check_ready_recreates_root(tmp_path) -> None:
    root = tmp_path / "objects"
    storage = LocalStorage(root)
    root.rmdir()
    storage.check_ready()
    assert root.is_dir()
