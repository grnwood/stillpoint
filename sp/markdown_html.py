"""Shared Markdown-to-HTML rendering for print and in-app reading views."""
from __future__ import annotations

import html
import re
from bisect import bisect_right
from xml.etree import ElementTree
from urllib.parse import quote, unquote

import markdown as md


class _EditorBoldProcessor(md.inlinepatterns.InlineProcessor):
    def handleMatch(self, match, data):
        content = match.group(1)
        if not content.strip():
            return None, None, None
        element = ElementTree.Element("strong")
        element.text = content
        return element, match.start(0), match.end(0)


class EditorEmphasisExtension(md.extensions.Extension):
    """Accept whitespace inside bold markers, as the editor does."""

    def extendMarkdown(self, renderer):
        renderer.inlinePatterns.register(
            _EditorBoldProcessor(r"(?<!\*)\*\*(?!\*)([^*\n]+)\*\*(?!\*)", renderer),
            "stillpoint_bold", 175,
        )


def vault_link_href(target: str) -> str:
    """Carry colon page references through Qt's URL parser without losing them."""
    return "stillpoint-page:" + quote(target, safe="")


def decode_vault_link_href(href: str) -> str:
    if href.startswith("stillpoint-page:"):
        return unquote(href[len("stillpoint-page:"):])
    return href


_IMAGE_MD_SIZE_RE = re.compile(
    r'!\[(?P<alt>[^\]]*)\]\((?P<path>[^)\s]+)(?:\s+"(?P<title>[^"]*)")?\)\{width=(?P<width>\d+)\}',
    re.MULTILINE,
)
_IMAGE_MD_ANY_RE = re.compile(
    r'!\[[^\]]*\]\([^)\s]+(?:\s+"[^"]*")?\)(?:\{width=\d+\})?',
    re.MULTILINE,
)
_ZIM_LINK_RE = re.compile(r"\[(?P<target>[^\]|]+)\|(?P<label>[^\]]*)\]")
_SOURCE_ANCHOR_BLOCK_RE = re.compile(
    r'<p><span id="(?P<anchor>sp-source-\d+)">&#8203;</span></p>\s*'
)


def source_block_lines(text: str) -> list[int]:
    """Return one-based source lines that begin a readable Markdown block."""
    starts: list[int] = []
    previous_blank = True
    in_fence = False
    fence_marker = ""
    lines = text.splitlines()
    for index, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped:
            previous_blank = True
            continue
        if in_fence:
            if re.fullmatch(re.escape(fence_marker[0]) + "{" + str(len(fence_marker)) + ",}", stripped):
                in_fence = False
                fence_marker = ""
            previous_blank = False
            continue
        fence_start = bool(re.match(r"^ {0,3}(`{3,}|~{3,})", line))
        table_start = (
            index < len(lines) and "|" in line
            and all(re.fullmatch(r":?-{3,}:?", cell.strip())
                    for cell in lines[index].strip().strip("|").split("|"))
        )
        if stripped.startswith(("```", "~~~")):
            in_fence = True
            fence_marker = re.match(r"`+|~+", stripped).group()
        if previous_blank or fence_start or table_start:
            starts.append(index)
        previous_blank = False
    return starts or ([1] if text else [])


def nearest_source_line(starts: list[int], source_line: int) -> int:
    """Look up a line in the sorted block starts for this document."""
    if not starts:
        return 1
    return starts[max(0, bisect_right(starts, int(source_line)) - 1)]


def nearest_source_anchor(text: str, source_line: int) -> str:
    """Return the block anchor at or immediately before ``source_line``."""
    starts = source_block_lines(text)
    return f"sp-source-{nearest_source_line(starts, source_line)}" if starts else ""


