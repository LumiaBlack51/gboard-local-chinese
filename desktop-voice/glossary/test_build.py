"""Offline fixtures only. Set VOICE_GLOSSARY_CACHE for the full pinned build."""
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import build
else:
    import build


def fixtures():
    return {
        "hardware": {"micropython-1.25.0/docs/library/machine.rst":
                     "   machine.A7B.rst\n   machine.Widget.rst\n"},
        "compiler": {
            "alpha": '"""A lattice engine is a lattice engine."""\nclass LatticeEngine: pass',
            "beta": "# This lattice engine works.\ndef private_identifier(): pass",
        },
        "sakura-vocabulary.json": json.dumps({"b": {"binary lattice": ["局部测试"]}}),
        "cspell-software-tools.txt": "SkyKit # sample\n",
        "cspell-software-terms.txt": "",
        "rustc-glossary.md": "",
        "zephyr-network.rst": "* **VXQ**\n",
        "zephyr-intro.rst": "",
        "zephyr-glossary.rst": "",
    }


class GlossaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    @patch("urllib.request.urlopen", side_effect=AssertionError("offline build attempted network"))
    def test_cache_missing_corrupt_and_valid(self, urlopen):
        metadata = {"url": "https://example.invalid/", "sha256": hashlib.sha256(b"expected").hexdigest()}
        name = "test.txt"
        with self.assertRaises(FileNotFoundError):
            build.fetch(self.root, name, metadata, True)
        (self.root / name).write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            build.fetch(self.root, name, metadata, True)
        (self.root / name).write_bytes(b"expected")
        self.assertEqual(build.fetch(self.root, name, metadata, True), b"expected")
        urlopen.assert_not_called()

    def test_archive_reads_only_requested_regular_entries(self):
        buffer = io.BytesIO()
        with tarfile.open(mode="w:gz", fileobj=buffer) as archive:
            for name in ("pkg/docs/one.rst", "pkg/scripts/ignore.py", "pkg/docs/alias.rst"):
                entry = tarfile.TarInfo(name)
                if name.endswith("alias.rst"):
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = "one.rst"
                else:
                    entry.size = len(b"test")
                archive.addfile(entry, io.BytesIO(b"test"))
        self.assertEqual(build.members(buffer.getvalue(), r"pkg/docs/[^/]+\.rst"),
                         {"pkg/docs/one.rst": "test"})

    def test_aggregate_requires_prose_and_cross_file_support(self):
        scope = fixtures()
        index = build.extract(scope)
        self.assertIn("lattice engine", index.terms)
        self.assertNotIn("private identifier", index.terms)
        self.assertNotIn("widget", index.terms)
        self.assertEqual(index.terms["a7b"][:2], ("A7B", "acronym"))
        self.assertEqual(index.terms["vxq"][:2], ("VXQ", "acronym"))
        self.assertEqual(index.terms["skykit"][:2], ("SkyKit", "name"))
        scope["compiler"].pop("beta")
        self.assertNotIn("lattice engine", build.extract(scope).terms)

    def test_merge_order_and_local_override(self):
        terms = build.Glossary()
        terms.add("Skykit", "name", 60, "Alpha")
        terms.add("SkyKit", "name", 50, "Beta")
        terms.add("SKYKIT", "acronym", 33, "Alpha")
        terms.add("graph node", "phrase", 60, "Beta")
        terms.add("graph nodes", "phrase", 60, "Beta")
        self.assertEqual(terms.rows(), [("SkyKit", "name", 72, "Alpha+Beta"),
                                        ("graph node", "phrase", 60, "Beta")])
        source = self.root / "extra.tsv"
        source.write_text("# personal\nSkykit\tname\t135\nBlue   Lake\nQ8V\n", encoding="utf-8")
        build.extra(terms, source)
        self.assertEqual(terms.rows()[0], ("Skykit", "name", 135, "Alpha+Beta+Local"))
        self.assertIn(("Blue Lake", "phrase", 120, "Local"), terms.rows())
        self.assertIn(("Q8V", "acronym", 120, "Local"), terms.rows())

    def test_invalid_extra_keeps_existing_output(self):
        dest = self.root / "terms.tsv"
        dest.write_bytes(b"original")
        source = self.root / "bad.tsv"
        with patch.object(build, "inputs", return_value=(fixtures(), {"Test": "Test notice"})):
            for bad in ("two fields\twrong", "Name\tname\t0", "bad/term", "foo\tunknown\t1",
                        "a" * 33, "contains\0control", "key\tphrase\t3"):
                with self.subTest(row=bad):
                    source.write_text(bad, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        build.build(self.root, dest, True, (source,))
                    self.assertEqual(dest.read_bytes(), b"original")
            with self.assertRaises(ValueError):
                build.build(self.root, source, True, (source,))

    @unittest.skipUnless(os.getenv("VOICE_GLOSSARY_CACHE"), "full source cache not requested")
    @patch("urllib.request.urlopen", side_effect=AssertionError("offline build attempted network"))
    def test_pinned_sources(self, urlopen):
        cache = Path(os.environ["VOICE_GLOSSARY_CACHE"])
        dest = self.root / "terms.tsv"
        count = build.build(cache, dest, offline=True)
        terms = dest.read_bytes()
        self.assertEqual(count, 1108)
        self.assertEqual(hashlib.sha256(terms).hexdigest(),
                         "9d37d3dcc10611350eda4b68b52a2122d56b49bf86d115b3914be68f6d8d6b39")
        output = [line.split("\t") for line in terms.decode().splitlines()]
        self.assertEqual(len({r[0].casefold() for r in output}), count)
        self.assertTrue(all(build.valid(term, kind) and int(score) > 0 and origin
                            for term, kind, score, origin in output))
        notices = dest.with_suffix(".notices.txt").read_text(encoding="utf-8")
        for source in build.MANIFEST.values():
            self.assertIn(source["url"], notices)
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
