import hashlib
import json
import os
import re
import unittest
from pathlib import Path
from zipfile import ZipFile

from desk.updates import app_version

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RELEASE_ASSET_ENV = "BLACKCAT_RELEASE_ASSET"
VERSION = "6.0.0"
RELEASE_ASSET_NAME = f"BlackCatAuditAssistant_Setup_{VERSION}.zip"
ROOT = "BlackCatAuditAssistant"  # 5.0.5 looks for ROOT/ROOT.exe inside the package


def load_json(relative_path):
    return json.loads((PROJECT_ROOT / relative_path).read_text(encoding="utf-8"))


class ReleaseMetadataTests(unittest.TestCase):
    def test_version_is_the_same_everywhere(self):
        version, manifest = load_json("version.json"), load_json("updater/update_manifest.example.json")
        changelog, notes = load_json("data/changelog.json"), (PROJECT_ROOT / f"docs/RELEASE_{VERSION}.md").read_text(encoding="utf-8")
        self.assertEqual({VERSION}, {app_version(), version["engine_version"], version["ui_version"], manifest["latest_version"]})
        self.assertIn(f"v{VERSION}", version["build"])
        self.assertEqual(f"V{VERSION}", changelog[0]["version"])
        self.assertEqual([True], [entry["current"] for entry in changelog if entry.get("current")])
        self.assertTrue(changelog[0]["current"])
        self.assertEqual(
            f"https://github.com/Super-hamburger/blackcat-audit-assistant/releases/download/v{VERSION}/{RELEASE_ASSET_NAME}",
            manifest["download_url"])
        self.assertIn(RELEASE_ASSET_NAME, notes)

    def test_package_hash_is_recorded_in_both_places(self):
        digest = load_json("updater/update_manifest.example.json")["package_sha256"]
        if not digest:
            self.skipTest("not released yet")
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertIn(digest, (PROJECT_ROOT / f"docs/RELEASE_{VERSION}.md").read_text(encoding="utf-8"))

    @unittest.skipUnless(os.environ.get(RELEASE_ASSET_ENV), f"set {RELEASE_ASSET_ENV} to validate a release ZIP")
    def test_release_package(self):
        path = Path(os.environ[RELEASE_ASSET_ENV])
        self.assertEqual(RELEASE_ASSET_NAME, path.name)
        digest = load_json("updater/update_manifest.example.json")["package_sha256"]
        if digest:
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())
        with ZipFile(path) as archive:
            names = archive.namelist()
            self.assertEqual({ROOT}, {name.split("/", 1)[0] for name in names})
            self.assertEqual([f"{ROOT}/{ROOT}.exe"], [name for name in names if name.endswith(f"/{ROOT}.exe")])
            inside = json.loads(archive.read(f"{ROOT}/_internal/version.json"))
            manifest = json.loads(archive.read(f"{ROOT}/_internal/updater/update_manifest.example.json"))
        self.assertEqual((VERSION, VERSION), (inside["version"], manifest["latest_version"]))
        self.assertTrue(manifest["manifest_url"].startswith("https://"))
        # _internal/data and _internal/assets hold the blank defaults and the public template from the repository.
        private = re.compile(r"(settings[^/]*|records|scan_check[^/]*)\.json$|\.(xlsx|xls|pdf|log)$", re.I)
        self.assertEqual([], [name for name in names if private.search(name)
                              and not name.startswith((f"{ROOT}/_internal/data/", f"{ROOT}/_internal/assets/"))])


if __name__ == "__main__":
    unittest.main()