def _add_source_anchors(text: str, anchor_lines: list[int] | None) -> str:
    starts = set(source_block_lines(text) if anchor_lines is None else anchor_lines)
    if not starts:
        return text
    output: list[str] = []
    for index, line in enumerate(text.splitlines(), start=1):
        if index in starts:
            list_item = re.match(r"^([ \t]*(?:[*+]|\d+\.)[ \t]+)(.*)$", line)
            if list_item:
                # Keep anchors inside list items so loose and nested lists
                # remain a single list (including their numbering).
                output.append(
                    f'{list_item.group(1)}<span id="sp-source-{index}">&#8203;</span>'
                    f'{list_item.group(2)}'
                )
                continue
            # A zero-width character keeps the anchor alive in QTextDocument.
            # Qt can discard a truly empty span, notably before image blocks.
            if output and output[-1].strip():
                output.append("")
            output.extend((f'<span id="sp-source-{index}">&#8203;</span>', ""))
        output.append(line)
    return "\n".join(output)


def render_markdown_html(text: str, *, source_anchors: bool = False, anchor_lines: list[int] | None = None) -> str:
    """Render Stillpoint Markdown consistently for print and reading views."""
    normalized = _add_source_anchors(text, anchor_lines) if source_anchors else text
    normalized = _rewrite_zim_links(normalized)
    normalized = _normalize_markdown_image_blocks(normalized)
    normalized = _rewrite_markdown_image_sizes(normalized)
    normalized = _rewrite_task_and_dash_markers(normalized)
    normalized = _normalize_markdown_lists(normalized)
    normalized = _preserve_prose_indentation(normalized)
    normalized = _rewrite_highlight(normalized)
    normalized = _rewrite_strikethrough(normalized)
    renderer = md.Markdown(extensions=["fenced_code", "tables", "nl2br", EditorEmphasisExtension()])
    rendered = renderer.convert(normalized)
    if source_anchors:
        rendered = _inline_source_anchors(rendered)
    return _rewrite_task_checkboxes(rendered)


def _inline_source_anchors(rendered: str) -> str:
    """Attach source anchors to content without creating empty layout rows."""
    output: list[str] = []
    cursor = 0
    while True:
        marker = _SOURCE_ANCHOR_BLOCK_RE.search(rendered, cursor)
        if marker is None:
            output.append(rendered[cursor:])
            break
        output.append(rendered[cursor:marker.start()])
        content_start = marker.end()
        opening = re.match(r"<(?P<tag>[a-zA-Z0-9]+)\b[^>]*>", rendered[content_start:])
        if opening is None:
            output.append(rendered[marker.start():marker.end()])
            cursor = marker.end()
            continue
        tag = opening.group("tag").lower()
        opening_text = opening.group(0)
        if opening_text.rstrip().endswith("/>"):
            anchored_opening = re.sub(
                r"\s*/>$",
                f' id="{marker.group("anchor")}" />',
                opening_text,
            )
            output.append(anchored_opening)
            cursor = content_start + opening.end()
            continue
        relative_insertion = opening.end()
        if tag == "table":
            target = re.search(r"<(?:th|td)\b[^>]*>", rendered[content_start:], re.DOTALL)
            if target is not None:
                relative_insertion = target.end()
        elif tag in {"ul", "ol"}:
            target = re.search(r"<li\b[^>]*>", rendered[content_start:], re.DOTALL)
            if target is not None:
                relative_insertion = target.end()
        elif tag == "blockquote":
            target = re.search(r"<(?:p|h[1-6])\b[^>]*>", rendered[content_start:], re.DOTALL)
            if target is not None:
                relative_insertion = target.end()
        elif tag == "pre":
            target = re.search(r"<code\b[^>]*>", rendered[content_start:], re.DOTALL)
            if target is not None:
                relative_insertion = target.end()
        insertion = content_start + relative_insertion
        output.append(rendered[content_start:insertion])
        output.append(f'<span id="{marker.group("anchor")}">&#8203;</span>')
        cursor = insertion
    return "".join(output)


