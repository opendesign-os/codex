import json
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse

from acp.schema import ImageContentBlock, ResourceContentBlock, TextContentBlock
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.messages.content import ContentBlock

type Block = TextContentBlock | ImageContentBlock | ResourceContentBlock


def blocks(message: AnyMessage) -> list[Block]:
    return [_block(block) for block in message.content_blocks]


def history(messages: list[AnyMessage]) -> TextContentBlock:
    lines: list[str] = []
    for message in messages:
        match message:
            case HumanMessage():
                lines.append(f"User: {message.text}")
            case AIMessage():
                lines += [f"Assistant: {message.text}"] if message.text else []
                lines += [
                    f"Assistant called {call['name']} with {json.dumps(call['args'])}" for call in message.tool_calls
                ]
            case ToolMessage():
                lines.append(f"Tool result: {message.text[:2000]}")
            case _:
                pass
    text = "The conversation so far, replayed because its session could not be continued:\n\n" + "\n\n".join(lines)
    return TextContentBlock(type="text", text=text)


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
