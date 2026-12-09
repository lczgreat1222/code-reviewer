from __future__ import annotations

import re
from typing import Optional

from app.models import DiffFile, DiffLine

HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_patch(patch: str) -> tuple[list[DiffLine], list[int], list[int]]:
    """Parse a GitHub unified diff patch into structured lines and valid commentable line numbers."""
    if not patch:
        return [], [], []

    lines: list[DiffLine] = []
    valid_right: list[int] = []
    valid_left: list[int] = []

    old_line = 0
    new_line = 0

    for raw in patch.splitlines():
        if raw.startswith("@@"):
            match = HUNK_HEADER_RE.match(raw)
            if match:
                old_line = int(match.group(1))
                new_line = int(match.group(3))
            lines.append(DiffLine(kind="hunk", content=raw))
        elif raw.startswith("+") and not raw.startswith("+++"):
            lines.append(
                DiffLine(kind="add", old_line=None, new_line=new_line, content=raw[1:])
            )
            valid_right.append(new_line)
            new_line += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            lines.append(
                DiffLine(kind="del", old_line=old_line, new_line=None, content=raw[1:])
            )
            valid_left.append(old_line)
            old_line += 1
        elif raw.startswith("\\ No newline at end of file"):
            lines.append(DiffLine(kind="hunk", content=raw))
        else:
            text = raw[1:] if raw.startswith(" ") else raw
            lines.append(
                DiffLine(
                    kind="context",
                    old_line=old_line,
                    new_line=new_line,
                    content=text,
                )
            )
            valid_right.append(new_line)
            valid_left.append(old_line)
            old_line += 1
            new_line += 1

    return lines, valid_right, valid_left


def format_file_diff_for_llm(diff_file: DiffFile) -> str:
    """Format a parsed diff with explicit RIGHT/LEFT line numbers so the LLM never guesses line numbers."""
    header = (
        f"=== FILE: {diff_file.filename} "
        f"(status={diff_file.status}, +{diff_file.additions}/-{diff_file.deletions}) ==="
    )
    if not diff_file.lines:
        return f"{header}\n(Binary file or diff omitted by GitHub)"

    out = [header]
    for dl in diff_file.lines:
        if dl.kind == "hunk":
            out.append(dl.content)
        elif dl.kind == "add":
            out.append(f"R{dl.new_line:<5} | +{dl.content}")
        elif dl.kind == "del":
            out.append(f"L{dl.old_line:<5} | -{dl.content}")
        else:
            out.append(f"R{dl.new_line:<5} |  {dl.content}")
    return "\n".join(out)


def find_nearest_valid_line(
    diff_file: DiffFile,
    target_line: int,
    side: str = "RIGHT",
    max_distance: int = 4,
) -> tuple[Optional[int], bool]:
    """Validate target_line against diff_file; if off by <= max_distance, snap to nearest valid line."""
    valid = diff_file.valid_right_lines if side == "RIGHT" else diff_file.valid_left_lines
    if not valid:
        return None, False
    if target_line in valid:
        return target_line, False

    nearest = min(valid, key=lambda ln: abs(ln - target_line))
    if abs(nearest - target_line) <= max_distance:
        return nearest, True
    return None, False


def extract_code_snippet(
    diff_file: DiffFile,
    target_line: int,
    side: str = "RIGHT",
    radius: int = 2,
) -> str:
    """Return a short snippet around target_line for display in the review workbench."""
    idx = None
    for i, dl in enumerate(diff_file.lines):
        if side == "RIGHT" and dl.new_line == target_line:
            idx = i
            break
        if side == "LEFT" and dl.old_line == target_line:
            idx = i
            break

    if idx is None:
        return ""

    start = max(0, idx - radius)
    end = min(len(diff_file.lines), idx + radius + 1)
    snippet_lines: list[str] = []
    for dl in diff_file.lines[start:end]:
        if dl.kind == "hunk":
            snippet_lines.append(dl.content)
        elif dl.kind == "add":
            snippet_lines.append(f"R{dl.new_line} + {dl.content}")
        elif dl.kind == "del":
            snippet_lines.append(f"L{dl.old_line} - {dl.content}")
        else:
            snippet_lines.append(f"R{dl.new_line}   {dl.content}")
    return "\n".join(snippet_lines)


ENCLOSING_DEF_RE = re.compile(r"^\s*(?:async\s+def|def|class)\s+[A-Za-z_]\w*")


def build_surrounding_context(
    diff_file: DiffFile,
    source_text: str,
    context_radius: int = 35,
    max_lines_per_file: int = 260,
) -> str:
    """Extract expanded surrounding code windows (plus enclosing def/class signatures) around diff hunks."""
    if not source_text or not diff_file.valid_right_lines:
        return ""

    src_lines = source_text.splitlines()
    total = len(src_lines)
    if total == 0:
        return ""

    # Group valid_right_lines into contiguous hunk ranges
    sorted_lines = sorted(set(diff_file.valid_right_lines))
    hunks: list[tuple[int, int]] = []
    start = prev = sorted_lines[0]
    for ln in sorted_lines[1:]:
        if ln <= prev + 3:
            prev = ln
        else:
            hunks.append((start, prev))
            start = prev = ln
    hunks.append((start, prev))

    # Expand windows and walk slightly upward to include enclosing def/class signature if nearby
    windows: list[tuple[int, int]] = []
    for h_start, h_end in hunks:
        w_start = max(1, h_start - context_radius)
        w_end = min(total, h_end + context_radius)

        # Look up to 40 lines further up for an enclosing def/class header
        search_floor = max(1, w_start - 40)
        enclosing_line: Optional[int] = None
        for probe in range(w_start, search_floor - 1, -1):
            if ENCLOSING_DEF_RE.match(src_lines[probe - 1]):
                enclosing_line = probe
                break
        if enclosing_line is not None and (w_start - enclosing_line) <= 25:
            w_start = enclosing_line

        windows.append((w_start, w_end))

    # Merge overlapping or adjacent windows
    merged: list[tuple[int, int]] = []
    for ws, we in sorted(windows):
        if merged and ws <= merged[-1][1] + 5:
            merged[-1] = (merged[-1][0], max(merged[-1][1], we))
        else:
            merged.append((ws, we))

    out: list[str] = [f"--- Surrounding Context for {diff_file.filename} (READ-ONLY, do NOT comment outside Diff R/L lines) ---"]
    emitted = 0
    for ws, we in merged:
        if emitted >= max_lines_per_file:
            out.append("...(additional surrounding context omitted)")
            break
        out.append(f"[Lines {ws}-{we}]")
        for ln in range(ws, we + 1):
            if emitted >= max_lines_per_file:
                out.append("...(surrounding context truncated)")
                break
            out.append(f"  {ln:>5} | {src_lines[ln - 1]}")
            emitted += 1

    return "\n".join(out)

