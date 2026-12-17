import json
from pathlib import PurePosixPath
from typing import Any, Final
from urllib.parse import urlparse

from acp.schema import ImageContentBlock, ResourceContentBlock, TextContentBlock
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.messages.content import ContentBlock

type Block = TextContentBlock | ImageContentBlock | ResourceContentBlock

BUDGET: Final = 100_000
ENTRY: Final = 4_000


def blocks(message: AnyMessage) -> list[Block]:
    return [_block(block) for block in message.content_blocks]


def history(messages: list[AnyMessage]) -> TextContentBlock:
    lines = [line[:ENTRY] for message in messages for line in _lines(message)]
    kept: list[str] = []
    size = 0
    for line in reversed(lines):
        size += len(line) + 2
        if size > BUDGET:
            break
        kept.append(line)
    omitted = len(lines) - len(kept)
    note = f", without its {omitted} earliest entries" if omitted else ""
    heading = f"The conversation so far{note}, replayed because its session could not be continued"
    return TextContentBlock(type="text", text=f"{heading}:\n\n" + "\n\n".join(reversed(kept)))


def _lines(message: AnyMessage) -> list[str]:
    match message:
        case HumanMessage():
            return [f"User: {message.text}"]
        case AIMessage():
            spoken = [f"Assistant: {message.text}"] if message.text else []
            return spoken + [
                f"Assistant called {call['name']} with {json.dumps(call['args'])}" for call in message.tool_calls
            ]
        case ToolMessage():
            return [f"Tool result: {message.text}"]
        case _:
            return []


def instruction(schema: dict[str, Any]) -> TextContentBlock:
    text = f"Reply with only a JSON object, without code fences, that matches this JSON Schema:\n{json.dumps(schema)}"
    return TextContentBlock(type="text", text=text)


def _block(block: ContentBlock) -> Block:
    match block:
        case {"type": "text", "text": str() as text}:
            return TextContentBlock(type="text", text=text)
        case {"type": "image", "base64": str() as data, "mime_type": str() as mime}:
            return ImageContentBlock(type="image", data=data, mime_type=mime)
        case {"type": "image", "url": str() as url}:
            return ResourceContentBlock(
                type="resource_link", uri=url, name=PurePosixPath(urlparse(url).path).name or url
            )
        case _:
            raise ValueError(f"Messages can hold text and images, not {block['type']} blocks")
