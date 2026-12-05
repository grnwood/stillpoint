"""Require frozen desktop apps to load a fresh vault and service Qt timers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def run_check(executable, expected_qt):
    with tempfile.TemporaryDirectory(prefix="stillpoint-startup-") as directory:
        root = Path(directory)
        runtime = root / "runtime.json"
        report = root / "responsive.json"
        crash_log = root / "faulthandler.log"
        env = {**os.environ, "STILLPOINT_FAULTHANDLER_LOG": str(crash_log),
               "SP_LOG_API_SERVER": "1"}
        try:
            subprocess.run([str(executable), "--runtime-info", str(runtime)],
                           env=env, timeout=30, check=True)
            info = json.loads(runtime.read_text(encoding="utf-8"))
            versions = [info["pyside"], info["shiboken"], info["qt"],
                        *(binding["version"] for binding in info["bindings"].values())]
            if any(version != expected_qt for version in versions):
                raise RuntimeError(f"Frozen Qt runtime differs from {expected_qt}: {info}")
            print(json.dumps(info, indent=2), flush=True)
            vault = root / "Fresh Vault"
            page = vault / vault.name / f"{vault.name}.md"
            page.parent.mkdir(parents=True)
            page.write_text("# Fresh Vault\n\nWelcome to your vault.\n", encoding="utf-8")
            subprocess.run([str(executable), "--vault", str(vault),
                            "--startup-smoke-report", str(report)],
                           env=env, timeout=60, check=True)
            result = json.loads(report.read_text(encoding="utf-8"))
            if not result.get("responsive"):
                raise RuntimeError(f"Fresh vault was not loaded: {result}")
            print(f"Fresh vault loaded and Qt timers responsive: {result['page']}")
        except Exception:
            for diagnostic in (report, root / "startup.log", crash_log):
                if diagnostic.exists():
                    print(f"--- {diagnostic.name} ---", flush=True)
                    print(diagnostic.read_text(encoding="utf-8", errors="replace"), flush=True)
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path)
    parser.add_argument("--expected-qt", default="6.11.2")
    arguments = parser.parse_args()
    run_check(arguments.executable.resolve(), arguments.expected_qt)
