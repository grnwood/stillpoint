from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import re
from typing import Callable, Optional
from urllib.error import URLError
from urllib.request import Request, urlopen

from sp.app import config
from sp.vault_boundary import validate_vault_root
from sp.app.quickcapture_common import (
    QUICK_CAPTURE_ATTACHMENT_PLACEHOLDER_RE,
    append_quick_capture_section,
    format_attachment_link,
    quick_capture_destination_options,
    resolve_attachment_placeholders,
)
from sp.app.ui.quick_capture_overlay import QuickCaptureOverlay
from sp.app.capture_triage import capture_header, invalidate_triage_cache, new_capture_id
from sp.server.adapters import files
from sp.server.adapters.files import FileAccessError, PAGE_SUFFIX


def _default_api_base() -> str:
    base = os.getenv("ZIMX_API_BASE")
    if base:
        return base.rstrip("/")
    base_path = Path.home() / ".stillpoint" / "api-base"
    try:
        stored = base_path.read_text(encoding="utf-8").strip()
    except OSError:
        stored = ""
    if stored:
        return stored.rstrip("/")
    host = os.getenv("SP_HOST", "127.0.0.1")
    port = os.getenv("ZIMX_PORT", "8765")
    return f"http://{host}:{port}"


def _load_local_ui_token() -> Optional[str]:
    env_token = os.getenv("ZIMX_LOCAL_UI_TOKEN")
    if env_token:
        return env_token.strip()
    try:
        return (Path.home() / ".stillpoint" / "local-ui-token").read_text(
            encoding="utf-8"
        ).strip() or None
    except OSError:
        return None


