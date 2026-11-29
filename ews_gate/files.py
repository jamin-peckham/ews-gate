"""Attachments as bytes, not paths.

Upstream's attachment tools read and write files on the server's own disk, which
suits a local stdio server. Over the network a caller has no such disk, and a
path argument would let one denizen attach files that aren't theirs. So every
path-shaped argument is replaced here: callers send {filename, content_base64}
and get the same back. The gate stages bytes in a private temp dir under that
denizen's own attachment root for exactly one call, then removes it.

`assert_no_paths` fails the gate at startup if upstream ever adds a new
path-typed field this module doesn't know about.
"""
from __future__ import annotations

import base64
import binascii
import dataclasses
import os
import tempfile
import typing
from pathlib import Path, PurePath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, create_model

from outlook_mcp.errors import APIError
from outlook_mcp.mcp_tools import ToolSpec


class InlineFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=255, description="File name shown to recipients")
    content_base64: str = Field(description="File bytes, base64-encoded")


class AttachmentBytes(BaseModel):
    filename: str
    size: int
    content_type: str | None = None
    content_base64: str


_FILES = TypeAdapter(list[InlineFile])


def _safe_name(name: str) -> str:
    base = PurePath(name.replace("\\", "/")).name
    if base in ("", ".", "..") or "\x00" in base:
        raise APIError("validation_error", f"bad attachment filename: {name!r}")
    return base


def _decode(item: InlineFile, max_bytes: int) -> bytes:
    # base64 is 4/3 the size; refuse before decoding something huge.
    if len(item.content_base64) > (max_bytes * 4) // 3 + 8:
        raise APIError("validation_error", f"{item.filename}: larger than the attachment limit")
    try:
        data = base64.b64decode(item.content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise APIError("validation_error", f"{item.filename}: content_base64 is not valid base64") from exc
    if len(data) > max_bytes:
        raise APIError("validation_error", f"{item.filename}: larger than the attachment limit")
    return data


def _stage(client: Any, items: list[InlineFile], staging: Path) -> list[str]:
    max_bytes = client.settings.attachment_max_size_mb * 1024 * 1024
    paths = []
    for i, item in enumerate(items):
        slot = staging / str(i)  # one dir per file: two files may share a name
        slot.mkdir(mode=0o700)
        target = slot / _safe_name(item.filename)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(_decode(item, max_bytes))
        paths.append(str(target))
    return paths


def _staging_dir(client: Any) -> tempfile.TemporaryDirectory[str]:
    root = client.settings.attachment_root
    if root is None:  # the gate always sets one; guard against misuse
        raise APIError("internal_error", "no attachment root for this denizen")
    return tempfile.TemporaryDirectory(dir=root, prefix="call-")


def _with_inline_files(spec: ToolSpec, field_name: str, optional: bool) -> ToolSpec:
    """send/reply/forward/draft tools: `attachments` becomes a list of InlineFile."""
    annotation: Any = list[InlineFile] | None if optional else list[InlineFile]
    default: Any = None if optional else Field(default_factory=list)
    model = create_model(
        spec.request_model.__name__,
        __base__=spec.request_model,
        **{field_name: (annotation, default)},
    )
    original = spec.handler

    def handler(client: Any, arguments: dict[str, Any]) -> Any:
        raw = arguments.get(field_name)
        if not raw:  # absent, None or [] all pass through unchanged
            return original(client, arguments)
        items = _FILES.validate_python(raw)
        with _staging_dir(client) as staging:
            paths = _stage(client, items, Path(staging))
            return original(client, {**arguments, field_name: paths})

    return dataclasses.replace(spec, handler=handler, request_model=model)


class AddInlineAttachmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email_id: str
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str


def _add_attachment(spec: ToolSpec) -> ToolSpec:
    original = spec.handler

    def handler(client: Any, arguments: dict[str, Any]) -> Any:
        req = AddInlineAttachmentRequest.model_validate(arguments)
        item = InlineFile(filename=req.filename, content_base64=req.content_base64)
        with _staging_dir(client) as staging:
            [path] = _stage(client, [item], Path(staging))
            return original(client, {"email_id": req.email_id, "path": path})

    return dataclasses.replace(
        spec,
        handler=handler,
        request_model=AddInlineAttachmentRequest,
        description="Attach a file (sent as base64) to an existing message, typically a draft",
    )


class GetAttachmentBytesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email_id: str
    attachment_id: str


def _get_attachment(spec: ToolSpec) -> ToolSpec:
    original = spec.handler

    def handler(client: Any, arguments: dict[str, Any]) -> Any:
        req = GetAttachmentBytesRequest.model_validate(arguments)
        with _staging_dir(client) as staging:
            result = original(client, {**req.model_dump(), "save_path": staging})
            saved = result["saved_path"] if isinstance(result, dict) else result.saved_path
            data = Path(saved).read_bytes()
            meta = result if isinstance(result, dict) else result.model_dump()
            return {
                "filename": meta["filename"],
                "size": len(data),
                "content_type": meta.get("content_type"),
                "content_base64": base64.b64encode(data).decode("ascii"),
            }

    return dataclasses.replace(
        spec,
        handler=handler,
        request_model=GetAttachmentBytesRequest,
        response_model=AttachmentBytes,
        description="Download one file attachment; returns its bytes base64-encoded",
    )


def _path_fields(model: type[BaseModel]) -> list[str]:
    found = []
    for name, field in model.model_fields.items():
        text = repr(field.annotation)
        if "Path" in text:
            found.append(name)
        for arg in typing.get_args(field.annotation):
            if isinstance(arg, type) and issubclass(arg, BaseModel):
                found += [f"{name}.{n}" for n in _path_fields(arg)]
    return found


def bytes_only(specs: list[ToolSpec]) -> list[ToolSpec]:
    out = []
    for spec in specs:
        model = spec.request_model
        if spec.name == "get_attachment":
            spec = _get_attachment(spec)
        elif spec.name == "add_attachment":
            spec = _add_attachment(spec)
        elif model is not None and "attachments" in model.model_fields:
            optional = not model.model_fields["attachments"].is_required() and \
                model.model_fields["attachments"].default is None
            spec = _with_inline_files(spec, "attachments", optional)
        out.append(spec)
    assert_no_paths(out)
    return out


def assert_no_paths(specs: list[ToolSpec]) -> None:
    leaks = [f"{s.name}.{f}" for s in specs if s.request_model for f in _path_fields(s.request_model)]
    if leaks:
        raise SystemExit(f"ews-gate: tools still take server paths, refusing to start: {leaks}")
