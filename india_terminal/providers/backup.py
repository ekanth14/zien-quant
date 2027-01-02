"""A second provider for the moments when the first one has no answer.

The first provider answers everything it can. The second is asked only when a call fails, when a stock is missing from the answer, or
when prices have stopped moving during the session. An order book always comes whole from one of the two, never mixed.

Before a purchase the fleet also compares the two prices (`agree`). When they differ by more than `backup.disagree`, one of them is
wrong and nobody knows which, so the purchase is refused.

The idea comes from pull request 6 by chethanchintu. Both providers must give real-time prices: Yahoo's may be late, and a late price
must never fill an order."""
import threading
import time
from collections import Counter
from datetime import datetime

from ..market import CONFIG, IST, session
from .base import Provider, SignedOut, split, ticker

FAILURES = (ValueError, OSError, RuntimeError)          # ProviderError is a ValueError, the Rust core's error a RuntimeError


class WithBackup(Provider):
    def __init__(self, first, second, clock=time.time):          # both keep their own archive and pace
        self.first, self.second, self.clock, self.rules = first, second, clock, CONFIG["backup"]
        self.name, self.source, self.realtime, self.runtime = first.name, first.source, first.realtime, first.runtime
        self.archive, self.quote_batch = first.archive, first.quote_batch
        self.lock, self.answers = threading.Lock(), Counter()
        self.failures, self.rest_until, self.since, self.why = 0, 0.0, None, None

    @property
    def ticks(self):
        return self.first.ticks or self.second.ticks

    @property
    def prompt_bars(self):
        return self.first.prompt_bars

    # ---- who answers
    def _failed(self, exc):
        with self.lock:
            now = self.clock()
            self.failures += 1
            self.why, self.since = str(exc)[:160] or type(exc).__name__, self.since or now
            if isinstance(exc, SignedOut):
                self.rest_until = now + self.rules["signed_out"]
            elif self.failures >= 3:                                # one refused stock is no reason to leave the provider alone
                self.rest_until = now + self.rules["rest"]

    def _worked(self):
        with self.lock:
            self.failures, self.rest_until, self.since, self.why = 0, 0.0, None, None

    def _ask(self, call):
        """The first provider's answer, else the second's. When both fail, the first one's reason is the useful one."""
        problem = None
        if self.clock() >= self.rest_until:
            try:
                value = call(self.first)
                self._worked()
                self.answers[self.first.name] += 1
                return value
            except FAILURES as exc:
                self._failed(exc)
                problem = exc
        try:
            value = call(self.second)
        except FAILURES:
            if problem is not None:
                raise problem
            raise
        self.answers[self.second.name] += 1
        return value

    # ---- the broker interface
    def quotes(self, tickers):
        tickers = list(dict.fromkeys(tickers))
        out, problem = {}, None
        if self.clock() >= self.rest_until:
            try:
                out = self.first.quotes(tickers)
                self._worked()
                self.answers[self.first.name] += 1
            except FAILURES as exc:
                self._failed(exc)
                problem = exc
        now = self.clock()
        newest = max((q.get("stamp") or 0 for q in out.values()), default=0)
        frozen = bool(out) and now - newest > self.rules["frozen"] and session(datetime.fromtimestamp(now, IST))["status"] == "Open"
        wanted = tickers if frozen else [t for t in tickers if t not in out]
        if not wanted:
            return out
        try:
            more = self.second.quotes(wanted)
        except FAILURES:
            if out:
                return out
            if problem is not None:
                raise problem from None
            raise
        newer = {t: q for t, q in more.items() if t not in out or (q.get("stamp") or 0) > (out[t].get("stamp") or 0)}
        if newer:
            self.answers[self.second.name] += 1
        return {**out, **newer}

    def depth(self, tick):
        return self._ask(lambda p: p.depth(tick))

    def history(self, symbol, tf, days):
        return self._ask(lambda p: p.history(symbol, tf, days))

    def forming(self, symbol, tf):
        return self._ask(lambda p: p.forming(symbol, tf))

    def halted(self):
        try:
            found = self.first.halted() if self.clock() >= self.rest_until else None
        except FAILURES as exc:
            self._failed(exc)
            found = None
        return self.second.halted() if found is None else found

    def ohlc_rows(self, tickers):
        from ..moneyflow import quote_rows
        return self._ask(lambda p: quote_rows(p, tickers))

    def rows_and_books(self, tickers):
        from ..moneyflow import rows_and_books
        return self._ask(lambda p: rows_and_books(p, tickers))

    def status(self):
        return self._ask(lambda p: p.status())

    def call(self, path, query=None):
        return self.first.call(path, query)

    # ---- what the fleet and the System page ask
    def agree(self, tick, price):
        """None when both providers see about the same price now, or when only one of them sees any. Else what each says."""
        if self.clock() < self.rest_until:
            return None                                             # the second is already the one answering
        tick = ticker(*split(tick))
        try:
            other = self.second.quotes([tick]).get(tick) or {}
        except FAILURES:
            return None
        if not 0 <= self.clock() - (other.get("stamp") or 0) <= 30 or not price:
            return None
        if abs(other["price"] / price - 1) <= self.rules["disagree"]:
            return None
        return f"{self.first.name} {price:.2f}, {self.second.name} {other['price']:.2f}"

    def report(self):
        """For fleet.json: who answers, since when and why. No keys."""
        with self.lock:
            return {"first": self.first.name, "second": self.second.name, "since": self.since, "why": self.why,
                    "resting": self.clock() < self.rest_until, "answers": dict(self.answers)}
