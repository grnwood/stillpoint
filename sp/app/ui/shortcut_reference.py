"""Rich-text tables shared by the shortcut references."""

from html import escape

from PySide6.QtGui import QPalette


def shortcut_table_html(palette: QPalette, headings, rows) -> str:
    base = palette.color(QPalette.Base).name()
    stripe = palette.color(QPalette.AlternateBase).name()
    text = palette.color(QPalette.Text).name()
    header = palette.color(QPalette.Button).name()
    header_text = palette.color(QPalette.ButtonText).name()
    widths = (44, 30, 26) if len(headings) == 3 else (57, 43)
    cells = "".join(
        f"<th align='left' width='{width}%' bgcolor='{header}' style='color:{header_text}'>"
        f"{escape(heading)}</th>"
        for heading, width in zip(headings, widths)
    )
    body = [f"<thead><tr>{cells}</tr></thead>"]
    for index, (action, *bindings) in enumerate(rows):
        background = stripe if index % 2 else base
        cells = [f"<td bgcolor='{background}' style='color:{text}'>{escape(action)}</td>"]
        for binding in bindings:
            keycaps = []
            if binding and binding != "—":
                for key in binding.split(" / "):
                    cap = f"<code style='background-color:{header};color:{header_text}'>{escape(key)}</code>"
                    keycaps.append(cap if " " in key else f"<nobr>{cap}</nobr>")
            cells.append(f"<td bgcolor='{background}' style='color:{text}'>{' / '.join(keycaps) or '—'}</td>")
        body.append(f"<tr>{''.join(cells)}</tr>")
    return "<table width='100%' cellspacing='0' cellpadding='7'>" + "".join(body) + "</table>"
