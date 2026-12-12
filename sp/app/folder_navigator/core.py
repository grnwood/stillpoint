"""Filesystem-only policies for Folder Navigator. No Stillpoint server imports."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import codecs
import fnmatch
import os
import re
import stat
import tempfile
from typing import Callable, Iterator

MAX_EDIT_BYTES = int(os.environ.get("STILLPOINT_FOLDER_MAX_EDIT_BYTES", 8 * 1024 * 1024))
MAX_RICH_MARKDOWN_BYTES = int(
    os.environ.get("STILLPOINT_FOLDER_MAX_RICH_MARKDOWN_BYTES", 512 * 1024)
)
MAX_RICH_MARKDOWN_LINES = int(
    os.environ.get("STILLPOINT_FOLDER_MAX_RICH_MARKDOWN_LINES", 5_000)
)
MAX_RICH_MARKDOWN_LINE_CHARS = int(
    os.environ.get("STILLPOINT_FOLDER_MAX_RICH_MARKDOWN_LINE_CHARS", 2_048)
)
MAX_SEARCH_BYTES = int(os.environ.get("STILLPOINT_FOLDER_MAX_SEARCH_BYTES", 2 * 1024 * 1024))
MAX_RESULTS = int(os.environ.get("STILLPOINT_FOLDER_MAX_RESULTS", 1000))
MAX_IMAGE_PIXELS = int(os.environ.get("STILLPOINT_FOLDER_MAX_IMAGE_PIXELS", 40_000_000))
MAX_CONCURRENT_WORK = int(os.environ.get("STILLPOINT_FOLDER_MAX_WORKERS", 2))
MAX_DIRECTORY_ENTRIES = int(
    os.environ.get("STILLPOINT_FOLDER_MAX_DIRECTORY_ENTRIES", 750)
)
MAX_INDEX_FILES = int(os.environ.get("STILLPOINT_FOLDER_MAX_INDEX_FILES", 100_000))
MAX_INDEX_SECONDS = float(os.environ.get("STILLPOINT_FOLDER_MAX_INDEX_SECONDS", 10.0))
DEFAULT_PRUNED_DIRECTORY_NAMES = frozenset({
    ".stillpoint",
    ".sp_folder",
    ".git",
    ".hg",
    ".svn",
    ".angular",
    ".astro",
    ".aws-sam",
    ".build",
    ".cache",
    ".gradle",
    ".mypy_cache",
    ".next",
    ".netlify",
    ".nox",
    ".nuxt",
    ".output",
    ".parcel-cache",
    ".pnpm-store",
    ".pytest_cache",
    ".ruff_cache",
    ".serverless",
    ".svelte-kit",
    ".terraform",
    ".turbo",
    ".vercel",
    ".vite",
    ".tox",
    ".venv",
    "venv",
    "__pycache__",
    "bower_components",
    "build",
    "coverage",
    "cmakefiles",
    "deriveddata",
    "dist",
    "htmlcov",
    "jspm_packages",
    "meson-info",
    "meson-logs",
    "meson-private",
    "node_modules",
    "out",
    "pods",
    "site-packages",
    "storybook-static",
    "target",
})
DEFAULT_PRUNED_DIRECTORY_GLOBS = frozenset({
    "*.dist-info",
    "*.egg-info",
    "bazel-*",
    "cmake-build-*",
})
DEFAULT_PRUNED_FILE_SUFFIXES = frozenset({
    ".a",
    ".class",
    ".dll",
    ".dylib",
    ".exe",
    ".jar",
    ".o",
    ".pdb",
    ".pyc",
    ".pyo",
    ".so",
    ".war",
    ".wasm",
})
DEFAULT_PRUNED_FILE_GLOBS = frozenset({
    ".stillpoint_folder_navigator.json",
    "*.css.map",
    "*.js.map",
    "*.min.css",
    "*.min.js",
})


def pruned_directory_name(
    name: str,
    names: frozenset[str] | set[str] = DEFAULT_PRUNED_DIRECTORY_NAMES,
    patterns: frozenset[str] | set[str] = DEFAULT_PRUNED_DIRECTORY_GLOBS,
) -> bool:
    """Return whether a directory is a conservative generated/dependency tree."""
    folded = name.casefold()
    return folded in names or any(
        fnmatch.fnmatch(folded, pattern.casefold()) for pattern in patterns
    )


def pruned_file_name(
    name: str,
    suffixes: frozenset[str] | set[str] = DEFAULT_PRUNED_FILE_SUFFIXES,
    patterns: frozenset[str] | set[str] = DEFAULT_PRUNED_FILE_GLOBS,
) -> bool:
    """Return whether a file is a compiler/minifier artifact, not authored text."""
    folded = name.casefold()
    return (
        any(folded.endswith(suffix.casefold()) for suffix in suffixes)
        or any(fnmatch.fnmatch(folded, pattern.casefold()) for pattern in patterns)
    )


def pruned_relative_path(relative: Path) -> bool:
    """Apply the generated-output policy to a root-relative path."""
    return (
        any(pruned_directory_name(part) for part in relative.parts[:-1])
        or pruned_file_name(relative.name)
    )


def rich_markdown_fallback_reason(text: str, byte_size: int) -> str | None:
    """Explain why Folder Navigator should avoid its expensive rich renderer."""
    if byte_size > MAX_RICH_MARKDOWN_BYTES:
        return f"file size {byte_size / (1024 * 1024):.1f} MB"
    line_count = text.count("\n") + 1
    if line_count > MAX_RICH_MARKDOWN_LINES:
        return f"{line_count:,} lines"
    longest = 0
    line_start = 0
    for index, character in enumerate(text):
        if character == "\n":
            longest = max(longest, index - line_start)
            line_start = index + 1
            if longest > MAX_RICH_MARKDOWN_LINE_CHARS:
                return f"a {longest:,}-character line"
    longest = max(longest, len(text) - line_start)
    if longest > MAX_RICH_MARKDOWN_LINE_CHARS:
        return f"a {longest:,}-character line"
    return None


def inside(root: Path, candidate: Path) -> bool:
    """Resolve links before checking boundaries (also handles case on Windows)."""
    try:
        root_path = os.path.normcase(str(root.resolve(strict=True)))
        target = os.path.normcase(str(candidate.resolve(strict=True)))
        return os.path.commonpath((root_path, target)) == root_path
    except (OSError, ValueError):
        return False


def fingerprint(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.stat()
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size
    except OSError:
        return None


@dataclass
class TextFile:
    text: str
    encoding: str
    newline: str
    fingerprint: tuple[int, int, int, int]


def read_text(path: Path, limit: int = MAX_EDIT_BYTES) -> TextFile:
    before = fingerprint(path)
    if before is None:
        raise OSError(f"File is unavailable: {path}")
    if before[3] > limit:
        raise ValueError(f"File exceeds the {limit // (1024 * 1024)} MiB text limit")
    data = path.read_bytes()
    encoding = "utf-8"
    if data.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    elif data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        encoding = "utf-16"
    if b"\0" in data[:8192] and encoding != "utf-16":
        raise ValueError("Binary content cannot be edited as text")
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as exc:
        raise ValueError("Text encoding is uncertain; open in the default application") from exc
    if any(ord(c) < 32 and c not in "\t\n\r\f" for c in text[:8192]):
        raise ValueError("Binary control characters cannot be edited as text")
    newline = "\r\n" if "\r\n" in text else ("\r" if "\r" in text else "\n")
    return TextFile(text.replace("\r\n", "\n").replace("\r", "\n"), encoding, newline, before)


class ConflictError(Exception):
    pass


def atomic_save(path: Path, text: str, loaded: TextFile, *, overwrite: bool = False) -> tuple[int, int, int, int]:
    if not overwrite and fingerprint(path) != loaded.fingerprint:
        raise ConflictError(f"{path.name} changed on disk since it was opened")
    data = text.replace("\n", loaded.newline).encode(loaded.encoding)
    mode = stat.S_IMODE(path.stat().st_mode)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        if not overwrite and fingerprint(path) != loaded.fingerprint:
            raise ConflictError(f"{path.name} changed while saving")
        os.replace(temporary, path)
        return fingerprint(path)  # type: ignore[return-value]
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def fuzzy_score(query: str, relative: str, *, recent: bool = False, opened: bool = False) -> int | None:
    query = query.casefold().replace("\\", "/")
    relative = relative.casefold().replace("\\", "/")
    name = relative.rsplit("/", 1)[-1]
    if not query:
        return (100 if opened else 0) + (50 if recent else 0)
    pos = -1
    score = 0
    for char in query:
        next_pos = relative.find(char, pos + 1)
        if next_pos < 0:
            return None
        score += 9 if next_pos == pos + 1 else 1
        if next_pos == 0 or relative[next_pos - 1] in "/._- ":
            score += 15
        pos = next_pos
    if query in name:
        score += 80
    if name.startswith(query):
        score += 40
    if query in relative:
        score += 15
    return score + (25 if opened else 0) + (12 if recent else 0) - len(relative) // 12


def ignored(relative: str, patterns: list[str]) -> bool:
    """Basic ignore matcher; git check-ignore is used for full Git semantics in a worktree."""
    result = False
    for pattern in patterns:
        rule = pattern.strip()
        if not rule or rule.startswith("#"):
            continue
        negate = rule.startswith("!")
        rule = rule.lstrip("!").lstrip("/")
        if fnmatch.fnmatch(relative, rule) or fnmatch.fnmatch(relative.rsplit("/", 1)[-1], rule):
            result = not negate
    return result


def walk_files(
    root: Path,
    scope: Path,
    *,
    hidden: bool = False,
    ignore: Callable[[Path], bool] | None = None,
    canceled: Callable[[], bool] = lambda: False,
    max_directory_entries: int | None = None,
    skipped: Callable[[Path, int], None] | None = None,
    pruned_names: frozenset[str] | set[str] = DEFAULT_PRUNED_DIRECTORY_NAMES,
) -> Iterator[Path]:
    """Walk without following directory links, yielding only canonical in-root files."""
    if not inside(root, scope):
        return
    for directory, directories, files in os.walk(scope, followlinks=False):
        if canceled():
            return
        base = Path(directory)
        entry_count = len(directories) + len(files)
        if max_directory_entries and entry_count > max_directory_entries:
            directories[:] = []
            if skipped:
                skipped(base, entry_count)
            continue
        directories[:] = [name for name in directories if not pruned_directory_name(name, pruned_names)
                          and (hidden or not name.startswith("."))
                          and inside(root, base / name) and not (base / name).is_symlink()
                          and not (ignore and ignore(base / name))]
        for name in files:
            if canceled():
                return
            path = base / name
            if (hidden or not name.startswith(".")) and not pruned_file_name(name) and inside(root, path) \
                    and ".sp_folder" not in path.relative_to(root).parts \
                    and not (ignore and ignore(path)):
                yield path


def matching_tree_folders(
    scope: Path,
    *,
    file_matches: Callable[[str], bool],
    folder_matches: Callable[[str], bool],
    hidden: bool,
    canceled: Callable[[], bool],
) -> tuple[set[Path], set[Path]]:
    """Find name matches and the directories needed to reach them."""
    matching_folders = set()
    parents = set()
    for directory, directories, files in os.walk(scope, followlinks=False):
        if canceled():
            break
        if not hidden:
            directories[:] = [name for name in directories if not name.startswith(".")]
        base = Path(directory)
        named_folders = {base / name for name in directories if folder_matches(name)}
        matching_folders.update(named_folders)
        if named_folders or any(
            (hidden or not name.startswith(".")) and file_matches(name) for name in files
        ):
            parent = base
            while parent not in parents:
                parents.add(parent)
                if parent == scope:
                    break
                parent = parent.parent
    return matching_folders | parents, parents


def content_matches(text: str, query: str, *, case: bool = False, whole: bool = False, regex: bool = False):
    flags = 0 if case else re.IGNORECASE
    pattern = query if regex else re.escape(query)
    if whole:
        pattern = rf"\b(?:{pattern})\b"
    expression = re.compile(pattern, flags)
    for number, line in enumerate(text.splitlines(), 1):
        if expression.search(line):
            yield number, line.strip()[:220]
