import hashlib
import json
from pathlib import Path
import unittest


REPOSITORY = Path(__file__).resolve().parents[1]


class SourceLockTests(unittest.TestCase):
    def test_source_patch_matches_build_metadata(self):
        lock = json.loads((REPOSITORY / "sources.lock.json").read_text())
        metadata = json.loads((REPOSITORY / "metadata/build.json").read_text())
        patch = (
            REPOSITORY / "patches/0001-fovik-6.12.69-popsicle-final.patch"
        ).read_bytes()
        self.assertEqual(lock["source"]["commit"], metadata["source_commit"])
        self.assertEqual(hashlib.sha256(patch).hexdigest(), metadata["source_patch_sha256"])

    def test_pinned_toolchain_entries_are_unique(self):
        lock = json.loads((REPOSITORY / "sources.lock.json").read_text())
        entries = [*lock["toolchains"], lock["rust"]]
        paths = [entry["path"] for entry in lock["toolchains"]]
        self.assertEqual(len(paths), len(set(paths)))
        for entry in entries:
            self.assertEqual(len(entry["commit"]), 40)
            self.assertTrue(entry["url"].startswith("https://android.googlesource.com/"))


if __name__ == "__main__":
    unittest.main()
