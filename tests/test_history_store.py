import tempfile
import unittest
from pathlib import Path

from history_store import HistoryStore


class HistoryStoreTests(unittest.TestCase):
    def test_upsert_persists_and_updates_same_result(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            store = HistoryStore(folder / "history.json")
            result_path = folder / "meeting.json"
            media_path = folder / "meeting.mp3"

            first = store.upsert(
                title="Meeting",
                result_path=result_path,
                media_path=media_path,
                duration_seconds=12.5,
                segment_count=4,
                language="en",
                model="small",
            )
            second = store.upsert(
                title="Meeting Updated",
                result_path=result_path,
                media_path=media_path,
                duration_seconds=13.0,
                segment_count=5,
            )

            records = store.list_records()
            self.assertEqual(len(records), 1)
            self.assertEqual(first.id, second.id)
            self.assertEqual(records[0].title, "Meeting Updated")
            self.assertEqual(records[0].segment_count, 5)

    def test_remove_only_deletes_history_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            store = HistoryStore(folder / "history.json")
            result_path = folder / "meeting.json"
            media_path = folder / "meeting.mp3"
            result_path.write_text("{}", encoding="utf-8")
            media_path.write_bytes(b"media")
            record = store.upsert(
                title="Meeting",
                result_path=result_path,
                media_path=media_path,
            )

            removed = store.remove(record.id)

            self.assertTrue(removed)
            self.assertEqual(store.list_records(), [])
            self.assertTrue(result_path.is_file())
            self.assertTrue(media_path.is_file())


if __name__ == "__main__":
    unittest.main()
