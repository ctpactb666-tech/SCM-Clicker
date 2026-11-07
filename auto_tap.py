"""Deterministic energy-free offline auto taps with UTC daily limits.

Clock and daily counters are persisted by SCM Clicker. A single permanent
purchase produces one tap per second; energy regeneration is independent.
The caller passes the UTC last settlement timestamp and resumes from that
exact timestamp on the next request (sub-second polls are safe).
"""
from datetime import timedelta
import math


def settle(*, start, end, energy, maximum, energy_at, interval, rate,
           base_reward, multiplier=1, multiplier_until=None, boosts=(),
           cap=0, earned_date=None, earned_today=0,
           tap_limit=1000, taps_today=0):
    # Existing callers may pass naive UTC datetimes. Do not infer local TZ.
    if end < start:
        start = end
    maximum = max(1, int(maximum))
    energy = max(0, min(maximum, int(energy)))
    interval = max(1, int(interval))
    rate = max(0, int(rate))
    tap_limit = max(0, int(tap_limit))
    earned_day = earned_date
    today_cents = max(0, int(round(float(earned_today or 0) * 100)))
    today_taps = max(0, int(taps_today or 0))
    cap_cents = max(0, int(round(float(cap or 0) * 100)))
    gain_cents = total_taps = 0

    cursor = start + timedelta(seconds=1)
    while cursor <= end and rate:
        day = cursor.date().isoformat()
        if day != earned_day:
            earned_day = day
            today_cents = today_taps = 0
        if ((tap_limit and today_taps >= tap_limit) or
                (cap_cents and today_cents >= cap_cents)):
            # Skip inactive hours in one step; never accumulate extra taps.
            cursor = cursor.replace(hour=0, minute=0, second=0,
                                    microsecond=0) + timedelta(days=1)
            continue
        factor = max(1, int(multiplier)) if (
            multiplier_until is None or cursor < multiplier_until) else 1
        if any(begin <= cursor < finish for begin, finish in boosts):
            factor *= 2
        reward = max(0, int(round(float(base_reward) * factor * 100)))
        count = min(rate, tap_limit - today_taps) if tap_limit else rate
        if cap_cents and reward:
            count = min(count, math.ceil((cap_cents - today_cents) / reward))
        if count <= 0:
            cursor += timedelta(seconds=1)
            continue
        gain = count * reward
        if cap_cents:
            gain = min(gain, cap_cents - today_cents)
        total_taps += count
        today_taps += count
        gain_cents += gain
        today_cents += gain
        cursor += timedelta(seconds=1)

    # Regeneration happens as usual, but automatic taps never consume energy.
    clock = min(end, energy_at or end)
    if energy < maximum:
        restored = max(0, int((end - clock).total_seconds()) // interval)
        if restored:
            energy = min(maximum, energy + restored)
            clock = end if energy >= maximum else clock + timedelta(
                seconds=restored * interval)
    else:
        clock = end

    if earned_day != end.date().isoformat():
        earned_day = end.date().isoformat()
        today_cents = today_taps = 0

    # Keep the fractional part of start for deterministic repeated polls.
    settled = start + timedelta(seconds=max(
        0, int((end - start).total_seconds())))
    return dict(energy=energy, energy_at=clock, settled_at=settled,
                taps=total_taps, taps_today=today_taps,
                gain=gain_cents / 100,
                earned_date=earned_day, earned_today=today_cents / 100)
