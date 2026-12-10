from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

ISSUE_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9_]+-\d+)\b")


@dataclass(frozen=True)
class ExtractedA2AContext:
    issue_key: str | None
    user_hint: str | None
    prompt_text: str
    work_item_restricted: bool = False


class A2APart(BaseModel):
    kind: str = "text"
    text: str | None = None
    data: dict[str, Any] | None = None


class A2AMessage(BaseModel):
    messageId: str | None = None
    role: str = "user"
    parts: list[A2APart] = Field(default_factory=list)
    contextId: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class JsonRpcRequest(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: str | int | None = None
    method: str
    params: dict[str, Any] = Field(default_factory=dict)


class JsonRpcError(BaseModel):
    code: int
    message: str
    data: dict[str, Any] | None = None


class JsonRpcResponse(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: str | int | None = None
    result: dict[str, Any] | None = None
    error: JsonRpcError | None = None


def extract_issue_context(params: dict[str, Any]) -> ExtractedA2AContext:
    """Extract Jira issue key/ID, restricted flag, and prompt text from A2A JSON-RPC params.

    Supports both simplified A2A parts and Atlassian's real rovo:agentConnector
    `invocationContext.workItem` + `$case` payload envelope.
    """
    metadata = params.get("metadata") if isinstance(params.get("metadata"), dict) else {}
    message_raw = params.get("message") if isinstance(params.get("message"), dict) else {}
    msg_meta = message_raw.get("metadata") if isinstance(message_raw.get("metadata"), dict) else {}

    combined_meta = {**metadata, **msg_meta}
    text_fragments: list[str] = []
    data_payloads: list[dict[str, Any]] = []

    for part in message_raw.get("parts", []):
        if not isinstance(part, dict):
            continue
        content = part.get("content") if isinstance(part.get("content"), dict) else {}
        if isinstance(part.get("text"), str):
            text_fragments.append(part["text"])
        elif content.get("$case") == "text" and isinstance(content.get("value"), str):
            text_fragments.append(content["value"])

        if isinstance(part.get("data"), dict):
            data_payloads.append(part["data"])
            combined_meta = {**combined_meta, **part["data"]}
        elif content.get("$case") == "data" and isinstance(content.get("value"), dict):
            data_payloads.append(content["value"])
            combined_meta = {**combined_meta, **content["value"]}

    prompt_text = "\n".join(text_fragments).strip()

    # Check Atlassian's invocationContext.workItem structure
    inv_ctx: dict[str, Any] = {}
    for dp in data_payloads:
        if isinstance(dp.get("invocationContext"), dict):
            inv_ctx = dp["invocationContext"]
            break
    if not inv_ctx and data_payloads:
        inv_ctx = data_payloads[0]

    work_item = inv_ctx.get("workItem") if isinstance(inv_ctx.get("workItem"), dict) else {}
    if not work_item and isinstance(inv_ctx.get("issue"), dict):
        work_item = inv_ctx["issue"]
    work_item_fields = work_item.get("fields") if isinstance(work_item.get("fields"), dict) else {}
    work_item_restricted = bool(work_item.get("restricted") is True)

    issue_key = (
        combined_meta.get("issueKey")
        or combined_meta.get("workItemKey")
        or combined_meta.get("issue_key")
        or params.get("issueKey")
        or work_item.get("key")
        or work_item_fields.get("key")
        or work_item.get("id")
    )

    if not issue_key and prompt_text:
        match = ISSUE_KEY_RE.search(prompt_text)
        if match:
            issue_key = match.group(1)

    user_hint = (
        combined_meta.get("accountId")
        or combined_meta.get("userId")
        or combined_meta.get("user")
        or inv_ctx.get("invokerId")
        or inv_ctx.get("userAccountId")
    )

    normalized_key = str(issue_key).strip() if issue_key else None
    if normalized_key and "-" in normalized_key:
        normalized_key = normalized_key.upper()

    return ExtractedA2AContext(
        issue_key=normalized_key,
        user_hint=str(user_hint) if user_hint else None,
        prompt_text=prompt_text,
        work_item_restricted=work_item_restricted,
    )
