#!/usr/bin/env python3
"""Jupiter test: a pretend-money account for SOL, ETH and BTC. It has no wallet and cannot place a real trade.
Rule (4-hour prices, 1x, no borrowing): averages of the last 10, 20, 30, 40 and 50 closes.
Bet up when 10>20>30>40>50, close when 10<20 and 20<30. Bet down on the full reverse. Decided on a finished bar, filled at the next open."""
import json, os, random, time
import requests

COINS = ("SOL", "ETH", "BTC")
BAR = 4 * 3600 * 1000           # ms
FEE = 0.0009                    # each side: 0.06% Jupiter fee + price impact and slippage allowance (an estimate)
BORROW = 0.000016               # each hour a position is open (an estimate, the real rate moves)
START = 1000.0
DAYS = 90
RANDOMS = 200                   # luck yardstick: traders who enter, pick a side and leave at random, with the same costs
P_ENTER, HOLDS, P_UP = 0.05, (13, 18, 21, 28, 34, 41, 55), 0.5  # the pace the rule showed on past prices


def signals(closes):
    """(open up, open down, close up, close down) from closes, the last one being a finished bar."""
    if len(closes) < 50:
        return False, False, False, False
    a, b, c, d, e = (sum(closes[-n:]) / n for n in (10, 20, 30, 40, 50))
    return a > b > c > d > e, a < b < c < d < e, a < b and b < c, a > b and b > c


def flat(eq):
    return {"eq": eq, "side": 0, "entry": 0.0, "base": eq, "bars": 0}


def enter(p, side, price):
    p.update(side=side, entry=price, base=p["eq"] * (1 - FEE), bars=0)


def leave(p, price):
    gain = p["side"] * (price / p["entry"] - 1) - FEE - BORROW * 4 * p["bars"]
    p["eq"] = max(0.0, p["base"] * (1 + gain))
    p["side"] = 0
    return gain


def worth(p, price):
    if not p["side"]:
        return p["eq"]
    return max(0.0, p["base"] * (1 + p["side"] * (price / p["entry"] - 1) - BORROW * 4 * p["bars"]))


def step(p, closes, open_price):
    """One new 4-hour bar for the rule. Returns ('open', side) / ('close', side, gain, entry) / None."""
    up, down, end_up, end_down = signals(closes)
    if p["side"]:
        p["bars"] += 1
        if (p["side"] > 0 and end_up) or (p["side"] < 0 and end_down):
            side, entry = p["side"], p["entry"]
            return "close", side, leave(p, open_price), entry
    elif p["eq"] > 0 and (up or down):
        enter(p, 1 if up else -1, open_price)
        return "open", p["side"]
    return None


