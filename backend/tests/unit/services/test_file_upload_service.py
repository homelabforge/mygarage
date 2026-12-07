"""FileUploadService called directly, outside a route."""

import builtins
import errno
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException, UploadFile
from PIL import Image
from starlette.datastructures import Headers

from app.services import file_upload_service
from app.services.file_upload_service import FileUploadConfig, FileUploadService


def _config(base_dir: Path) -> FileUploadConfig:
    return FileUploadConfig(
        base_dir=base_dir,
        allowed_extensions={".pdf"},
        allowed_mimes={"application/pdf"},
        max_size_bytes=1024,
        verify_magic_bytes=False,
    )


def _pdf(filename: str | None) -> UploadFile:
    return UploadFile(
        file=BytesIO(b"%PDF-1.4 not much of a pdf"),
        filename=filename,
        headers=Headers({"content-type": "application/pdf"}),
    )


class TestNoFilename:
    async def test_a_named_file_saves(self, tmp_path: Path) -> None:
        result = await FileUploadService.upload_file(_pdf("manual.pdf"), _config(tmp_path))

        assert result.file_path.parent == tmp_path.resolve()
        assert result.file_path.suffix == ".pdf"
        assert result.content_type == "application/pdf"

    async def test_a_file_with_no_name_is_a_400_and_nothing_is_saved(self, tmp_path: Path) -> None:
        # FastAPI never builds an UploadFile without a name, but a direct caller
        # can, and Path(None) used to come back as a 500.
        with pytest.raises(HTTPException) as exc:
            await FileUploadService.upload_file(_pdf(None), _config(tmp_path))

        assert exc.value.status_code == 400
        assert list(tmp_path.iterdir()) == []


class _HalfWrite:
    """A file whose write lands half its bytes, then runs out of disk."""

    def __init__(self, handle: Any) -> None:
        self._handle = handle

    def __enter__(self) -> _HalfWrite:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._handle.close()

    def write(self, data: bytes) -> int:
        self._handle.write(data[: len(data) // 2])
        self._handle.flush()
        raise OSError(errno.ENOSPC, "No space left on device")


def _files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()]


class TestNothingLeftOnFailure:
    async def test_a_write_that_fails_partway_leaves_no_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def half_open(path: Any, mode: str = "r", *args: Any, **kwargs: Any) -> _HalfWrite:
            return _HalfWrite(builtins.open(path, mode, *args, **kwargs))

        monkeypatch.setattr(file_upload_service, "open", half_open, raising=False)

        with pytest.raises(HTTPException) as exc:
            await FileUploadService.upload_file(_pdf("manual.pdf"), _config(tmp_path))

        assert exc.value.status_code == 500
        assert _files(tmp_path) == []

    async def test_a_thumbnail_that_fails_leaves_no_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        png = BytesIO()
        Image.new("RGB", (4, 4), "red").save(png, format="PNG")
        png.seek(0)
        upload = UploadFile(
            file=png, filename="tire.png", headers=Headers({"content-type": "image/png"})
        )
        config = FileUploadConfig(
            base_dir=tmp_path,
            allowed_extensions={".png"},
            allowed_mimes={"image/png"},
            max_size_bytes=1024 * 1024,
            verify_magic_bytes=False,
            create_thumbnail=True,
        )

        def no_thumbnail(*_args: Any, **_kwargs: Any) -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(FileUploadService, "create_thumbnail", staticmethod(no_thumbnail))

        with pytest.raises(HTTPException) as exc:
            await FileUploadService.upload_file(upload, config)

        assert exc.value.status_code == 500
        assert _files(tmp_path) == []
