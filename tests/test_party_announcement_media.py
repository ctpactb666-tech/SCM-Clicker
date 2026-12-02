import unittest
from unittest.mock import Mock
from types import SimpleNamespace
from party_announcement_media import round_media, media_meta, current_media


class AnnouncementMediaTests(unittest.TestCase):
    def test_round_media_is_separate_and_file_id_is_not_public(self):
        db = Mock()
        db.get_setting.side_effect = lambda key, default: {
            "scm_announcement_media:1": '{"kind":"photo","file_id":"one"}',
            "scm_announcement_media:2": '{"kind":"video","file_id":"two"}',
        }.get(key, default)
        a = media_meta(round_media(db,1))
        b = media_meta(round_media(db,2))
        self.assertEqual(a["mime"],"image/jpeg")
        self.assertEqual(b["mime"],"video/mp4")
        self.assertNotEqual(a["revision"],b["revision"])
        self.assertNotIn("file_id",a)

    def test_only_active_event_media_is_accessible(self):
        db=Mock()
        db.get_active_giveaway.return_value=SimpleNamespace(id=5,media_type="video",media_file_id="video")
        self.assertIsNone(current_media(db,0,4))
        self.assertEqual(media_meta(current_media(db,0,5))["mime"],"video/mp4")
        db.get_active_giveaway.return_value=None
        self.assertIsNone(current_media(db,0,5))
