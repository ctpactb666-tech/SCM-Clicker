"""Deterministic offline auto taps; clocks and energy are owned by the server."""
from datetime import timedelta
import math


def settle(*, start, end, energy, maximum, energy_at, interval, rate,
           base_reward, multiplier=1, multiplier_until=None, boosts=(),
           cap=0, earned_date=None, earned_today=0):
    # Legacy income clocks can predate the last energy snapshot. Preserve
    # subsecond auto progress for normal repeated reads, including a full bar.
    start=min(end,energy_at if energy_at-start>=timedelta(seconds=1) else start)
    cursor=start+timedelta(seconds=1)
    energy=max(0,min(maximum,int(energy)))
    clock=energy_at
    earned_day=earned_date
    today_cents=int(round(float(earned_today or 0)*100))
    gain_cents=taps=0
    cap_cents=max(0,int(round(cap*100)))

    def refill(at):
        nonlocal energy,clock
        if energy>=maximum:
            return
        ticks=max(0,int((at-clock).total_seconds())//interval)
        if ticks:
            energy=min(maximum,energy+ticks)
            clock=(at if energy>=maximum else clock+timedelta(seconds=ticks*interval))

    while cursor<=end:
        day=cursor.date().isoformat()
        if day!=earned_day:
            earned_day=day
            today_cents=0
        if cap_cents and today_cents>=cap_cents:
            cursor=cursor.replace(hour=0,minute=0,second=0,microsecond=0)+timedelta(days=1)
            continue
        refill(cursor)
        if energy<=0:
            cursor=max(cursor+timedelta(seconds=1),clock+timedelta(seconds=interval))
            continue
        factor=max(1,multiplier) if multiplier_until is None or cursor<multiplier_until else 1
        if any(begin<=cursor<finish for begin,finish in boosts):
            factor*=2
        reward=max(0,int(round(base_reward*factor*100)))
        count=min(energy,rate)
        if cap_cents and reward:
            count=min(count,math.ceil((cap_cents-today_cents)/reward))
        gain=count*reward
        if cap_cents:
            gain=min(gain,cap_cents-today_cents)
        # A full bar cannot bank time before spending its first energy.
        if energy>=maximum:
            clock=cursor
        energy-=count
        taps+=count
        gain_cents+=gain
        today_cents+=gain
        cursor+=timedelta(seconds=1)
    refill(end)
    if end.date().isoformat()!=earned_day:
        earned_day=end.date().isoformat()
        today_cents=0
    settled=start+timedelta(seconds=max(0,int((end-start).total_seconds())))
    return dict(energy=energy,energy_at=clock,settled_at=settled,taps=taps,
                gain=gain_cents/100,earned_date=earned_day,earned_today=today_cents/100)
