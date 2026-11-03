"""SCM AI MUSIC catalogue is license-checked, playable and AI-only."""
import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from scm_music_catalog import (
    CATEGORIES, KEYNATA_AUDIO_BASE, normalize_keynata, fallback_tracks
)
from scm_music import music_catalog


class SCM_AI_MusicCatalogTests(unittest.TestCase):
    def test_all_203_bundled_mp3s_are_playable_catalog_entries(self):
        songs = fallback_tracks()
        self.assertEqual(len(songs), 203)
        self.assertEqual(len({s["id"] for s in songs}), 203)
        self.assertTrue(all(s["url"].startswith(KEYNATA_AUDIO_BASE + "/") for s in songs))
        self.assertTrue(all(s["url"].endswith(".mp3") for s in songs))
        self.assertTrue(all(s["source"] == "keynata" for s in songs))
        self.assertTrue(all(s["genre"] for s in songs))

    def test_exclude_invalid_or_unsigned_catalog_audio(self):
        sample = {
            "license": {"generated_content": "CC0-1.0"},
            "tracks": [
                {
                    "track_id": "jpop_3piece_123",
                    "category": "jpop_3piece",
                    "screening_passed": True,
                    "files": ["jpop_3piece_123.mp3"],
                    "seed": 123,
                    "duration_seconds": 86,
                },
                {
                    "track_id": "../escape",
                    "category": "jpop_3piece",
                    "screening_passed": True,
                    "files": ["../escape.mp3"],
                },
                {
                    "track_id": "rock_intense_123",
                    "category": "rock_intense",
                    "screening_passed": False,
                    "files": ["rock_intense_123.mp3"],
                },
                {
                    "track_id": "rock_standard_123",
                    "category": "rock_standard",
                    "screening_passed": True,
                    "files": ["https://malicious.example/test.mp3"],
                },
            ],
        }
        result = normalize_keynata(sample)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["id"], "keynata:jpop_3piece_123")
        self.assertEqual(result[0]["url"], KEYNATA_AUDIO_BASE + "/jpop_3piece_123/jpop_3piece_123.mp3")
        with self.assertRaises(ValueError):
            normalize_keynata({**sample, "license": {"generated_content": "reserved"}})

    def test_music_ui_has_no_radio_uploads_external_music_apps_or_playlists(self):
        html = Path("scm_music.html").read_text("utf-8").casefold()
        js = Path("scm_music.js").read_text("utf-8").casefold()
        for forbidden in ["spotify", "yandex", "яндекс", "радио", "radio record",
                          "загрузить свою музыку", "плейлисты", "apple music"]:
            self.assertNotIn(forbidden, html)
            self.assertNotIn(forbidden, js)
        self.assertIn('id="musicAudio"'.casefold(), html)
        self.assertIn('id="catalogTracks"'.casefold(), html)
        self.assertIn("authorizedfetch(\"/api/music/catalog\")", js)

    def test_catalog_api_cannot_be_read_without_signed_telegram_identity(self):
        req = type("Req", (), {"headers": {}})()
        result = asyncio.run(music_catalog(req))
        self.assertEqual(result.status, 401)

    def test_catalog_api_still_blocks_users_when_public_switch_off(self):
        req = type("Req", (), {"headers": {"X-Telegram-Init-Data": "fake"}})()
        with patch("clicker_api.valid_init", return_value={"id": 999}), \
             patch("scm_music.check_access", new_callable=AsyncMock,
                   return_value={"allowed": False, "reason": "выключен"}):
            result = asyncio.run(music_catalog(req))
        self.assertEqual(result.status, 403)

    def test_catalog_api_returns_only_server_verified_tracks(self):
        req = type("Req", (), {"headers": {"X-Telegram-Init-Data": "fake"}})()
        test_track = fallback_tracks()[0]
        fake_catalog = {"tracks": [test_track], "source": "Keynata Commons",
                        "license": "CC0-1.0", "stale": True, "refresh_seconds": 21600}
        with patch("clicker_api.valid_init", return_value={"id": 999}), \
             patch("scm_music.check_access", new_callable=AsyncMock,
                   return_value={"allowed": True}), \
             patch("scm_music_catalog.load_catalog", new_callable=AsyncMock,
                   return_value=fake_catalog):
            result = asyncio.run(music_catalog(req))
        data = json.loads(result.text)
        self.assertEqual(result.status, 200)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["tracks"][0]["url"], test_track["url"])


if __name__ == "__main__":
    unittest.main()
