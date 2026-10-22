"""Safe Telegram plain-text pagination of collection rosters.

Telegram limits text messages to 4096 characters. Use a lower hard cap
so messages remain valid even when they include a title and page marker.
"""
from __future__ import annotations

MAX_ROSTER_MESSAGE = 3900


def split_roster_message(text: str, *, max_length: int = MAX_ROSTER_MESSAGE) -> list[str]:
    """Split at newlines where possible, preserving every character in order."""
    if not isinstance(text, str):
        raise TypeError("Roster must be text")
    if max_length < 32 or max_length > 4096:
        raise ValueError("Telegram message cap must be between 32 and 4096")
    if not text:
        return ["Список пока пуст."]
    parts = []
    remaining = text
    while remaining:
        if len(remaining) <= max_length:
            parts.append(remaining)
            break
        cutoff = remaining.rfind("\n", 0, max_length + 1)
        if cutoff > 0:
            # Preserve the delimiter in the previous page, including blank lines.
            cut_at = cutoff + 1
        else:
            cut_at = max_length
        parts.append(remaining[:cut_at])
        remaining = remaining[cut_at:]
    return parts


async def send_roster_pages(send, text: str, **kwargs) -> int:
    """Send all pages sequentially through a callable accepting (text, **kwargs)."""
    pages = split_roster_message(text)
    for page in pages:
        await send(page, **kwargs)
    return len(pages)
