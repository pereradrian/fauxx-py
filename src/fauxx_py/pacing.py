"""When actions happen (Fauxx ActionBudget, DailyRhythm, SessionScheduler, issue #322).

- Intensity = average actions per hour: Low 12, Medium 60, High 200, Max 500.
- Nothing outside the active hours (07-23 by default). Inside them each persona has its own day: it wakes a while
  after the window opens (jittered daily), ramps up, plateaus and winds down, except on the odd late night. Its volume
  varies day to day and leans to weekends or weekdays; the mean over each calendar week is at most the rate.
- Actions are paid from a budget that accrues at that pace, with at most one hour of it saved, so no hour can hold
  more than about twice the rate (also enforced as a hard ceiling).
- Activity comes in sessions: short bursts on one topic seconds apart, reading pauses between bursts (at least 30 s
  at Low and Medium), and breaks of minutes to over an hour while the budget saves up.
"""
from __future__ import annotations

import datetime as dt
import math
import random

from .hashing import pick
from .personas import SessionHabits

CAPACITY_HOURS = 1.0
MIN_DAY_FACTOR, MAX_DAY_FACTOR = 0.5, 1.5
MAX_PLATEAU = 1.8
MAX_SHAPED_SHARE = 0.6
WAKE_JITTER_SD = 45 * 60
HOURLY_CEILING = 2.0
END_GUARD = 120  # no action starts in the last two minutes of the window


def _unit(key: str, domain: str) -> float:
    return (pick(key, domain, 0, 1_000_000) + 0.5) / 1_000_000


def _normal(key: str, domain: str) -> float:
    """A standard normal draw from the portable hash (Box-Muller)."""
    u1, u2 = _unit(key, domain + ":a"), _unit(key, domain + ":b")
    return math.sqrt(-2 * math.log(u1)) * math.cos(2 * math.pi * u2)


def lognormal(rng: random.Random, median: float, sigma: float = 0.8) -> float:
    return median * math.exp(rng.gauss(0, sigma))


class DailyRhythm:
    def __init__(self, habits: SessionHabits, active_hours: tuple[int, int]):
        self.h = habits
        self.start_h, self.end_h = active_hours

    def window(self, day: dt.date) -> tuple[dt.datetime, dt.datetime]:
        start = dt.datetime.combine(day, dt.time(self.start_h % 24))
        end = dt.datetime.combine(day, dt.time(0)) + dt.timedelta(hours=self.end_h if self.end_h > self.start_h else self.end_h + 24)
        return start, end

    def _raw_factor(self, day: dt.date) -> float:
        lean = self.h.weekend_ratio if day.weekday() >= 5 else 1.0
        f = lean * math.exp(self.h.daily_spread * _normal(self.h.key, f"day:{day.isoformat()}"))
        return min(MAX_DAY_FACTOR, max(MIN_DAY_FACTOR, f))

    def day_factor(self, day: dt.date) -> float:
        monday = day - dt.timedelta(days=day.weekday())
        week = [self._raw_factor(monday + dt.timedelta(days=i)) for i in range(7)]
        mean = sum(week) / 7
        return self._raw_factor(day) / mean if mean > 1 else self._raw_factor(day)

    def _shape(self, day: dt.date):
        start, end = self.window(day)
        length = (end - start).total_seconds()
        wake = max(0.0, self.h.wake_delay_s + WAKE_JITTER_SD * _normal(self.h.key, f"wake:{day.isoformat()}"))
        ramp = self.h.ramp_s
        late = _unit(self.h.key, f"late:{day.isoformat()}") < self.h.late_night_chance
        wind = 0.0 if late else self.h.wind_down_s
        shaped = wake + ramp + wind
        if shaped > MAX_SHAPED_SHARE * length:
            k = MAX_SHAPED_SHARE * length / shaped
            wake, ramp, wind = wake * k, ramp * k, wind * k
        flat = length - wake - ramp - wind
        plateau = min(MAX_PLATEAU, self.day_factor(day) * length / max(1.0, ramp / 2 + flat + wind / 2))
        return start, end, wake, ramp, flat, wind, plateau

    def pace(self, t: dt.datetime) -> float:
        """Accrual at `t` as a multiple of the rate (0 outside the window)."""
        for day in (t.date(), t.date() - dt.timedelta(days=1)):
            start, end, wake, ramp, flat, wind, plateau = self._shape(day)
            if start <= t < end:
                s = (t - start).total_seconds()
                if s < wake:
                    return 0.0
                if s < wake + ramp:
                    return plateau * (s - wake) / max(1.0, ramp)
                if s < wake + ramp + flat:
                    return plateau
                return plateau * max(0.0, (end - t).total_seconds()) / max(1.0, wind) if wind else plateau
        return 0.0

    def in_window(self, t: dt.datetime) -> bool:
        for day in (t.date(), t.date() - dt.timedelta(days=1)):
            start, end = self.window(day)
            if start <= t < end - dt.timedelta(seconds=END_GUARD):
                return True
        return False

    def next_open(self, t: dt.datetime) -> dt.datetime:
        for d in range(0, 3):
            start, _ = self.window(t.date() + dt.timedelta(days=d))
            if start > t:
                return start
        return t + dt.timedelta(hours=1)

    def accrued(self, a: dt.datetime, b: dt.datetime, step: float = 60.0) -> float:
        """Integral of pace over [a, b] in hours of the rate."""
        total, t = 0.0, a
        while t < b:
            nxt = min(b, t + dt.timedelta(seconds=step))
            total += self.pace(t) * (nxt - t).total_seconds()
            t = nxt
        return total / 3600


