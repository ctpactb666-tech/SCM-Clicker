"""Shared naming for giveaway and Mega Party announcements."""
import re

GIVEAWAY_BUTTON = "🎉 Розыгрыш"
LEGACY_GIVEAWAY_BUTTON = "🎁 Розыгрыши"
MEGA_PARTY_BUTTON = "🎉 Мегапати"


def event_title(description):
    return next((line.strip() for line in str(description or "").splitlines() if line.strip()), "Мероприятие")


def event_button(description):
    title = re.sub(r"^[^\w]+", "", event_title(description).casefold())
    if re.match(r"(?:мега[\s\-‑–—]*пар?ти|mega[\s\-‑–—]*party)(?=\W|$)", title):
        return MEGA_PARTY_BUTTON
    return GIVEAWAY_BUTTON
