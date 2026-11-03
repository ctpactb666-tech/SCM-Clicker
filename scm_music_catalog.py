"""Safe, lightweight SCM AI MUSIC catalog.

Only CC0 Keynata Commons is playable on day one: public MP3s are served
directly by the publisher, never proxied through Bothost.

Open Lo-Fi publishes MP3s only in a ~555 MB release ZIP, so that source is
deliberately NOT offered as playable until separate audio hosting exists.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path

import aiohttp

log = logging.getLogger("scm.music.catalog")

KEYNATA_INDEX = (
    "https://raw.githubusercontent.com/carf-coder/keynata-commons/"
    "main/release/index.json"
)
KEYNATA_AUDIO_BASE = (
    "https://carf-coder.github.io/keynata-commons/release/tracks"
)
KEYNATA_INFO = "https://carf-coder.github.io/keynata-commons/"
LICENSE = "CC0-1.0"
REFRESH_SECONDS = 6 * 3600
SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,100}$")
SAFE_MP3 = re.compile(r"^[a-z0-9][a-z0-9_-]{0,120}\.mp3$")

CATEGORIES = {
    "classical_duo": ("Классика · дуэт", "Классика"),
    "classical_piano": ("Классика · пианино", "Классика"),
    "classical_quartet": ("Классика · квартет", "Классика"),
    "jpop_3piece": ("J-Pop", "J-Pop"),
    "karaoke": ("Караоке", "Караоке"),
    "rock_intense": ("Рок · энергичный", "Рок"),
    "rock_standard": ("Рок", "Рок"),
}

_cache = {
    "tracks": None,
    "last_checked": 0.0,
    "last_success": 0.0,
    "fallback": False,
}
_lock = asyncio.Lock()


def normalize_keynata(data: dict) -> list[dict]:
    """Only accept known audio filenames and stable IDs, never remote URLs."""
    if not isinstance(data, dict) or data.get("license", {}).get("generated_content") != LICENSE:
        raise ValueError("Unexpected catalog license")
    if not isinstance(data.get("tracks"), list):
        raise ValueError("Missing track list")
    results = []
    seen = set()
    for row in data["tracks"][:5000]:
        if not isinstance(row, dict) or row.get("screening_passed") is not True:
            continue
        track_id = row.get("track_id")
        category = row.get("category")
        if not isinstance(track_id, str) or not SAFE_NAME.fullmatch(track_id):
            continue
        if category not in CATEGORIES or track_id in seen:
            continue
        files = row.get("files")
        if not isinstance(files, list):
            continue
        mp3s = [name for name in files
                if isinstance(name, str)
                and SAFE_MP3.fullmatch(name)
                and (name == track_id + ".mp3" or name.startswith(track_id + "_"))]
        if not mp3s:
            continue
        # Karaoke normally has guide and instrumental variants. The guide is
        # more useful in a general music player.
        filename = next((x for x in mp3s if x == track_id + ".mp3"), None) or next(
            (x for x in mp3s if x.endswith("_guide.mp3")), mp3s[0]
        )
        seed = row.get("seed")
        suffix = str(seed) if type(seed) is int else track_id.rsplit("_", 1)[-1]
        label, genre = CATEGORIES[category]
        duration = row.get("duration_seconds")
        duration = float(duration) if isinstance(duration, (int, float)) and 0 < duration < 20000 else None
        bpm = row.get("bpm")
        bpm = int(bpm) if type(bpm) is int and 30 <= bpm <= 300 else None
        generated = row.get("generated_date", "")
        if not isinstance(generated, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", generated):
            generated = ""
        seen.add(track_id)
        results.append({
            "id": "keynata:" + track_id,
            "title": label + " №" + suffix,
            "artist": "Keynata Commons · AI",
            "source": "keynata",
            "source_name": "Keynata Commons",
            "genre": genre,
            "category": category,
            "duration": duration,
            "bpm": bpm,
            "date": generated,
            "url": KEYNATA_AUDIO_BASE + "/" + track_id + "/" + filename,
        })
    if not results:
        raise ValueError("No usable MP3s in Keynata catalog")
    results.sort(key=lambda x: (x["date"], x["id"]), reverse=True)
    return results


def fallback_tracks() -> list[dict]:
    """Bundled verified CC0 metadata, usable when remote manifest is offline."""
    obj = json.loads(Path(__file__).with_name("scm_music_keynata_fallback.json").read_text("utf-8"))
    return normalize_keynata(obj)


async def load_catalog() -> dict:
    """Refresh source metadata once per six hours, with last-good fallback.

    Network I/O is limited to the small JSON manifest, never audio downloads.
    """
    now = time.monotonic()
    if _cache["tracks"] is not None and now - _cache["last_checked"] < REFRESH_SECONDS:
        return {
            "tracks": _cache["tracks"],
            "source": "Keynata Commons",
            "license": LICENSE,
            "source_url": KEYNATA_INFO,
            "refresh_seconds": REFRESH_SECONDS,
            "stale": _cache["fallback"],
        }
    async with _lock:
        now = time.monotonic()
        if _cache["tracks"] is None or now - _cache["last_checked"] >= REFRESH_SECONDS:
            _cache["last_checked"] = now
            try:
                timeout = aiohttp.ClientTimeout(total=12, connect=5)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(KEYNATA_INDEX, headers={"Accept": "application/json"}) as resp:
                        resp.raise_for_status()
                        payload = await resp.content.read(1_200_001)
                        if len(payload) > 1_200_000:
                            raise ValueError("Remote catalog too large")
                tracks = normalize_keynata(json.loads(payload))
                _cache.update(tracks=tracks, last_success=time.time(), fallback=False)
                log.info("SCM_MUSIC_SYNC_OK source=keynata tracks=%s", len(tracks))
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError,
                    json.JSONDecodeError, OSError) as exc:
                log.warning("SCM_MUSIC_SYNC_FAILED using last-good metadata: %s", type(exc).__name__)
                if _cache["tracks"] is None:
                    _cache.update(tracks=fallback_tracks(), fallback=True)
    return {
        "tracks": _cache["tracks"],
        "source": "Keynata Commons",
        "license": LICENSE,
        "source_url": KEYNATA_INFO,
        "refresh_seconds": REFRESH_SECONDS,
        "stale": _cache["fallback"],
    }
