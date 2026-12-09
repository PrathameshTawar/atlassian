from __future__ import annotations

from typing import Any

from app.models.verdict import ReleaseGateVerdict


def _text_node(text: str, *, bold: bool = False, href: str | None = None) -> dict[str, Any]:
    marks: list[dict[str, Any]] = []
    if bold:
        marks.append({"type": "strong"})
    if href:
        marks.append({"type": "link", "attrs": {"href": href}})
    node: dict[str, Any] = {"type": "text", "text": text}
    if marks:
        node["marks"] = marks
    return node


def _paragraph(*nodes: dict[str, Any]) -> dict[str, Any]:
    return {"type": "paragraph", "content": list(nodes)}


def _cell(children: list[dict[str, Any]], header: bool = False) -> dict[str, Any]:
    return {
        "type": "tableHeader" if header else "tableCell",
        "attrs": {},
        "content": children,
    }


def build_verdict_adf(verdict: ReleaseGateVerdict) -> dict[str, Any]:
    """Build a crisp, theme-safe Atlassian Document Format (ADF) Release Evidence Card."""
    panel_type_map = {
        "GO": "success",
        "RISKY": "warning",
        "NO-GO": "error",
    }
    panel_type = "warning" if verdict.waived_no_go else panel_type_map[verdict.verdict]

    content: list[dict[str, Any]] = []

    # 1. Header Banner Panel
    banner_paragraphs: list[dict[str, Any]] = [
        _paragraph(_text_node(verdict.headline, bold=True)),
        _paragraph(_text_node(verdict.executive_summary)),
    ]
    if verdict.waived_no_go and verdict.waiver_reason:
        banner_paragraphs.append(
            _paragraph(
                _text_node(
                    f"Override Waiver recorded by {verdict.waiver_author or 'Authorized Lead'}: {verdict.waiver_reason}",
                    bold=True,
                )
            )
        )

    content.append(
        {
            "type": "panel",
            "attrs": {"panelType": panel_type},
            "content": banner_paragraphs,
        }
    )

    # 2. Compact 3-Column Evidence Table: Check | Status | Cited Source
    header_row = {
        "type": "tableRow",
        "content": [
            _cell([_paragraph(_text_node("Check", bold=True))], header=True),
            _cell([_paragraph(_text_node("Status", bold=True))], header=True),
            _cell([_paragraph(_text_node("Cited Source", bold=True))], header=True),
        ],
    }

    rows = [header_row]
    for item in verdict.checks:
        status_label = f"{item.status} — {item.detail}"
        if item.cited_url:
            source_para = _paragraph(_text_node(item.cited_label, href=item.cited_url))
        else:
            source_para = _paragraph(_text_node(item.cited_label))

        rows.append(
            {
                "type": "tableRow",
                "content": [
                    _cell([_paragraph(_text_node(item.check, bold=True))]),
                    _cell([_paragraph(_text_node(status_label))]),
                    _cell([source_para]),
                ],
            }
        )

    content.append(
        {
            "type": "table",
            "attrs": {"isNumberColumnEnabled": False, "layout": "default"},
            "content": rows,
        }
    )

    # 3. Auto-Filed Follow-Up Actions
    if verdict.follow_up_actions:
        content.append(_paragraph(_text_node("Follow-Up Actions", bold=True)))
        bullet_items = []
        for action in verdict.follow_up_actions:
            key_text = action.created_issue_key or action.blocker_id
            key_node = (
                _text_node(key_text, bold=True, href=action.created_issue_url)
                if action.created_issue_url
                else _text_node(key_text, bold=True)
            )
            suffix = " (existing task)" if action.reused_existing else ""
            bullet_items.append(
                {
                    "type": "listItem",
                    "content": [
                        _paragraph(
                            key_node,
                            _text_node(f": {action.title} — Owner: {action.owner}{suffix}"),
                        )
                    ],
                }
            )
        content.append({"type": "bulletList", "content": bullet_items})

    # 4. Next Steps / Warnings
    if verdict.next_steps:
        content.append(_paragraph(_text_node("Recommended Next Steps", bold=True)))
        content.append(
            {
                "type": "bulletList",
                "content": [
                    {"type": "listItem", "content": [_paragraph(_text_node(step))]}
                    for step in verdict.next_steps
                ],
            }
        )

    if verdict.warnings:
        for warning in verdict.warnings:
            content.append(_paragraph(_text_node(f"Note: {warning}")))

    # 5. Audit Footer
    footer_text = (
        f"Verified via Teamwork Graph · User-scoped permissions · FIT Authenticated · "
        f"Model: {verdict.model_name} · {verdict.evaluated_at} · Audit ID: {verdict.audit_id}"
    )
    content.append({"type": "rule"})
    content.append(_paragraph(_text_node(footer_text)))

    return {"type": "doc", "version": 1, "content": content}
