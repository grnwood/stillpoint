"""Run ownership traversal in a subprocess so a native loop has a deadline."""
import os
import subprocess
import sys
import textwrap


def test_text_objects_remain_usable_across_timer_callbacks():
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent("""
            from PySide6.QtCore import QTimer
            from PySide6.QtGui import QTextCursor
            from PySide6.QtWidgets import QApplication, QTextEdit

            app = QApplication([])
            editor = QTextEdit()
            editor.setPlainText('# Fresh Vault\\nWelcome to your vault.\\n')
            document = editor.document()
            table = QTextCursor(document).insertTable(2, 2)
            iterations = 0

            def traverse():
                global iterations
                # Returned text objects point back to the same document. The
                # binding must preserve ownership without creating parent cycles.
                root = document.rootFrame()
                cursor = QTextCursor(document)
                assert cursor.document() is document
                assert root.document() is document
                assert document.begin().document() is document
                assert table.cellAt(0, 0).firstCursorPosition().document() is document
                root.setFrameFormat(root.frameFormat())
                iterations += 1
                if iterations == 100:
                    timer.stop()
                    app.quit()

            timer = QTimer()
            timer.timeout.connect(traverse)
            timer.start(1)
            app.exec()
            assert iterations == 100
            print('text ownership callbacks completed')
        """)],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "text ownership callbacks completed" in result.stdout