def _rewrite_task_and_dash_markers(text: str) -> str:
    lines = text.splitlines()
    normalized: list[str] = []
    in_fence = False
    fence_marker = ""
    task_indent: int | None = None
    checkbox_re = re.compile(
        r"^(?P<indent>[ \t]*)(?:(?:[-+*]|\d+\.)[ \t]+)?"
        r"\[(?P<state>[ xX])\][ \t]+(?P<rest>.*)$"
    )
    dash_re = re.compile(r"^(?P<indent>[ \t]*)-[ \t]+(?P<rest>.*)$")
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            marker = stripped[:3]
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif marker == fence_marker:
                in_fence = False
                fence_marker = ""
            normalized.append(line)
            continue
        if in_fence:
            normalized.append(line)
            continue
        checkbox_match = checkbox_re.match(line)
        if checkbox_match:
            task_indent = len(checkbox_match.group("indent").expandtabs(4))
            checked = (checkbox_match.group("state") or " ").lower() == "x"
            cls = "md-checkbox md-checkbox--checked" if checked else "md-checkbox md-checkbox--unchecked"
            normalized.append(
                f'{checkbox_match.group("indent") or ""}<span class="{cls}" '
                f'aria-hidden="true"></span>{checkbox_match.group("rest") or ""}'
            )
            continue
        if task_indent is not None and stripped:
            indent = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip(" "))
            # Task notes use indentation for visual nesting in the editor.
            # The checkbox is rendered as a span rather than a Markdown list,
            # so literal four-space indentation would turn its notes into code.
            if indent >= task_indent + 4:
                line = "&#160;" * indent + line.lstrip(" \t")
            elif not stripped.startswith('<span id="sp-source-'):
                task_indent = None
        dash_match = dash_re.match(line)
        if dash_match:
            normalized.append(
                f'{dash_match.group("indent") or ""}\\- {dash_match.group("rest") or ""}'
            )
            continue
        normalized.append(line)
    return "\n".join(normalized)


def _rewrite_task_checkboxes(html_text: str) -> str:
    pattern = re.compile(r"(<li>\s*)\[(?P<state>[ xX])\]\s+", re.IGNORECASE)

    def replace(match: re.Match) -> str:
        checked = (match.group("state") or " ").lower() == "x"
        cls = "md-checkbox md-checkbox--checked" if checked else "md-checkbox md-checkbox--unchecked"
        return f'{match.group(1)}<span class="{cls}" aria-hidden="true"></span>'

    return pattern.sub(replace, html_text)


def _normalize_markdown_image_blocks(text: str) -> str:
    lines = text.splitlines()
    normalized: list[str] = []
    in_fence = False
    fence_marker = ""
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            marker = stripped[:3]
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif marker == fence_marker:
                in_fence = False
                fence_marker = ""
            normalized.append(line)
            continue
        if in_fence:
            normalized.append(line)
            continue
        image_only = bool(stripped) and not _IMAGE_MD_ANY_RE.sub("", stripped).strip()
        normalized.append(stripped if image_only else line)
    return "\n".join(normalized)


def _normalize_markdown_lists(text: str) -> str:
    """Translate the editor's list indentation to Python-Markdown's four spaces.

    Track source indentation levels instead of deindenting every indented row:
    both two-space editor lists and existing four-space lists must keep children.
    """
    list_re = re.compile(r"^([ \t]*)(?:[*+] |\d+\. )")
    normalized: list[str] = []
    levels: list[int] = []
    fence = ""
    for line in text.splitlines():
        stripped = line.strip()
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            value = marker.group(1)
            if not fence:
                fence = value
            elif value[0] == fence[0] and len(value) >= len(fence):
                fence = ""
            normalized.append(line)
            continue
        if fence or not stripped:
            normalized.append(line)
            continue
        indent = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip(" "))
        if list_re.match(line):
            if not levels:
                if normalized and normalized[-1].strip():
                    normalized.append("")
                levels.append(indent)
            else:
                while len(levels) > 1 and indent < levels[-1]:
                    levels.pop()
                if indent > levels[-1]:
                    levels.append(indent)
                elif indent < levels[0]:
                    levels = [indent]
            normalized.append(" " * (4 * (len(levels) - 1)) + line.lstrip(" \t"))
            continue
        if levels and indent > levels[-1]:
            # A wrapped line or paragraph belongs to the preceding list item.
            continuation_indent = max(
                4 * len(levels), 4 * (len(levels) - 1) + indent - levels[-1]
            )
            normalized.append(" " * continuation_indent + line.lstrip(" \t"))
            continue
        levels = []
        # Legacy italicized dash rows are prose, even when indented in the editor.
        if stripped.startswith(("*- ", "_- ")):
            line = line[4:] if line.startswith("    ") else line.lstrip("\t")
        normalized.append(line)
    return "\n".join(normalized)