def _show_overlay_via_api(base: str, token: Optional[str]) -> bool:
    headers = {"X-Local-UI-Token": token} if token else {}
    request = Request(
        f"{base.rstrip('/')}/api/ui/quick-capture",
        data=b"",
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(request, timeout=1.5) as response:
            return response.status == 200
    except (OSError, URLError):
        return False


def _parse_hotkey_text(text_arg: Optional[str]) -> Optional[str]:
    if text_arg is not None and text_arg.strip():
        return text_arg.strip()
    return None


def _prompt_overlay(
    *,
    vault_options: Optional[list[dict[str, str]]] = None,
    selected_vault: Optional[str] = None,
    show_vault_picker: bool = False,
    destination_options: list[dict],
    selected_destination: dict,
    on_submit: Optional[
        Callable[[str, list[dict], Optional[str], dict], dict]
    ] = None,
) -> tuple[Optional[str], list[dict], Optional[str], dict]:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from sp.app.gui_gc import install_gui_gc
    install_gui_gc(app)
    result: dict[str, object] = {
        "text": None,
        "attachments": [],
        "vault_path": selected_vault,
        "destination": dict(selected_destination),
    }

    def _on_capture(text: str, attachments: list[dict], vault_path: Optional[str]) -> None:
        result["text"] = text
        result["attachments"] = attachments
        if vault_path:
            result["vault_path"] = vault_path
        app.quit()

    def _on_capture_with_destination(
        text: str,
        attachments: list[dict],
        vault_path: Optional[str],
        destination: dict,
    ) -> dict:
        if on_submit is not None:
            return on_submit(text, attachments, vault_path, destination)
        _on_capture(text, attachments, vault_path)
        result["destination"] = dict(destination)
        return {"ok": True, "destination": destination.get("label")}

    overlay = QuickCaptureOverlay(
        parent=None,
        on_capture=_on_capture,
        vault_options=vault_options if show_vault_picker else None,
        selected_vault=selected_vault,
        destination_options=destination_options,
        selected_destination=selected_destination,
        on_capture_with_destination=_on_capture_with_destination,
    )
    overlay.finished.connect(app.quit)
    overlay.show()
    overlay.raise_()
    overlay.activateWindow()
    overlay.input.setFocus()
    app.exec()
    return (
        result.get("text"),
        result.get("attachments") or [],
        result.get("vault_path"),
        dict(result.get("destination") or selected_destination),
    )


def _colon_to_page_path(colon_path: str) -> str:
    cleaned = (colon_path or "").strip()
    if cleaned.startswith(":"):
        cleaned = cleaned.lstrip(":")
    if "#" in cleaned:
        cleaned = cleaned.split("#", 1)[0]
    cleaned = cleaned.strip()
    if not cleaned:
        raise ValueError("Custom capture page is required.")
    parts = [part.strip() for part in cleaned.split(":") if part.strip()]
    if not parts:
        raise ValueError("Custom capture page is required.")
    parts = [part.replace("_", " ") for part in parts]
    folder_path = "/".join(parts)
    file_name = f"{parts[-1]}{PAGE_SUFFIX}"
    return f"/{folder_path}/{file_name}"


def _resolve_custom_page_ref(page_ref: str) -> str:
    raw = (page_ref or "").strip()
    if not raw:
        raise ValueError("Custom capture page is required.")
    if raw.startswith("/"):
        return raw
    if "/" in raw:
        return f"/{raw}"
    return _colon_to_page_path(raw)


def _format_image_link(name: str, width: Optional[int]) -> str:
    return format_attachment_link(name, width, is_image=True)


def _resolve_attachment_placeholders(text: str, images: Optional[list[dict]] = None) -> tuple[str, list[str]]:
    return resolve_attachment_placeholders(text, images)


def _build_quick_capture_entry(
    text: str,
    timestamp: str,
    images: Optional[list[dict]] = None,
    *,
    capture_id: Optional[str] = None,
    inbox: bool = False,
) -> list[str]:
    text, trailing_image_lines = _resolve_attachment_placeholders(text, images)
    lines = [line.rstrip() for line in text.splitlines()]
    if not lines:
        return []
    first = capture_header(timestamp, capture_id=capture_id, inbox=inbox)
    note_lines = [f"  {line}" for line in lines]
    return [first] + note_lines + trailing_image_lines + ["", "---"]


def _append_quick_capture_section(content: str, entry_lines: list[str]) -> str:
    return append_quick_capture_section(content, entry_lines)


def _resolve_page_mode(page_arg: Optional[str]) -> tuple[str, Optional[str]]:
    if page_arg:
        return "custom", page_arg
    mode = config.load_quick_capture_page_mode()
    if mode == "custom":
        return "custom", config.load_quick_capture_custom_page()
    return "today", None


def _capture_to_files(
    vault_root: Path,
    page_mode: str,
    page_ref: Optional[str],
    text: str,
    attachments: Optional[list[dict]] = None,
) -> str:
    return str(
        _capture_to_files_result(vault_root, page_mode, page_ref, text, attachments)["path"]
    )


_LOCAL_CAPTURE_UNDO: dict[str, dict] = {}


def _capture_to_files_result(
    vault_root: Path,
    page_mode: str,
    page_ref: Optional[str],
    text: str,
    attachments: Optional[list[dict]] = None,
) -> dict:
    vault_root = validate_vault_root(vault_root)
    config.init_settings()
    config.set_active_vault(str(vault_root))
    if page_mode == "today":
        target, _created = files.ensure_journal_today(vault_root, template=None)
        rel_path = f"/{target.relative_to(vault_root).as_posix()}"
    else:
        rel_path = _resolve_custom_page_ref(page_ref or "")
        # Ensure custom capture folder exists so read_file can scaffold page content.
        try:
            (vault_root / rel_path.lstrip("/")).resolve().parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
    content = files.read_file(vault_root, rel_path)
    from datetime import datetime

    now = datetime.now()
    if rel_path.startswith("/Journal/"):
        timestamp = now.strftime("%I:%M %p").lower()
    else:
        timestamp = f"{now:%Y-%m-%d}: {now.strftime('%I:%M%p').lower()}"
    capture_id = new_capture_id()
    triage = False
    saved_images = _persist_attachments(vault_root, rel_path, attachments or [])
    entry_lines = _build_quick_capture_entry(
        text, timestamp, saved_images, capture_id=capture_id if triage else None, inbox=triage
    )
    updated = _append_quick_capture_section(content, entry_lines)
    files.write_file(vault_root, rel_path, updated)
    if triage:
        invalidate_triage_cache(vault_root)
    _LOCAL_CAPTURE_UNDO[capture_id] = {
        "vault_root": str(vault_root),
        "path": rel_path,
        "before": content,
        "after": updated,
        "attachments": [item.get("stored_path") for item in saved_images if item.get("stored_path")],
    }
    if len(_LOCAL_CAPTURE_UNDO) > 50:
        _LOCAL_CAPTURE_UNDO.pop(next(iter(_LOCAL_CAPTURE_UNDO)))
    return {"ok": True, "id": capture_id, "path": rel_path}


def _submit_local_capture(
    *,
    fallback_vault: str,
    text: str,
    attachments: list[dict],
    selected_vault: Optional[str],
    destination: dict,
) -> dict:
    """Write an overlay capture before returning its success receipt."""
    page_mode = str(destination.get("page_mode") or "today")
    page_ref = destination.get("page_ref")
    if page_mode == "custom" and not page_ref:
        return {"ok": False, "error": "Custom capture page is required."}

    vault_root = Path(str(selected_vault or fallback_vault)).expanduser().resolve()
    try:
        receipt = _capture_to_files_result(
            vault_root,
            page_mode,
            page_ref,
            text,
            attachments,
        )
    except (FileAccessError, OSError, ValueError) as exc:
        return {"ok": False, "error": f"Quick Capture error: {exc}"}
    except Exception as exc:
        return {"ok": False, "error": f"Quick Capture error: {exc}"}

    destination_label = (
        destination.get("label") or destination.get("page_ref") or "Today's Journal"
    )
    receipt.update(
        {
            "created": datetime.now().isoformat(timespec="seconds"),
            "destination": f"{destination_label} — {vault_root.name}",
            "excerpt": text.replace("\n", " ")[:160],
            "vault_path": str(vault_root),
            "kind": "local",
            "page_mode": page_mode,
            "page_ref": str(page_ref or ""),
        }
    )
    config.add_quick_capture_history(receipt)
    return receipt


def _undo_file_capture(capture_id: str) -> dict:
    receipt = _LOCAL_CAPTURE_UNDO.get(str(capture_id or ""))
    if not receipt:
        return {"ok": False, "error": "That capture can no longer be undone."}
    vault_root = Path(receipt["vault_root"])
    rel_path = str(receipt["path"])
    if files.read_file(vault_root, rel_path) != receipt["after"]:
        return {"ok": False, "error": "The destination page changed after capture; undo was not applied."}
    files.write_file(vault_root, rel_path, receipt["before"])
    invalidate_triage_cache(vault_root)
    for raw_path in receipt.get("attachments") or []:
        path = Path(str(raw_path))
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass
    _LOCAL_CAPTURE_UNDO.pop(capture_id, None)
    config.remove_quick_capture_history(capture_id)
    return {"ok": True, "path": rel_path}


def _resolve_homebase_ref_to_path(value: str) -> Optional[str]:
    ref = str(value or "").strip()
    if not ref.startswith("homebase::"):
        return None
    for profile in config.load_homebase_vault_profiles():
        profile_id = str(profile.get("id") or "").strip()
        if profile_id != ref:
            continue
        local_path = str(profile.get("path") or "").strip()
        return local_path or None
    parts = ref.split("::", 3)
    if len(parts) == 4:
        local_path = parts[3].strip()
        return local_path or None
    return None


def _resolve_local_vault_path(vault_arg: Optional[str]) -> Optional[str]:
    if vault_arg:
        if vault_arg.startswith("remote::"):
            return None
        if vault_arg.startswith("homebase::"):
            return _resolve_homebase_ref_to_path(vault_arg)
        return vault_arg
    configured = config.load_quick_capture_vault()
    if configured:
        if configured.startswith("remote::"):
            return None
        if configured.startswith("homebase::"):
            return _resolve_homebase_ref_to_path(configured)
        return configured
    last = config.load_last_vault()
    if isinstance(last, str) and not last.startswith("remote::"):
        return last
    return None


def _local_vault_options() -> list[dict[str, str]]:
    options: list[dict[str, str]] = []
    seen: set[str] = set()
    configured = config.load_quick_capture_vault()
    if configured and not configured.startswith("remote::"):
        if configured.startswith("homebase::"):
            configured = _resolve_homebase_ref_to_path(configured)
        if configured and configured not in seen:
            options.append({"name": Path(configured).name, "path": configured})
            seen.add(configured)
    last = config.load_last_vault()
    if isinstance(last, str) and last and not last.startswith("remote::"):
        if last not in seen:
            options.append({"name": Path(last).name, "path": last})
            seen.add(last)
    for entry in config.load_known_vaults():
        path = entry.get("path")
        if not path or path.startswith("remote::"):
            continue
        if path in seen:
            continue
        options.append({"name": entry.get("name") or Path(path).name, "path": path})
        seen.add(path)
    for profile in config.load_homebase_vault_profiles():
        path = str(profile.get("path") or "").strip()
        if not path or path in seen:
            continue
        options.append({"name": str(profile.get("name") or Path(path).name), "path": path})
        seen.add(path)
    return options


def _persist_attachments(vault_root: Path, page_path: str, attachments: list[dict]) -> list[dict]:
    if not attachments:
        return []
    rel_file_path = page_path.lstrip("/")
    folder = (vault_root / rel_file_path).resolve().parent
    folder.mkdir(parents=True, exist_ok=True)
    existing = {p.name for p in folder.iterdir() if p.is_file()}
    saved: list[dict] = []

    def sanitize_name(name: str) -> str:
        cleaned = (name or "").strip().replace("\\", "_").replace("/", "_")
        cleaned = re.sub(r"\s+", "_", cleaned)
        cleaned = re.sub(r"[^A-Za-z0-9._()-]", "_", cleaned)
        if cleaned in ("", ".", ".."):
            cleaned = "attachment"
        return cleaned

    def unique_name(base: str) -> str:
        base = sanitize_name(base)
        if base not in existing:
            existing.add(base)
            return base
        stem = Path(base).stem
        suffix = Path(base).suffix
        idx = 1
        while True:
            candidate = f"{stem}_{idx}{suffix}"
            if candidate not in existing:
                existing.add(candidate)
                return candidate
            idx += 1

    def next_paste_name() -> str:
        idx = 1
        while True:
            candidate = f"paste_image_{idx:03d}.png"
            if candidate not in existing:
                existing.add(candidate)
                return candidate
            idx += 1

    for entry in attachments:
        if entry.get("kind") == "file":
            path = entry.get("path")
            if not isinstance(path, Path):
                continue
            if not path.exists():
                continue
            target_name = unique_name(path.name)
            target_path = folder / target_name
            target_path.write_bytes(path.read_bytes())
            saved.append(
                {
                    "name": target_name,
                    "width": entry.get("width"),
                    "placeholder": entry.get("placeholder"),
                    "is_image": bool(entry.get("is_image", entry.get("width") is not None)),
                    "stored_path": str(target_path),
                }
            )
            continue
        image = entry.get("image")
        if image is None:
            continue
        target_name = next_paste_name()
        target_path = folder / target_name
        if image.save(str(target_path), "PNG"):
            saved.append(
                {
                    "name": target_name,
                    "width": entry.get("width"),
                    "placeholder": entry.get("placeholder"),
                    "is_image": True,
                    "stored_path": str(target_path),
                }
            )
    return saved


def run_quick_capture_lite(
    *,
    vault: Optional[str],
    page: Optional[str],
    text: Optional[str],
) -> int:
    config.init_settings()
    capture_text = _parse_hotkey_text(text)
    if not capture_text and _show_overlay_via_api(
        _default_api_base(), _load_local_ui_token()
    ):
        return 0
    path = _resolve_local_vault_path(vault)
    if not path:
        print("Quick Capture error: no local vault configured.")
        return 1
    attachments: list[dict] = []
    selected_vault = path
    page_mode, page_ref = _resolve_page_mode(page)
    if not capture_text:
        options = _local_vault_options()
        destination_options, selected_destination = quick_capture_destination_options(
            page_mode, page_ref, config.load_quick_capture_history()
        )

        saved_in_overlay = False

        def _submit_overlay_capture(
            overlay_text: str,
            overlay_attachments: list[dict],
            overlay_vault: Optional[str],
            overlay_destination: dict,
        ) -> dict:
            nonlocal saved_in_overlay
            receipt = _submit_local_capture(
                fallback_vault=path,
                text=overlay_text,
                attachments=overlay_attachments,
                selected_vault=overlay_vault,
                destination=overlay_destination,
            )
            saved_in_overlay = bool(receipt.get("ok"))
            return receipt

        capture_text, attachments, selected_vault, selected_destination = _prompt_overlay(
            vault_options=options,
            selected_vault=path,
            show_vault_picker=vault is None,
            destination_options=destination_options,
            selected_destination=selected_destination,
            on_submit=_submit_overlay_capture,
        )
        if saved_in_overlay:
            return 0
        page_mode = str(selected_destination.get("page_mode") or "today")
        page_ref = selected_destination.get("page_ref")
    if not capture_text:
        return 0
    if page_mode == "custom" and not page_ref:
        print("Quick Capture error: custom page not configured.")
        return 1
    try:
        _capture_to_files(
            Path(str(selected_vault or path)).expanduser().resolve(),
            page_mode,
            page_ref,
            capture_text,
            attachments,
        )
    except FileAccessError as exc:
        print(f"Quick Capture error: {exc}")
        return 1
    except Exception as exc:
        print(f"Quick Capture error: {exc}")
        return 1
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="StillPoint Quick Capture (Lite)")
    parser.add_argument("--vault", help="Vault path or remote:: ref (optional)")
    parser.add_argument("--page", help="Custom page (colon path or /path)")
    parser.add_argument("--text", help="Capture text (omit to read from stdin)")
    args = parser.parse_args(argv)
    return run_quick_capture_lite(vault=args.vault, page=args.page, text=args.text)


if __name__ == "__main__":
    raise SystemExit(main())