class Budget:
    def __init__(self, rhythm: DailyRhythm, rate: int, now: dt.datetime, spent_today: int = 0):
        self.rhythm, self.rate = rhythm, rate
        start, _ = rhythm.window(now.date())
        if now < start:
            start, _ = rhythm.window(now.date() - dt.timedelta(days=1))
        # Replay: the budget never carries over between windows; it is rebuilt from the window's start.
        self.balance = min(self.capacity, rhythm.accrued(start, now) * rate - spent_today) if now >= start else 0.0
        self.last = now

    @property
    def capacity(self) -> float:
        return CAPACITY_HOURS * self.rate

    def update(self, now: dt.datetime, rate: int | None = None) -> None:
        if rate is not None and rate != self.rate:
            self.rate = rate
        if now > self.last:
            self.balance = min(self.capacity, self.balance + self.rhythm.accrued(self.last, now) * self.rate)
            self.last = now

    def affordable(self) -> bool:
        return self.balance >= 1.0

    def spend(self) -> None:
        self.balance -= 1.0

    def seconds_until(self, actions: float, now: dt.datetime, limit: float = 6 * 3600) -> float:
        """Seconds until `actions` are saved (stepping forward); `limit` when not within it."""
        need = actions - self.balance
        if need <= 0:
            return 0.0
        t, acc = now, 0.0
        while (t - now).total_seconds() < limit:
            t2 = t + dt.timedelta(seconds=60)
            acc += self.rhythm.pace(t) * 60 / 3600 * self.rate
            t = t2
            if acc >= need:
                return (t - now).total_seconds()
        return limit


class Scheduler:
    """Turns the budget and the persona's session habits into the delay before the next action."""

    def __init__(self, habits: SessionHabits, rng: random.Random):
        self.h, self.rng = habits, rng
        self.in_session = False
        self.burst_left = 0
        self.new_topic = True

    def topic_gap(self, rate: int) -> float:
        return 30.0 if rate <= 60 else (9.0 if rate <= 200 else 5.0)

    def next_delay(self, budget: Budget, now: dt.datetime, last_hour_count: int) -> tuple[float, bool]:
        """(seconds to wait, whether the next action starts a new topic)."""
        rhythm = budget.rhythm
        if not rhythm.in_window(now):
            self.in_session = False
            return max(60.0, (rhythm.next_open(now) - now).total_seconds()), True
        if last_hour_count >= HOURLY_CEILING * budget.rate:
            return 300.0, False
        if not budget.affordable():
            self.in_session = False
            brk = lognormal(self.rng, self.h.break_median_s)
            need = budget.seconds_until(1.0, now)
            full = budget.seconds_until(budget.capacity, now)
            return max(need, min(brk, full), 60.0), True
        if not self.in_session:
            self.in_session = True
            self.burst_left = self._burst()
            return 0.0, True
        if self.burst_left > 0:
            self.burst_left -= 1
            mean_gap = 3600.0 / (budget.rate * self.h.session_pace)
            return min(mean_gap * 4, lognormal(self.rng, self.h.think_median_s) + mean_gap / 2), False
        # end of a burst: maybe end the session early, else pause and pick (or keep) a topic
        if self.rng.random() < self.h.end_early:
            self.in_session = False
            return max(60.0, lognormal(self.rng, self.h.break_median_s / 2)), True
        self.burst_left = self._burst()
        keep = self.rng.random() < self.h.stay_on_topic
        gap = self.topic_gap(budget.rate) + lognormal(self.rng, 20.0, 0.6)
        return gap, not keep

    def _burst(self) -> int:
        p = 1.0 / max(1.0, self.h.burst_mean)
        n = 1
        while self.rng.random() > p and n < 12:
            n += 1
        return n - 1
