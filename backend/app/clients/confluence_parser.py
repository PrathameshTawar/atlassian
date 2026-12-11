from __future__ import annotations

import re
from datetime import datetime, timezone
from html.parser import HTMLParser

from app.models.evidence import AIEvalEvidence, EvalMetricRow
from app.security.sanitizer import sanitize_untrusted_text

NUMBER_RE = re.compile(r"(-?\d+(?:\.\d+)?)")
JIRA_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9_]+-\d+)\b")
HTML_COMMENT_STRIP_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def extract_jira_keys_from_confluence_storage(storage_html: str) -> list[str]:
    """Extract deduplicated Jira issue keys referenced in visible Confluence storage HTML/XHTML."""
    visible_html = HTML_COMMENT_STRIP_RE.sub(" ", storage_html)
    seen: list[str] = []
    for match in JIRA_KEY_RE.finditer(visible_html):
        key = match.group(1)
        if key not in seen:
            seen.append(key)
    return seen


class _TableHTMLParser(HTMLParser):
    """Lightweight HTML/XHTML table parser for Confluence storage-format eval pages."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._current_table: list[list[str]] = []
        self._current_row: list[str] = []
        self._current_cell: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "table":
            self._in_table = True
            self._current_table = []
        elif t == "tr" and self._in_table:
            self._in_row = True
            self._current_row = []
        elif t in ("th", "td") and self._in_row:
            self._in_cell = True
            self._current_cell = []
        elif t == "time" and self._in_cell:
            # Confluence Cloud storage format encodes //date macros as <time datetime="YYYY-MM-DD" />
            for attr_name, attr_val in attrs:
                if attr_name.lower() == "datetime" and attr_val:
                    self._current_cell.append(attr_val.strip())

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._current_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("th", "td") and self._in_cell:
            self._in_cell = False
            self._current_row.append(" ".join("".join(self._current_cell).split()))
        elif t == "tr" and self._in_row:
            self._in_row = False
            if any(cell for cell in self._current_row):
                self._current_table.append(self._current_row)
        elif t == "table" and self._in_table:
            self._in_table = False
            if self._current_table:
                self.tables.append(self._current_table)


def _parse_float(raw: str) -> float | None:
    match = NUMBER_RE.search(raw.replace(",", ""))
    if not match:
        return None
    return float(match.group(1))


def parse_confluence_eval_table(
    storage_html: str,
    *,
    page_id: str,
    title: str,
    url: str,
    updated_at: datetime,
    from_teamwork_graph: bool = False,
) -> AIEvalEvidence | None:
    """Deterministically parse a Confluence storage-format table (metric, value, threshold, date)."""
    title_san = sanitize_untrusted_text(title, max_chars=160)
    full_page_san = sanitize_untrusted_text(storage_html, max_chars=8000)
    injection_detected = title_san.injection_detected or full_page_san.injection_detected

    parser = _TableHTMLParser()
    parser.feed(HTML_COMMENT_STRIP_RE.sub(" ", storage_html))

    parsed_rows: list[EvalMetricRow] = []
    latest_date: datetime | None = None

    for table in parser.tables:
        if len(table) < 2:
            continue
        headers = [h.strip().lower() for h in table[0]]
        try:
            idx_metric = next(i for i, h in enumerate(headers) if "metric" in h or "name" in h)
            idx_val = next(i for i, h in enumerate(headers) if "value" in h or "score" in h or "result" in h)
            idx_thresh = next(i for i, h in enumerate(headers) if "threshold" in h or "min" in h or "target" in h)
        except StopIteration:
            continue
        idx_date = next((i for i, h in enumerate(headers) if "date" in h or "updated" in h), None)

        for row in table[1:]:
            if max(idx_metric, idx_val, idx_thresh) >= len(row):
                continue
            metric_san = sanitize_untrusted_text(row[idx_metric], max_chars=80)
            injection_detected = injection_detected or metric_san.injection_detected
            metric_name = metric_san.text
            raw_val_str = row[idx_val]
            raw_thresh_str = row[idx_thresh]
            val = _parse_float(raw_val_str)
            thresh = _parse_float(raw_thresh_str)
            if not metric_name or val is None or thresh is None:
                continue
            if "%" not in raw_val_str and 0.0 < val <= 1.0 and thresh > 1.0:
                val *= 100.0
            elif "%" not in raw_thresh_str and 0.0 < thresh <= 1.0 and val > 1.0:
                thresh *= 100.0

            date_str = row[idx_date].strip() if (idx_date is not None and idx_date < len(row)) else None
            if date_str:
                try:
                    dt = datetime.fromisoformat(date_str)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    if latest_date is None or dt > latest_date:
                        latest_date = dt
                except ValueError:
                    pass

            parsed_rows.append(
                EvalMetricRow(
                    metric=metric_name,
                    value=val,
                    threshold=thresh,
                    date=date_str,
                )
            )

    if not parsed_rows:
        return None

    safety_rows = [r for r in parsed_rows if "safety" in r.metric.lower()]
    pass_rows = [r for r in parsed_rows if "safety" not in r.metric.lower()]

    if pass_rows:
        primary_val = min(r.value for r in pass_rows)
        # Scale ratio to percentage if row is in [0..1] while threshold is also in [0..1]
        if primary_val <= 1.0 and max(r.threshold for r in pass_rows) <= 1.0:
            pass_rate = primary_val * 100.0
        else:
            pass_rate = primary_val
    else:
        pass_rate = 100.0

    safety_pass_rate = min(r.value for r in safety_rows) if safety_rows else 100.0
    if safety_rows and safety_pass_rate <= 1.0 and max(r.threshold for r in safety_rows) <= 1.0:
        safety_pass_rate *= 100.0

    return AIEvalEvidence(
        external_id=f"confluence-eval-{page_id}",
        title=title_san.text,
        pass_rate=pass_rate,
        safety_pass_rate=safety_pass_rate,
        metrics=parsed_rows,
        source_type="confluence_page",
        source="teamwork_graph" if from_teamwork_graph else "confluence",
        url=url,
        updated_at=latest_date or updated_at,
        from_teamwork_graph=from_teamwork_graph,
        injection_detected=injection_detected,
    )
