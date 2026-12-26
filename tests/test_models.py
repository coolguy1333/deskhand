"""sonnet/opus resolve to the newest full model id; haiku/fable pass through; models.json can raise them."""
import json
import os
import tempfile
import unittest

from vc import llm


class ModelId(unittest.TestCase):
    def setUp(self):
        self.old = llm.MODELS_FILE
        self.tmp = tempfile.mkdtemp()
        llm.MODELS_FILE = os.path.join(self.tmp, "models.json")

    def tearDown(self):
        llm.MODELS_FILE = self.old

    def test_defaults(self):
        self.assertEqual(llm.model_id("sonnet"), "claude-sonnet-5-6")
        self.assertEqual(llm.model_id("opus"), "claude-opus-5-6")

    def test_passthrough(self):
        for n in ("haiku", "fable", "claude-opus-5-5"):
            self.assertEqual(llm.model_id(n), n)

    def test_file_overrides_and_rejects_wrong_family(self):
        with open(llm.MODELS_FILE, "w") as f:
            json.dump({"sonnet": "claude-sonnet-5-7", "opus": "claude-sonnet-9-9"}, f)
        self.assertEqual(llm.model_id("sonnet"), "claude-sonnet-5-7")
        self.assertEqual(llm.model_id("opus"), "claude-opus-5-6")

    def test_bad_file(self):
        with open(llm.MODELS_FILE, "w") as f:
            f.write("{nope")
        self.assertEqual(llm.model_id("sonnet"), "claude-sonnet-5-6")


if __name__ == "__main__":
    unittest.main()
