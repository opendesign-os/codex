import asyncio
import shutil
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import IO, Annotated, Any, Final, cast
from uuid import UUID

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from langgraph_sdk import get_client
from langgraph_sdk.errors import NotFoundError
from langgraph_sdk.schema import Assistant as Record

from agent.config import Sandbox
from agent.files import Invalid, change, check, source

LIMIT: Final = 1 << 30

app = FastAPI(title="agent")
client = get_client()


@app.post("/assistants/{assistant_id}/files", status_code=201, tags=["Assistants"])
async def upload(
    assistant_id: UUID,
    uploads: Annotated[list[UploadFile], File(alias="files")],
    path: Annotated[str, Form()] = "",
) -> dict[str, list[str]]:
    def edit(tree: Path) -> list[str]:
        target = _inside(tree, tree / path)
        written = [item for upload in uploads for item in _store(upload.file, upload.filename or "", target)]
        return sorted({item.relative_to(tree).as_posix() for item in written})

    return {"files": await _change(assistant_id, edit)}


@app.get("/assistants/{assistant_id}/files", tags=["Assistants"])
async def index(assistant_id: UUID, path: str = "") -> dict[str, list[dict[str, Any]]]:
    tree = source((await _find(assistant_id))["assistant_id"]).resolve()
    base = _inside(tree, tree / path)
    found = sorted(item for item in base.rglob("*") if item.is_file()) if base.is_dir() else [base] * base.is_file()
    return {"files": [{"path": item.relative_to(tree).as_posix(), "size": item.stat().st_size} for item in found]}


@app.get("/assistants/{assistant_id}/files/{path:path}", tags=["Assistants"])
async def download(assistant_id: UUID, path: str) -> FileResponse:
    tree = source((await _find(assistant_id))["assistant_id"]).resolve()
    target = _inside(tree, tree / path)
    if not target.is_file():
        raise HTTPException(404, f"No file {path}")
    return FileResponse(target, filename=target.name)


@app.delete("/assistants/{assistant_id}/files/{path:path}", tags=["Assistants"])
async def remove(assistant_id: UUID, path: str) -> dict[str, list[str]]:
    def edit(tree: Path) -> list[str]:
        target = _inside(tree, tree / path)
        if target == tree:
            raise HTTPException(400, "Name the file or directory to delete")
        if not target.exists():
            raise HTTPException(404, f"No file or directory {path}")
        removed = sorted(item for item in target.rglob("*") if item.is_file()) if target.is_dir() else [target]
        listed = [item.relative_to(tree).as_posix() for item in removed]
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        return listed

    return {"files": await _change(assistant_id, edit)}


async def _find(assistant_id: UUID) -> Record:
    try:
        return await client.assistants.get(str(assistant_id))
    except NotFoundError:
        raise HTTPException(404, f"Assistant {assistant_id} not found") from None


async def _change(assistant_id: UUID, edit: Callable[[Path], list[str]]) -> list[str]:
    found = await _find(assistant_id)
    try:
        sandbox = Sandbox.model_validate(cast(dict[str, Any], found["context"] or {}).get("sandbox", {}))
    except ValueError as error:
        raise HTTPException(400, f"The assistant's sandbox settings are not valid: {error}") from None
    names = sandbox.secrets.keys() | sandbox.env.keys()
    try:
        return await asyncio.to_thread(change, found["assistant_id"], edit, lambda tree: check(tree, names))
    except Invalid as error:
        raise HTTPException(400, str(error)) from None


def _store(stream: IO[bytes], name: str, target: Path) -> list[Path]:
    base = PurePosixPath(name.replace("\\", "/")).name
    if base in ("", ".", ".."):
        raise HTTPException(400, f"Invalid file name: {name!r}")
    if base.lower().endswith(".zip"):
        return _unzip(stream, target)
    if base.lower().endswith((".tar", ".tar.gz", ".tgz")):
        return _untar(stream, target)
    destination = _inside(target, target / base)
    _write(stream, destination)
    return [destination]


def _unzip(stream: IO[bytes], target: Path) -> list[Path]:
    try:
        with zipfile.ZipFile(stream) as archive:
            members = [member for member in archive.infolist() if not member.is_dir()]
            _limit(sum(member.file_size for member in members))
            destinations = [_inside(target, target / member.filename) for member in members]
            for member, destination in zip(members, destinations, strict=True):
                with archive.open(member) as origin:
                    _write(origin, destination)
    except zipfile.BadZipFile as error:
        raise HTTPException(400, f"Invalid zip archive: {error}") from None
    return destinations


def _untar(stream: IO[bytes], target: Path) -> list[Path]:
    try:
        with tarfile.open(fileobj=stream, mode="r:*") as archive:
            members = archive.getmembers()
            for member in members:
                tarfile.data_filter(member, str(target))
            files = [member for member in members if member.isfile()]
            _limit(sum(member.size for member in files))
            destinations = [_inside(target, target / member.name) for member in files]
            target.mkdir(parents=True, exist_ok=True)
            archive.extractall(target, filter="data")
    except tarfile.FilterError as error:
        raise HTTPException(400, f"Unsafe tar member: {error.tarinfo.name}") from None
    except tarfile.TarError as error:
        raise HTTPException(400, f"Invalid tar archive: {error}") from None
    return destinations


def _write(origin: IO[bytes], destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("wb") as output:
        shutil.copyfileobj(origin, output)


def _inside(root: Path, candidate: Path) -> Path:
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise HTTPException(400, "Paths must stay inside the assistant's files")
    return resolved


def _limit(size: int) -> None:
    if size > LIMIT:
        raise HTTPException(413, "The archive expands to more than 1 GiB")
