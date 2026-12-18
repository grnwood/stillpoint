"""Filesystem operations shared by local and remote attachment management."""
from pathlib import Path
import errno
import os
import re
import shutil


def _move_without_replacing(source: Path, destination: Path) -> None:
    """Move a file while refusing to overwrite a concurrently created target."""
    try:
        os.link(source, destination)
    except OSError as exc:
        if exc.errno not in {errno.EXDEV, errno.EPERM, errno.ENOTSUP}:
            raise
        created = False
        try:
            with source.open("rb") as incoming, destination.open("xb") as outgoing:
                created = True
                shutil.copyfileobj(incoming, outgoing)
            shutil.copystat(source, destination)
        except OSError:
            if created:
                destination.unlink()
            raise
    try:
        source.unlink()
    except OSError:
        destination.unlink()
        raise


def move_attachments(root: Path, page_path: str, target_page_path: str,
                     attachment_paths: list[str]) -> list[tuple[Path, Path]]:
    """Move selected attachments into another page's folder, preserving names."""
    from sp.server.adapters.files import _resolve_page_for_read, PAGE_SUFFIXES

    root = root.resolve()
    page = _resolve_page_for_read((root / page_path.lstrip("/")).resolve()).resolve()
    target = _resolve_page_for_read((root / target_page_path.lstrip("/")).resolve()).resolve()
    if not page.is_relative_to(root) or not target.is_relative_to(root):
        raise ValueError("Both pages must be inside the vault.")
    if page.suffix.lower() not in PAGE_SUFFIXES or target.suffix.lower() not in PAGE_SUFFIXES:
        raise ValueError("Choose a destination page for the attachments.")
    if not page.is_file() or not target.is_file():
        raise FileNotFoundError("The source and destination pages must exist.")
    if not attachment_paths:
        raise ValueError("Select at least one attachment to move.")
    if page.parent == target.parent:
        return []
    planned = []
    seen = set()
    for path in attachment_paths:
        source = (root / path.lstrip("/")).resolve()
        if not source.is_relative_to(root) or source.parent != page.parent or source == page:
            raise ValueError("Select attachments belonging to the current page.")
        if source in seen:
            continue
        seen.add(source)
        if not source.is_file():
            raise FileNotFoundError(f"Attachment not found: {source.name}")
        destination = target.parent / source.name
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"{source.name} already exists on the destination page.")
        planned.append((source, destination))
    moved = []
    try:
        for source, destination in planned:
            _move_without_replacing(source, destination)
            moved.append((source, destination))
    except OSError as exc:
        failures = []
        for source, destination in reversed(moved):
            try:
                _move_without_replacing(destination, source)
            except OSError:
                failures.append(destination.name)
        if failures:
            raise OSError("Move failed; these attachments remain at the destination: "
                          + ", ".join(failures)) from exc
        raise
    return moved


def rename_attachment(root: Path, page_path: str, attachment_path: str, name: str) -> Path:
    """Rename a sibling attachment without replacing the page or another file."""
    if not name.strip() or name in {".", ".."} or any(c in name for c in '/\\\x00\r\n'):
        raise ValueError("Enter a filename without folders or line breaks.")
    root = root.resolve()
    page = (root / page_path.lstrip("/")).resolve()
    source = (root / attachment_path.lstrip("/")).resolve()
    if not page.is_relative_to(root) or not source.is_relative_to(root):
        raise ValueError("The attachment must be inside the vault.")
    if source == page or source.parent != page.parent or (
        source.exists() and page.exists() and source.samefile(page)
    ):
        raise ValueError("Select an attachment belonging to this page.")
    if not source.is_file():
        raise FileNotFoundError(f"Attachment not found: {source.name}")
    destination = source.with_name(name)
    if destination == page:
        raise ValueError("The attachment cannot replace the page file.")
    if destination == source:
        return source
    if destination.exists() or destination.is_symlink():
        case_only = name.casefold() == source.name.casefold() and destination.samefile(source)
        if not case_only:
            raise FileExistsError(f"A file named {name} already exists.")
    source.rename(destination)
    return destination


def _copy_without_replacing(source: Path, destination: Path) -> None:
    created = False
    try:
        with source.open("rb") as incoming, destination.open("xb") as outgoing:
            created = True
            shutil.copyfileobj(incoming, outgoing)
        shutil.copystat(source, destination)
    except OSError:
        if created:
            destination.unlink()
        raise


def _copy_name_parts(name: str) -> tuple[str, str]:
    suffix = next((extension for extension in (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst")
                   if name.casefold().endswith(extension)), Path(name).suffix)
    stem = name[:-len(suffix)] if suffix else name
    return re.sub(r"-copy\(\d+\)$", "", stem), name[len(stem):]


def copy_attachments(root: Path, page_path: str, attachment_paths: list[str]) -> list[tuple[Path, Path]]:
    """Copy sibling attachments to unused -copy(n) names, preserving the originals."""
    from sp.server.adapters.files import _resolve_page_for_read, PAGE_SUFFIXES

    root = root.resolve()
    page = _resolve_page_for_read((root / page_path.lstrip("/")).resolve()).resolve()
    if not page.is_relative_to(root) or page.suffix.lower() not in PAGE_SUFFIXES:
        raise ValueError("Choose a page inside the current vault.")
    if not page.is_file():
        raise FileNotFoundError("The current page must exist.")
    if not attachment_paths:
        raise ValueError("Select at least one attachment to copy.")
    sources, seen = [], set()
    for path in attachment_paths:
        candidate = root / path.lstrip("/")
        source = candidate.resolve()
        if (not source.is_relative_to(root) or source.parent != page.parent or source == page
                or (source.exists() and source.samefile(page))):
            raise ValueError("Select attachments belonging to the current page.")
        if not source.is_file():
            raise FileNotFoundError(f"Attachment not found: {candidate.name}")
        if source not in seen:
            sources.append((source, candidate.name))
            seen.add(source)
    existing = {path.name.casefold() for path in page.parent.iterdir()}
    copied = []
    try:
        for source, name in sources:
            stem, suffix = _copy_name_parts(name)
            number = 1
            while True:
                destination = page.parent / f"{stem}-copy({number}){suffix}"
                number += 1
                if destination.name.casefold() in existing:
                    continue
                try:
                    _copy_without_replacing(source, destination)
                except FileExistsError:
                    existing.add(destination.name.casefold())
                    continue
                copied.append((source, destination))
                existing.add(destination.name.casefold())
                break
    except OSError as exc:
        remaining = []
        for _source, destination in reversed(copied):
            try:
                destination.unlink()
            except OSError:
                remaining.append(destination.name)
        if remaining:
            raise OSError("Copy failed; these copies remain: " + ", ".join(remaining)) from exc
        raise
    return copied