def _preserve_prose_indentation(text: str) -> str:
    """Keep editor indentation on prose lines instead of HTML collapsing it.

    Lists retain their structural indentation; fenced and standalone four-space
    code blocks continue to use Markdown's code rendering.
    """
    output: list[str] = []
    fence = ""
    prose: bool | None = None
    for line in text.splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            value = marker.group(1)
            if not fence:
                fence = value
            elif value[0] == fence[0] and len(value) >= len(fence):
                fence = ""
            prose = None
            output.append(line)
            continue
        if fence:
            output.append(line)
            continue
        if not line.strip():
            prose = None
            output.append(line)
            continue
        if prose is None:
            stripped = line.lstrip(" \t")
            structural = re.match(r"(?:[*+-]\s|\d+\.\s|#{1,6}\s|[>|<]|[-*_]{3,}\s*$)", stripped)
            prose = not structural and not line.startswith("    ")
        if prose:
            leading = re.match(r"[ \t]*", line).group()
            line = "&#160;" * len(leading.expandtabs(4)) + line[len(leading):]
        output.append(line)
    return "\n".join(output)


def _rewrite_outside_code(text: str, pattern: str, replacement: str) -> str:
    normalized: list[str] = []
    in_fence = False
    fence_marker = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            marker = stripped[:3]
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif marker == fence_marker:
                in_fence = False
                fence_marker = ""
            normalized.append(line)
            continue
        if in_fence:
            normalized.append(line)
            continue
        parts = line.split("`")
        for index in range(0, len(parts), 2):
            parts[index] = re.sub(pattern, replacement, parts[index])
        normalized.append("`".join(parts))
    return "\n".join(normalized)


def _rewrite_strikethrough(text: str) -> str:
    return _rewrite_outside_code(text, r"~~(.*?)~~", r"<del>\1</del>")


def _rewrite_highlight(text: str) -> str:
    return _rewrite_outside_code(text, r"==(.+?)==", r"<mark>\1</mark>")


def _rewrite_markdown_image_sizes(text: str) -> str:
    def replace(match: re.Match) -> str:
        alt = html.escape(match.group("alt") or "", quote=True)
        path = html.escape(match.group("path") or "", quote=True)
        title = match.group("title")
        title_attr = f' title="{html.escape(title, quote=True)}"' if title else ""
        width = match.group("width")
        # QTextDocument reads the HTML width attribute, but ignores CSS image
        # widths. Keep both for the native reading view and browser renderers.
        return f'<img src="{path}" alt="{alt}" width="{width}" style="width: {width}px;"{title_attr} />'

    return _IMAGE_MD_SIZE_RE.sub(replace, text)


def _rewrite_zim_links(text: str) -> str:
    def replace(match: re.Match) -> str:
        target = (match.group("target") or "").strip()
        label = (match.group("label") or "").strip()
        if target.startswith((":", "/")):
            return (
                f'<a href="{vault_link_href(target)}">'
                f'{html.escape(label or target.lstrip(":"))}</a>'
            )
        if target.startswith(("http://", "https://")):
            return f"[{label or target}]({target})"
        return label or target.lstrip(":")

    output: list[str] = []
    fence = ""
    for line in text.splitlines(keepends=True):
        marker = re.match(r"\s*(`{3,}|~{3,})", line)
        if marker:
            value = marker.group(1)
            if not fence:
                fence = value
            elif value[0] == fence[0] and len(value) >= len(fence):
                fence = ""
            output.append(line)
        elif fence:
            output.append(line)
        else:
            parts = re.split(r"(`+[^`]*`+)", line)
            output.append("".join(
                part if part.startswith("`") else _ZIM_LINK_RE.sub(replace, part)
                for part in parts
            ))
    return "".join(output)
