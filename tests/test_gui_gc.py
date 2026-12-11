"""Qt dialogs must never be cyclically collected by an allocating API/sync worker."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest


def run_gui_script(script):
    result = subprocess.run([sys.executable, "-c", textwrap.dedent(script)],
                            cwd=Path(__file__).resolve().parents[1], env=dict(os.environ),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_worker_churn_and_sync_writes_collect_closed_calendars_only_on_gui_thread():
    assert "30 calendars collected on GUI thread" in run_gui_script("""
        import asyncio, gc, json, tempfile, threading, time
        from pathlib import Path
        from PySide6.QtWidgets import QApplication, QCalendarWidget, QDialog
        from sp.app.gui_gc import install_gui_gc
        from sp.sync.engine import _write_json

        app = QApplication([])
        gc.enable()
        guard = install_gui_gc(app)
        assert install_gui_gc(app) is guard
        assert not gc.isenabled()
        guard.timer.setInterval(1)
        gc.set_threshold(100, 5, 5)
        gui_thread = threading.get_ident()
        collections, destroyed, errors = [], [], []
        def on_collect(phase, info):
            if phase == 'start':
                collections.append(threading.get_ident())
        gc.callbacks.append(on_collect)
        for _ in range(30):
            dialog = QDialog()
            calendar = QCalendarWidget(dialog)
            dialog.cycle = dialog.accept
            dialog.destroyed.connect(lambda: destroyed.append(threading.get_ident()))
            dialog.close()
            del calendar, dialog

        done = threading.Event()
        directory = tempfile.TemporaryDirectory()
        target = Path(directory.name) / 'state.json'
        async def churn():
            for index in range(150):
                for _ in range(100):
                    cycle = []
                    cycle.append(cycle)
                _write_json(target, {'index': index})
                await asyncio.sleep(.001)
        def worker():
            try:
                try:
                    guard.collect_if_needed()
                except RuntimeError:
                    pass
                else:
                    raise AssertionError('Worker GC was allowed')
                asyncio.run(churn())
            except BaseException as error:
                errors.append(repr(error))
            finally:
                done.set()
        thread = threading.Thread(target=worker)
        thread.start()
        deadline = time.monotonic() + 15
        while (not done.is_set() or len(destroyed) != 30) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.001)
        thread.join(1)
        assert not thread.is_alive()
        assert not errors, errors
        assert len(destroyed) == 30, destroyed
        assert set(destroyed) == {gui_thread}, destroyed
        assert collections and set(collections) == {gui_thread}, collections
        assert json.loads(target.read_text()) == {'index': 149}
        guard.stop()
        assert not guard.timer.isActive()
        assert not gc.isenabled()
        gc.callbacks.remove(on_collect)
        directory.cleanup()
        print('30 calendars collected on GUI thread')
    """)


@pytest.mark.parametrize("diagnostics", [False, True])
def test_application_factory_installs_gui_collection_before_windows(diagnostics):
    run_gui_script(f"""
        import gc
        from sp.app import eventloop_diag
        eventloop_diag.enabled = lambda: {diagnostics!r}
        gc.enable()
        app = eventloop_diag.create_application([])
        assert not gc.isenabled()
        assert app._stillpoint_gui_gc.timer.isActive()
        assert app._stillpoint_gui_gc.thread() == app.thread()
        app.aboutToQuit.emit()
        assert not app._stillpoint_gui_gc.timer.isActive()
        assert not gc.isenabled()
    """)


def test_idle_collection_reclaims_old_cycles_without_unnecessary_full_sweeps():
    run_gui_script("""
        import gc, weakref
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from sp.app.gui_gc import install_gui_gc
        app = QApplication([])
        guard = install_gui_gc(app)
        class Cycle:
            pass
        cycle = Cycle()
        cycle.self = cycle
        gc.collect(0)  # promote into an older generation
        reference = weakref.ref(cycle)
        del cycle
        with patch.object(gc, 'get_count', return_value=(0, 0, 0)):
            guard.collect_if_needed()
            assert reference() is not None
            guard._last_full_collection -= 31
            guard.collect_if_needed()
            assert reference() is None
        guard.stop()
    """)
