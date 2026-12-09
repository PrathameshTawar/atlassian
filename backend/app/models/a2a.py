from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

ISSUE_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9_]+-\d+)\b")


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


def extract_issue_context(params: dict[str, Any]) -> tuple[str | None, str | None, str]:
    """Extract Jira issue key, invoking user hint, and prompt text from A2A JSON-RPC params."""
    metadata = params.get("metadata") if isinstance(params.get("metadata"), dict) else {}
    message_raw = params.get("message") if isinstance(params.get("message"), dict) else {}
    msg_meta = message_raw.get("metadata") if isinstance(message_raw.get("metadata"), dict) else {}

    combined_meta = {**metadata, **msg_meta}
    text_fragments: list[str] = []

    for part in message_raw.get("parts", []):
        if isinstance(part, dict):
            if isinstance(part.get("text"), str):
                text_fragments.append(part["text"])
            if isinstance(part.get("data"), dict):
                combined_meta = {**combined_meta, **part["data"]}

    prompt_text = "\n".join(text_fragments).strip()

    issue_key = (
        combined_meta.get("issueKey")
        or combined_meta.get("workItemKey")
        or combined_meta.get("issue_key")
        or params.get("issueKey")
    )

    if not issue_key and prompt_text:
        match = ISSUE_KEY_RE.search(prompt_text)
        if match:
            issue_key = match.group(1)

    user_hint = (
        combined_meta.get("accountId")
        or combined_meta.get("userId")
        or combined_meta.get("user")
    )

    return (
        str(issue_key).upper() if issue_key else None,
        str(user_hint) if user_hint else None,
        prompt_text,
    )
