import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import cloud_marks


class CloudMarksTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "Requires Apple Foundation")
    def test_swift_and_python_share_additions_and_deletions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executable = root / "check"
            sources = Path(__file__).resolve().parents[1] / "iOSApp" / "Shengji"
            subprocess.run(["swiftc", "-module-cache-path", root / "cache",
                            sources / "CloudTranslations.swift", sources / "TranscriptMarks.swift",
                            Path(__file__).with_name("TranscriptMarksCheck.swift"), "-o", executable], check=True)
            directory = root / "标记" / "test"
            device = str(uuid4())
            mark = [dict(time=0, type="original", start=3, text="listen"),
                    dict(time=1000, type="translation", start=0, text="练习")]
            local = cloud_marks.reconcile(cloud_marks.merge(), [mark])
            cloud_marks.synchronize(directory, device, local)
            subprocess.run([executable, root], check=True)
            merged = cloud_marks.synchronize(directory, device, local)
            self.assertEqual(list(merged["marks"].values()),
                             [[dict(time=1000, type="translation", start=1, text="听力")]])
            self.assertEqual(len(merged["deleted"]), 3)
            removed = cloud_marks.reconcile(merged, [])
            self.assertFalse(cloud_marks.synchronize(directory, device, removed)["marks"])
