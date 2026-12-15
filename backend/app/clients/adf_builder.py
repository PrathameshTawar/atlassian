from __future__ import annotations

from typing import Any

from app.models.verdict import ReleaseGateVerdict


def _provenance_tag(found_via_graph: bool, discovery_source: str, *, short: bool = False) -> str:
    if found_via_graph or discovery_source == "teamwork_graph":
        return " [Teamwork Graph]" if short else " [found via Teamwork Graph]"
    if discovery_source == "confluence_two_hop":
        return " [Confluence Two-Hop]" if short else " [found via linked Confluence page]"
    return ""


def _text_node(
    text: str,
    *,
    bold: bool = False,
    href: str | None = None,
    code: bool = False,
) -> dict[str, Any]:
    marks: list[dict[str, Any]] = []
    if bold:
        marks.append({"type": "strong"})
    if href:
        marks.append({"type": "link", "attrs": {"href": href}})
    if code:
        marks.append({"type": "code"})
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
    """Build a compact 1080p Atlassian Document Format (ADF) Release Readiness Card."""
    panel_type_map = {
        "GO": "success",
        "RISKY": "warning",
        "NO-GO": "error",
        "INSUFFICIENT EVIDENCE": "info",
    }
    panel_type = "warning" if verdict.waived_no_go else panel_type_map[verdict.verdict]

    content: list[dict[str, Any]] = []

    # 1. Header Banner Panel with Verdict, Confidence, Change Note & Brief
    banner_paragraphs: list[dict[str, Any]] = [
        _paragraph(_text_node(verdict.headline, bold=True)),
        _paragraph(_text_node(verdict.executive_summary)),
    ]
    if verdict.change_note:
        banner_paragraphs.append(_paragraph(_text_node(f"Change Note: {verdict.change_note}", bold=True)))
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

    # 2. Cited Why Section (top 3 primary reasons above the fold on 1080p; overflow compactly linked)
    if verdict.reasons:
        content.append(_paragraph(_text_node("Why", bold=True)))
        top_reasons = verdict.reasons[:3]
        why_items = []
        for idx, reason in enumerate(top_reasons, start=1):
            nodes = [
                _text_node(f"{idx}. {reason.summary} — "),
                _text_node(reason.cited_label, bold=True, href=reason.cited_url),
            ]
            tag = _provenance_tag(reason.found_via_graph, reason.discovery_source)
            if tag:
                nodes.append(_text_node(tag))
            why_items.append({"type": "listItem", "content": [_paragraph(*nodes)]})
        content.append({"type": "bulletList", "content": why_items})

        extra_reasons = verdict.reasons[3:]
        if extra_reasons:
            extra_nodes: list[dict[str, Any]] = [_text_node("Additional cited context: ", bold=True)]
            for idx, reason in enumerate(extra_reasons):
                if idx > 0:
                    extra_nodes.append(_text_node("; "))
                extra_nodes.append(_text_node(f"{reason.summary} ("))
                extra_nodes.append(_text_node(reason.cited_label, bold=True, href=reason.cited_url))
                extra_nodes.append(_text_node(")"))
                tag = _provenance_tag(reason.found_via_graph, reason.discovery_source)
                if tag:
                    extra_nodes.append(_text_node(tag))
            content.append(_paragraph(*extra_nodes))

    # 3. What Would Change This Verdict
    if verdict.what_would_change:
        content.append(_paragraph(_text_node("What would change this verdict", bold=True)))
        content.append(
            {
                "type": "bulletList",
                "content": [
                    {"type": "listItem", "content": [_paragraph(_text_node(step))]}
                    for step in verdict.what_would_change
                ],
            }
        )

    # 4. Compact 3-Column Evidence Table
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
        graph_suffix = _provenance_tag(item.found_via_graph, item.discovery_source, short=True)
        status_label = f"{item.status} — {item.detail}{graph_suffix}"
        source_para = (
            _paragraph(_text_node(item.cited_label, href=item.cited_url))
            if item.cited_url
            else _paragraph(_text_node(item.cited_label))
        )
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

    # 5. Optional Auto-Filed Follow-Up Actions (only when opt-in enabled)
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

    if verdict.warnings:
        for warning in verdict.warnings:
            content.append(_paragraph(_text_node(f"Note: {warning}")))

    # 6. 3-Line Trust Note + Audit Footer + Copy for Slack
    content.append({"type": "rule"})
    trust_lines = [line.strip() for line in verdict.trust_note.splitlines() if line.strip()]
    if trust_lines:
        trust_nodes: list[dict[str, Any]] = []
        for idx, line in enumerate(trust_lines):
            if idx > 0:
                trust_nodes.append({"type": "hardBreak"})
            trust_nodes.append(_text_node(line))
        content.append(_paragraph(*trust_nodes))
    content.append(
        _paragraph(
            _text_node(
                f"Run {verdict.evaluated_at} | {verdict.rules_version} | model {verdict.model_name} | "
                f"FIT Authenticated | Audit ID: {verdict.audit_id}"
            )
        )
    )
    content.append(_paragraph(_text_node(" ".join(verdict.slack_copy_line.split()), code=True)))

    return {"type": "doc", "version": 1, "content": content}


def build_verdict_markdown(verdict: ReleaseGateVerdict) -> str:
    """Render the complete Evidence Brief as Markdown for A2A native Jira agent replies."""
    lines: list[str] = [f"### {verdict.headline}", "", verdict.executive_summary]
    if verdict.change_note:
        lines.extend(["", f"**Change Note:** {verdict.change_note}"])
    if verdict.waived_no_go and verdict.waiver_reason:
        lines.extend(
            [
                "",
                f"**Override Waiver ({verdict.waiver_author or 'Authorized Lead'}):** {verdict.waiver_reason}",
            ]
        )

    if verdict.reasons:
        lines.extend(["", "**Why**"])
        for idx, reason in enumerate(verdict.reasons, start=1):
            tag = _provenance_tag(reason.found_via_graph, reason.discovery_source)
            lines.append(f"{idx}. {reason.summary} — [{reason.cited_label}]({reason.cited_url}){tag}")

    if verdict.what_would_change:
        lines.extend(["", "**What would change this verdict**"])
        for step in verdict.what_would_change:
            lines.append(f"- {step}")

    if verdict.checks:
        lines.extend(["", "| Check | Status | Cited Source |", "| :--- | :--- | :--- |"])
        for item in verdict.checks:
            suffix = _provenance_tag(item.found_via_graph, item.discovery_source, short=True)
            src = f"[{item.cited_label}]({item.cited_url})" if item.cited_url else item.cited_label
            lines.append(f"| {item.check} | {item.status} — {item.detail}{suffix} | {src} |")

    if verdict.warnings:
        lines.append("")
        for warning in verdict.warnings:
            lines.append(f"> Note: {warning}")

    lines.extend(["", "---"])
    if verdict.trust_note:
        lines.extend([line.strip() for line in verdict.trust_note.splitlines() if line.strip()])
    lines.append(
        f"Run {verdict.evaluated_at} | {verdict.rules_version} | model {verdict.model_name} | "
        f"FIT Authenticated | Audit ID: {verdict.audit_id}"
    )
    if verdict.slack_copy_line:
        lines.append(f"`{' '.join(verdict.slack_copy_line.split())}`")
    return "\n".join(lines)
