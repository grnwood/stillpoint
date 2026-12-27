"""Read-only tests of candidate metadata paths against real desktop functions."""
from pathlib import Path
import tempfile
import unittest

from sp.app.capture_triage import capture_header, parse_triage_items
from sp.app.indexer import extract_tasks
from sp.server.adapters.files import is_indexable_page
from sp.sync.local_fs import iter_files

CANDIDATE = ".stillpoint-mobile-v1.json"


class MetadataContract(unittest.TestCase):
    def test_root_json_syncs_without_becoming_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/CANDIDATE).write_text('{"schema":1}', encoding="utf-8")
            (root/".stillpoint").mkdir()
            (root/".stillpoint"/"settings.db").write_bytes(b"synthetic")
            (root/"Notes").mkdir()
            page=root/"Notes"/"Notes.md"
            page.write_text("# Notes",encoding="utf-8")
            self.assertEqual({path for path,_ in iter_files(root)},{CANDIDATE,"Notes/Notes.md"})
            self.assertFalse(is_indexable_page(root,root/CANDIDATE))
            self.assertTrue(is_indexable_page(root,page))

    def test_note_comments_do_not_create_tasks(self):
        note_id="550e8400-e29b-41d4-a716-446655440000"
        body=f"<!-- sp:note:{note_id} -->\n## Weekend\nA thought\n- [ ] A real task\n<!-- /sp:note:{note_id} -->"
        tasks=extract_tasks("/Quick Notes/Quick Notes.md",body)
        self.assertEqual(len(tasks),1)
        self.assertEqual(tasks[0]["text"],"A real task")
        self.assertEqual(tasks[0]["line"],4)

    def test_existing_quick_capture_contract_retains_id(self):
        content="# Today\n\n## QuickCaptures\n"+capture_header("9:30 am",capture_id="fixture-id",inbox=True)+"\n  A thought\n"
        items=parse_triage_items(content,"/Journal/2026/12/14/14.md")
        self.assertEqual([(item.id,item.text) for item in items],[("fixture-id","A thought")])


if __name__=="__main__":
    unittest.main()