class Test:
    def __init__(self, path, say):
        self.path, self.say = path, say
        try:
            with open(path) as f:
                self.s = json.load(f)
        except (OSError, ValueError):
            self.s = None

    def save(self):
        with open(self.path + ".new", "w") as f:
            json.dump(self.s, f)
        os.replace(self.path + ".new", self.path)

    def begin(self, bar):
        each = START / len(COINS)
        self.s = {"started": bar, "bar": bar, "acc": {c: flat(each) for c in COINS}, "trades": [], "price": {}, "curve": [], "done": False, "out": [],
                  "rand": [{c: dict(flat(each), left=0) for c in COINS} for _ in range(RANDOMS)]}

    @staticmethod
    def candles(coin, now, since):
        r = requests.post("https://api.hyperliquid.xyz/info", timeout=15, json={"type": "candleSnapshot", "req": {
            "coin": coin, "interval": "4h", "startTime": min(now - 200 * BAR, since - 60 * BAR), "endTime": now}})
        r.raise_for_status()
        rows = [(int(k["t"]), float(k["o"]), float(k["c"])) for k in r.json()]
        if len(rows) < 60 or any(b[0] - a[0] != BAR for a, b in zip(rows, rows[1:])):
            raise ValueError("candles with a gap")
        return rows

    def tick(self, now_ms=None):
        """Called every minute. Trades only when a new 4-hour bar has begun."""
        now_ms = now_ms or int(time.time() * 1000)
        bar = now_ms // BAR * BAR
        if self.s is None:
            self.begin(bar)
            self.s["out"].append(f"🧪 Jupiter test started with a pretend ${START:,.0f}, split across SOL, ETH and BTC. "
                                 "It checks the prices every 4 hours. Send /jupiter any time.")
            self.save()
        try:
            if bar > self.s["bar"] or not self.s["price"]:
                self.move(bar, now_ms)
        finally:  # messages wait in the file until Telegram has taken them
            while self.s["out"]:
                self.say(self.s["out"][0])
                self.s["out"].pop(0)
                self.save()

    def move(self, bar, now_ms):
        data = {c: self.candles(c, now_ms, self.s["bar"]) for c in COINS}
        if any(rows[-1][0] != bar or rows[0][0] > self.s["bar"] - 50 * BAR for rows in data.values()):
            return  # the new bar is not published yet: try again next minute
        news = []
        for t in range(self.s["bar"] + BAR, bar + 1, BAR):  # more than one after a stop of the server
            if not self.s["done"]:
                self.one_bar(t, data, news)
        self.s["price"] = {c: data[c][-1][2] for c in COINS}
        if news:
            self.s["out"].append("🧪 Jupiter test (pretend money)\n\n" + "\n\n".join(news) + f"\n\nAccount: ${self.total():,.2f}, started with ${START:,.0f}")
        if self.s["done"] is True:
            self.s["done"] = "told"
            self.s["out"].append(self.verdict())
        self.save()

    def one_bar(self, t, data, news):
        at = {c: next(k for k, r in enumerate(data[c]) if r[0] == t) for c in COINS}
        opens = {c: data[c][at[c]][1] for c in COINS}
        for c, price in opens.items():
            e = step(self.s["acc"][c], [r[2] for r in data[c][:at[c]]], price)
            if e and e[0] == "open":
                news.append(f"{c}: opened a bet that the price goes {'UP' if e[1] > 0 else 'DOWN'} at ${price:,.2f}")
            elif e:
                self.s["trades"].append({"coin": c, "side": e[1], "gain": e[2], "in": e[3], "out": price, "t": t})
                news.append(f"{c}: closed the {'UP' if e[1] > 0 else 'DOWN'} bet at ${price:,.2f}, {'made' if e[2] >= 0 else 'lost'} {abs(e[2]):.1%}")
            for r in self.s["rand"]:
                luck(r[c], price)
        self.s["bar"] = t
        r = sorted(sum(worth(x[c], opens[c]) for c in COINS) for x in self.s["rand"])
        me = sum(worth(self.s["acc"][c], opens[c]) for c in COINS)
        self.s["curve"].append([t, round(me, 2), round(r[RANDOMS // 20], 2), round(r[RANDOMS // 2], 2), round(r[-RANDOMS // 20], 2),
                                round(sum(x < me for x in r) / RANDOMS, 3)])
        self.s["done"] = t - self.s["started"] >= DAYS * 86400000

    def total(self):
        return self.s["curve"][-1][1] if self.s["curve"] else START

    def verdict(self):
        me, beat = self.s["curve"][-1][1], self.s["curve"][-1][5]
        good = me > START and beat >= 0.95
        return (f"🧪 The {DAYS}-day Jupiter test is finished.\n\n$1,000 became ${me:,.2f} (pretend money). It beat {beat:.0%} of {RANDOMS} random traders.\n\n"
                + ("PASS: it made money and beat at least 95% of random traders. That is a good sign, not a promise." if good
                   else "NOT PASSED: it needed to make money AND beat at least 95% of random traders. Please do not use real money on it."))

    def text(self):
        if not self.s:
            return "The Jupiter test has not started yet."
        s, day = self.s, (self.s["bar"] - self.s["started"]) // 86400000
        lines = []
        for c in COINS:
            p = s["acc"][c]
            now = s["price"].get(c)
            if p["side"] and now:
                lines.append(f"{c}: betting {'UP' if p['side'] > 0 else 'DOWN'} from ${p['entry']:,.2f}, now {p['side'] * (now / p['entry'] - 1):+.1%}")
            else:
                lines.append(f"{c}: waiting, no bet open")
        wins = sum(t["gain"] > 0 for t in s["trades"])
        beat = s["curve"][-1][5] if s["curve"] else None
        return (f"🧪 Jupiter test, pretend money, day {day} of {DAYS}\n\nAccount: ${self.total():,.2f}, started with ${START:,.0f}\n" + "\n".join(lines)
                + f"\n\nFinished bets: {len(s['trades'])}, of which {wins} made money"
                + (f"\nBeating {beat:.0%} of {RANDOMS} random traders (needs 95% and a profit at day {DAYS})" if beat is not None and s["trades"] else "")
                + "\n\nPrices are updated every 4 hours.")

    def data(self):
        if not self.s:
            return None
        s = self.s
        return {"started": s["started"], "bar": s["bar"], "days": DAYS, "start": START, "done": bool(s["done"]), "curve": s["curve"], "trades": s["trades"][-30:],
                "count": len(s["trades"]), "wins": sum(t["gain"] > 0 for t in s["trades"]), "price": s["price"],
                "acc": {c: {k: s["acc"][c][k] for k in ("side", "entry")} for c in COINS}}


def luck(p, price):
    if p["side"]:
        p["bars"] += 1
        p["left"] -= 1
        if p["left"] <= 0:
            leave(p, price)
    elif p["eq"] > 0 and random.random() < P_ENTER:
        enter(p, 1 if random.random() < P_UP else -1, price)
        p["left"] = random.choice(HOLDS)
