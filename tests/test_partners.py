"""Local import checks use only in-memory examples and isolated temporary files."""
import json
import os
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from src.contracts import SAMPLES
from src.partners import Partners


def sample(kind):
    index, message = {
        "calendar": (0, "request"), "rooms": (1, "result"), "document": (15, "request")
    }[kind]
    return dict(kind=kind, creator="테스트", asset_id="test-only",
                payload=deepcopy(SAMPLES["trace"][index][message]["payload"]))


class PartnerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.directory = self.root / "partners"
        self.library = Partners(self.directory)
        self.directory.mkdir()

    def save(self, name, item):
        path = self.directory / (name + ".json")
        path.write_text(json.dumps(item), encoding="utf-8")
        return path

    def invalid(self, item):
        self.save("bad", item)
        with self.assertRaisesRegex(ValueError, "^INVALID_PARTNER$"):
            self.library.get("bad")
        self.assertEqual(self.library.list(), [])

    def test_three_types_list_only_public_metadata(self):
        for kind in ("rooms", "document", "calendar"):
            item = sample(kind)
            self.save(kind, item)
            self.assertEqual(self.library.get(kind), dict(item, id=kind))
        self.assertEqual(self.library.list(), [
            dict(id=kind, kind=kind, creator="테스트", asset_id="test-only")
            for kind in ("calendar", "document", "rooms")
        ])

    def test_get_revalidates_file_and_never_caches_payload(self):
        item = sample("document")
        self.save("doc", item)
        self.library.get("doc")["payload"]["text"] = "changed"
        self.assertEqual(self.library.get("doc")["payload"], item["payload"])
        self.save("doc", dict(item, unrecognized=True))
        with self.assertRaisesRegex(ValueError, "INVALID_PARTNER"):
            self.library.get("doc")

    def test_reject_paths_links_and_non_regular_files(self):
        real = self.save("real", sample("document"))
        real.rename(self.root / "outside.json")
        (self.directory / "link.json").symlink_to(self.root / "outside.json")
        (self.directory / "hard.json").hardlink_to(self.root / "outside.json")
        os.mkfifo(self.directory / "pipe.json")
        for name in ("../outside", str(self.root / "outside"), "link", "hard", "pipe",
                     "", "a" * 65, ".env", "document.json", "a\n", None, []):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "INVALID_PARTNER"):
                self.library.get(name)
        self.assertEqual(self.library.list(), [])
        alias = self.root / "alias"
        alias.symlink_to(self.directory, target_is_directory=True)
        self.save("doc", sample("document"))
        self.assertFalse(Partners(alias).list())
        with self.assertRaisesRegex(ValueError, "INVALID_PARTNER"):
            Partners(alias).get("doc")

    def test_missing_directory_and_files(self):
        library = Partners(self.root / "nonexistent")
        self.assertFalse(library.list())
        with self.assertRaisesRegex(ValueError, "PARTNER_NOT_FOUND"):
            library.get("doc")
        with self.assertRaisesRegex(ValueError, "PARTNER_NOT_FOUND"):
            self.library.get("missing")

    def test_reject_malformed_bytes_duplicates_and_oversized_input(self):
        good = json.dumps(sample("rooms")).encode()
        for content in (b"\xff", b"[]", b"x" * (1024 * 1024 + 1),
                        b'{"creator":"other",' + good[1:],
                        b"[" * 3000 + b"]" * 3000,
                        good.replace(b"5500", b"5500.0"), good.replace(b"5500", b"NaN")):
            (self.directory / "bad.json").write_bytes(content)
            with self.assertRaisesRegex(ValueError, "INVALID_PARTNER"):
                self.library.get("bad")
        self.assertEqual(self.library.list(), [])

    def test_reject_unsafe_metadata_and_mismatched_kind(self):
        for patch in [dict(kind="other"), dict(kind="rooms"), dict(kind=[]), dict(creator=""),
                      dict(creator="a\u202eb"), dict(asset_id="a\nb"), dict(id="override"),
                      dict(asset_id="\ud800"), dict(creator="<script>"), dict(asset_id="a" * 161)]:
            self.invalid(dict(sample("document"), **patch))
        doc = sample("document")
        doc["payload"]["source"] = "javascript:alert(1)"
        self.invalid(doc)

    def test_reject_unknown_fields_bad_numbers_and_impossible_times(self):
        for patch in [dict(checked_at="2027-01-09T00:01:00Z"), dict(checked_at="2027-02-31T00:00:00Z"),
                      dict(checked_at="2027-01-01T00:00:00"), dict(base_minor=-1),
                      dict(base_minor=True), dict(fee_minor="0"), dict(extra="private")]:
            rooms = sample("rooms")
            rooms["payload"]["candidates"][0].update(patch)
            self.invalid(rooms)
        calendar = sample("calendar")
        calendar["payload"]["zone"] = "Unknown/Zone"
        self.invalid(calendar)
        calendar = sample("calendar")
        slot = calendar["payload"]["free"][0][0]
        slot["start"] = slot["end"]
        self.invalid(calendar)


if __name__ == "__main__":
    unittest.main()
