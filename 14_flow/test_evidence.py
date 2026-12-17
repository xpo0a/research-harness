import json
from pathlib import Path
import tempfile
from unittest import TestCase

from evidence_feed import read


class EvidenceTests(TestCase):
    def test_curated_only(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            self.assertEqual(read(root)["claims"], [])
            path = root / "runtime" / "evidence.json"
            path.parent.mkdir()
            claim = dict(scope="开发集", text="合成数据", source="合成验收", checks=["sample"])
            path.write_text(json.dumps(dict(claims=[claim])))
            self.assertEqual(read(root)["claims"], [claim])
            path.write_text(json.dumps(dict(claims=[dict(claim, checks=[])])))
            self.assertTrue(read(root)["unavailable"])
