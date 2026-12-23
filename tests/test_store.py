from contextlib import closing
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/web"))
import common


class StoreTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(common, "DB_PATH", Path(directory) / "test.db"))
        self.enterContext(patch.object(common, "_initialized_path", None))

    def test_read_during_write_does_not_repeat_migrations(self):
        common.initialize_database()
        with closing(common._db()) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with patch.object(common, "_ensure_schema", side_effect=AssertionError), closing(common._db()) as reader:
                self.assertEqual(reader.execute("SELECT count(*) FROM videos").fetchone(), (0,))
                indexes = {r[1] for r in reader.execute("PRAGMA index_list(videos)")}
                self.assertTrue({"feed_chronological", "videos_user", "videos_labels"} <= indexes)

    def test_removal_keeps_namesakes_and_unknown_owners(self):
        videos = [dict(id=str(i), creator_id=owner, user="Same", url="", title="",
                       published_at="", content="") for i, owner in enumerate(["a","a","b",None,None])]
        common.upsert_videos(videos, "youtube")
        self.assertEqual(common.block_creator("youtube", "a", "0"), 2)
        self.assertEqual(common.block_creator("youtube", None, "3"), 1)
        common.upsert_videos(videos + [dict(videos[0], id="5")], "youtube")
        with closing(common._db()) as conn:
            self.assertEqual(conn.execute("SELECT id FROM videos ORDER BY id").fetchall(), [("2",), ("4",)])
