import asyncio
import shutil
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import IO, Annotated, Final
from uuid import UUID

from fastapi import FastAPI, Form, HTTPException, UploadFile
from langgraph_sdk import get_client
from langgraph_sdk.errors import NotFoundError

from agent.config.env import env
from agent.sandbox import home

LIMIT: Final = 1 << 30

app = FastAPI(title="codex")
client = get_client()


@app.post("/assistants/{assistant_id}/files", status_code=201, tags=["Assistants"])
async def upload(
    assistant_id: UUID, files: list[UploadFile], path: Annotated[str, Form()] = ""
) -> dict[str, list[str]]:
    try:
        assistant = await client.assistants.get(str(assistant_id))
    except NotFoundError:
        raise HTTPException(404, f"Assistant {assistant_id} not found") from None
    root = Path(home.directory(env.mount, assistant["assistant_id"])).resolve()
    target = _inside(root, root / path)
    written: list[Path] = []
    for file in files:
        written += await asyncio.to_thread(_store, file.file, file.filename or "", target)
    return {"files": [item.relative_to(root).as_posix() for item in written]}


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
                with archive.open(member) as source:
                    _write(source, destination)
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


def _write(source: IO[bytes], destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("wb") as output:
        shutil.copyfileobj(source, output)


def _inside(root: Path, candidate: Path) -> Path:
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise HTTPException(400, "Paths must stay inside the assistant directory")
    return resolved


def _limit(size: int) -> None:
    if size > LIMIT:
        raise HTTPException(413, "The archive expands to more than 1 GiB")
