#!/usr/bin/env python3
"""Generate StillPoint diagram-editor icons from the checked-in SVG marks."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "sp" / "assets"
ICON_DIR = ASSETS / "icons"
PNG_DIR = ICON_DIR / "linux-png"
BASE = PNG_DIR / "stillpoint-1024x1024.png"
SIZES = (16, 24, 32, 48, 64, 128, 256, 512, 1024)
EDITORS = {
    "plantuml": (ASSETS / "puml_logo.svg", "PlantUML"),
    "mermaid": (ASSETS / "mmd-favicon.svg", "Mermaid"),
    "excalidraw": (ASSETS / "excalidraw-icon.svg", "Excalidraw"),
    "mindmap": (ASSETS / "mindmap.svg", "Mindmap"),
    "focus": (ASSETS / "focus-mode.svg", "Focus"),
    "audience": (ASSETS / "present-mode.svg", "Audience"),
    "link_navigator": (ASSETS / "link-navigator.svg", "LinkNavigator"),
    "tasks": (ASSETS / "complete-task.svg", "Tasks"),
    "calendar": (ASSETS / "calendar-days.svg", "Calendar"),
    "kanban": (ASSETS / "kanban.svg", "Kanban"),
    "ai": (ASSETS / "ai.svg", "AIChat"),
}


def render_svg(source: Path, destination: Path) -> None:
    inkscape = shutil.which("inkscape")
    if not inkscape:
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtSvg import QSvgRenderer
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        renderer = QSvgRenderer(str(source))
        if not renderer.isValid():
            raise SystemExit(f"Invalid SVG: {source}")
        image = QImage(390, 390, QImage.Format_ARGB32)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        renderer.render(painter, QRectF(0, 0, 390, 390))
        painter.end()
        if not image.save(str(destination)):
            raise SystemExit(f"Could not write {destination}")
        return
    subprocess.run(
        [
            inkscape,
            str(source),
            "--export-area-drawing",
            "--export-background-opacity=0",
            "--export-width=390",
            f"--export-filename={destination}",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def composite(mark_path: Path) -> Image.Image:
    base = Image.open(BASE).convert("RGBA")
    mark = Image.open(mark_path).convert("RGBA")
    mark.thumbnail((390, 390), Image.Resampling.LANCZOS)

    badge_size = 472
    badge_left = 536
    badge_top = 536
    shadow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    shadow_draw.ellipse(
        (badge_left + 10, badge_top + 14,
         badge_left + badge_size + 10, badge_top + badge_size + 14),
        fill=(0, 20, 55, 150),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    base.alpha_composite(shadow)

    badge = Image.new("RGBA", base.size, (0, 0, 0, 0))
    badge_draw = ImageDraw.Draw(badge)
    badge_draw.ellipse(
        (badge_left, badge_top, badge_left + badge_size, badge_top + badge_size),
        fill=(250, 253, 255, 255),
        outline=(18, 61, 112, 255),
        width=18,
    )
    base.alpha_composite(badge)

    mark_x = badge_left + (badge_size - mark.width) // 2
    mark_y = badge_top + (badge_size - mark.height) // 2
    base.alpha_composite(mark, (mark_x, mark_y))
    return base


def write_editor_assets(slug: str, display_name: str, master: Image.Image) -> None:
    generated: dict[int, Path] = {}
    for size in SIZES:
        output = PNG_DIR / f"{slug}-{size}x{size}.png"
        resized = master.resize((size, size), Image.Resampling.LANCZOS)
        resized.save(output, optimize=True)
        generated[size] = output

    master.save(
        ICON_DIR / f"{display_name}.ico",
        format="ICO",
        sizes=[(size, size) for size in SIZES if size <= 256],
    )
    master.save(ICON_DIR / f"{display_name}.icns", format="ICNS")


def composite_kanban(mark_path: Path) -> Image.Image:
    """Keep the board's existing dark badge and white Kanban mark."""
    base = Image.open(BASE).convert("RGBA")
    size = base.width
    edge = round(size * .46)
    offset = size - edge
    inset = max(2, round(size * .04))
    badge = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(badge).rounded_rectangle(
        (offset, offset, size, size), radius=round(size * .06), fill=(24, 49, 45, 255))
    base.alpha_composite(badge)
    mark = Image.open(mark_path).convert("RGBA").resize((edge - 2 * inset, edge - 2 * inset), Image.Resampling.LANCZOS)
    white = Image.new("RGBA", mark.size, (255, 255, 255, 255))
    white.putalpha(mark.getchannel("A"))
    base.alpha_composite(white, (offset + inset, offset + inset))
    return base


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--editor", action="append", choices=EDITORS, help="Generate only this icon set (repeatable).")
    args = parser.parse_args()
    if not BASE.is_file():
        raise SystemExit(f"StillPoint icon master not found: {BASE}")
    PNG_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stillpoint-editor-icons-") as temp_dir:
        temp = Path(temp_dir)
        for slug in args.editor or EDITORS:
            svg_path, display_name = EDITORS[slug]
            rendered = temp / f"{slug}.png"
            render_svg(svg_path, rendered)
            if slug == "ai":
                # The toolbar glyph is white; use the badge's dark blue ink.
                with Image.open(rendered) as source:
                    mark = Image.new("RGBA", source.size, (18, 61, 112, 255))
                    mark.putalpha(source.convert("RGBA").getchannel("A"))
                    mark.save(rendered)
            master = composite_kanban(rendered) if slug == "kanban" else composite(rendered)
            write_editor_assets(slug, display_name, master)
    print(f"Created diagram editor icons in {ICON_DIR}")


if __name__ == "__main__":
    main()
