"""Generate shared legacy parser fixture outputs from StillPoint itself."""
import json
from pathlib import Path
from sp.app.indexer import extract_tasks

CASES = {
    "nested metadata": "☐ Repair !! @home <2026-12-19\n\t- [ ] Buy tile @shop\n\t- [x] Inspect",
    "mixed markers and CRLF": "* [X] Closed\r\n☐ Open >2026-12-15\r\n    ☑ Done\r\n",
    "unicode and legacy punctuation": "- [ ] Café ☕! @home\n- [ ] Email me@example.org",
    "URL tag exclusion": "- [ ] Check https://example.org/?@thread=1 @issue",
    "explicit metadata on child": "- [ ] Parent !!! @work <2026-12-19\n  - [ ] Child ! @field <2026-12-20 >2026-12-13",
    "fenced example legacy gap": "```markdown\n- [ ] Example\n```\n- [ ] Actual",
    "blank line and unrelated markup": "# Heading\n\n- [ ] Task [link](:Home:Kitchen)\n  Details\n  ![](photo.jpg)",
    "legacy duplicate text": "- [ ] Same\n- [ ] Same",
}
PATH = "/Fixture/Fixture.md"
TARGET = Path(__file__).with_name("task-fixtures.json")
fixture = [{"name": name, "path": PATH, "markdown": source,
            "expected": extract_tasks(PATH, source)} for name, source in CASES.items()]
rendered = json.dumps(fixture, ensure_ascii=False, indent=2) + "\n"
if __name__ == "__main__":
    import sys
    if "--check" in sys.argv:
        if TARGET.read_text(encoding="utf-8") != rendered:
            raise SystemExit("Desktop parser fixtures drifted; review before regenerating")
        print(f"{len(fixture)} desktop fixtures match source parser")
    else:
        TARGET.write_text(rendered, encoding="utf-8")
