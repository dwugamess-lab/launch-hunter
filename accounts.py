#!/usr/bin/env python3
"""Pretend trading accounts A to H ($1,000 each) for Telegram: /accounts  /holding A  /accountdays
It reads public Bybit prices every 4 hours and works out what each account would be worth.
It has no wallet, no keys and cannot place a trade. Run as its own short process so the main bot stays light."""
import json, math, os, sys, time
from array import array
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "accounts.json")
BASE = os.environ.get("BYBIT_URL", "https://api.bybit.com")
H, B4 = 3600000, 14400000
utc = lambda *a: int(datetime(*a, tzinfo=timezone.utc).timestamp() * 1000)
T0 = utc(2026, 5, 1)                       # prices are read from here, so every average is warmed up
START, NOON = utc(2026, 12, 25, 16), utc(2026, 12, 26, 4)   # midnight and noon on 26 Dec, Singapore
NAN = float("nan")
NAMES = {"A": "All nine rules, small bets", "B": "Three simple rules, small bets",
         "C": "Six rules, without the crowd rules", "D": "All nine rules, big bets (up to 3x)",
         "E": "New crowd rule by itself", "F": "Nine rules plus crowd rules, first 3x-a-year try",
         "G": "Simple bot: only two crowd rules", "H": "Everything together, best 3x-a-year try"}
STABLE = {s + "USDT" for s in "USDC USDE BUSD XAUT PAXG FDUSD TUSD DAI".split()}
ok = lambda x: x == x
clip = lambda x, m=1.0: max(-m, min(m, x))


# ---------- reading public prices ----------
class Feed:
    def __init__(self):
        import requests
        self.s, self.bad = requests.Session(), 0

    def get(self, path):
        for k in range(8):
            try:
                j = self.s.get(BASE + "/v5/market/" + path, timeout=20).json()
                if j.get("retCode") == 0:
                    return j["result"]
            except Exception:
                pass
            time.sleep(1 + k)
        self.bad += 1
        return {"list": []}


def spread(job, items, n=6):
    with ThreadPoolExecutor(n) as ex:
        return list(ex.map(job, items))


def series(n, v=NAN, t="d"):
    return array(t, [v]) * n


def ms(a, n, need):
    """rolling average and spread over n bars, skipping gaps"""
    N = len(a); m, s = series(N), series(N); u = q = 0.0; c = 0
    for i in range(N):
        if ok(a[i]):
            u += a[i]; q += a[i] ** 2; c += 1
        if i >= n and ok(a[i - n]):
            u -= a[i - n]; q -= a[i - n] ** 2; c -= 1
        if c >= need:
            m[i] = u / c; s[i] = math.sqrt(max(0.0, q / c - (u / c) ** 2))
    return m, s


def band(p, n):
    m, s = ms(p, n, n); o = array("b", [0]) * len(p); q = 0
    for i in range(len(p)):
        if not ok(m[i]) or not ok(p[i]):
            q = 0; continue
        if p[i] > m[i] + s[i]: q = 1
        elif p[i] < m[i] - s[i]: q = -1
        elif (q > 0 and p[i] < m[i]) or (q < 0 and p[i] > m[i]): q = 0
        o[i] = q
    return o


class Coin:
    pass


def load(fd, NB):
    names = []
    for st in ("Trading", "Closed"):
        cur = ""
        while True:
            r = fd.get(f"instruments-info?category=linear&status={st}&limit=1000" + (f"&cursor={cur}" if cur else ""))
            for x in r["list"]:
                if (x.get("quoteCoin") == "USDT" and x.get("contractType") == "LinearPerpetual"
                        and (x.get("symbolType") or "") in ("", "innovation", "adventure") and x["symbol"] not in STABLE):
                    names.append(x["symbol"])
            cur = r.get("nextPageCursor") or ""
            if not cur:
                break
            cur = quote(cur, safe="")
    D = {}

    def one(s):
        c = Coin(); c.p, c.to, c.rg = series(NB), series(NB, 0.0), series(NB, 0.0); n = 0
        for a in range(0, NB, 1000):
            r = fd.get(f"kline?category=linear&symbol={s}&interval=240&limit=1000&start={T0 + a * B4}&end={T0 + min(NB, a + 1000) * B4 - 1}")
            for k in r["list"]:
                i = round((int(k[0]) - T0) / B4)
                if 0 <= i < NB and float(k[6]) > 0:
                    c.p[i] = float(k[4]); c.to[i] = float(k[6]); c.rg[i] = (float(k[2]) - float(k[3])) / float(k[4]); n += 1
        if n <= 100:
            return
        p = c.p
        c.r = series(NB)
        for i in range(1, NB):
            c.r[i] = p[i] / p[i - 1] - 1
        c.v = ms(c.r, 180, 100)[1]; c.tv = ms(c.to, 180, 180)[0]
        c.m = array("b", [0]) * NB
        D[s] = c
    spread(one, list(dict.fromkeys(names)))
    cur, last = [], -1
    for i in range(180, NB):
        mo = datetime.fromtimestamp((T0 + i * B4) / 1000, timezone.utc).month
        if mo != last:
            last = mo
            good = [s for s, c in D.items() if ok(c.p[i]) and c.v[i] > 0 and c.tv[i] > 0]
            cur = sorted(good, key=lambda s: -D[s].tv[i])[:30]
        for s in cur:
            D[s].m[i] = 1
    EV = {s: c for s, c in D.items() if 1 in c.m}
    for c in EV.values():
        c.lp = array("d", [math.log(x) if ok(x) else NAN for x in c.p]); c.b = [band(c.p, n) for n in (120, 198, 300)]
    return EV


def load_crowd(fd, EV, NB):
    def one(it):
        s, c = it; c.f, c.oi, c.ar = series(NB, 0.0, "f"), series(NB, NAN, "f"), series(NB, NAN, "f")
        on = [i for i in range(NB) if c.m[i]]; st, en = T0 + max(0, on[0] - 60) * B4, T0 + (on[-1] + 3) * B4; e = en
        while True:
            r = fd.get(f"funding/history?category=linear&symbol={s}&limit=200&endTime={e}")["list"]
            if not r:
                break
            for x in r:
                i = (int(x["fundingRateTimestamp"]) + 60000 - T0) // B4
                if 0 <= i < NB:
                    c.f[i] += float(x["fundingRate"])
            e = int(r[-1]["fundingRateTimestamp"]) - 1
            if e < st or len(r) < 200:
                break
        for u, arr, lim, key in (("open-interest?category=linear&intervalTime=4h", c.oi, 200, "openInterest"),
                                 ("account-ratio?category=linear&period=4h", c.ar, 500, "buyRatio")):
            for a in range(st, en, lim * B4):
                r = fd.get(f"{u}&symbol={s}&limit={lim}&startTime={a}&endTime={min(en, a + lim * B4 - 1)}")["list"]
                for x in r:
                    i = round((int(x["timestamp"]) - T0) / B4) - 1
                    if 0 <= i < NB:
                        arr[i] = float(x[key])
    spread(one, list(EV.items()))


# ---------- the nine rules (frozen 26 Dec 2026) ----------
def signals(EV, NB, on):
    bt = EV["BTCUSDT"].b[1]; W = {}
    for s, x in EV.items():
        m, v, lp, p = x.m, x.v, x.lp, x.p; w = series(NB, 0.0)
        Z = lambda i, n: (lp[i] - lp[i - n]) / (v[i] * math.sqrt(n)) if i >= n else NAN

        def run(wt, hold, c):
            if not wt:
                return
            a = 99
            for i in range(250, NB):
                a = 0 if m[i] and v[i] > 0 and c(i) else a + 1
                if a < hold and ok(p[i]):
                    w[i] += wt
        if 1 in on:
            for l, z, h in ((12, 1.5, 12), (18, 1.5, 12), (18, 2, 12), (30, 1.5, 12), (18, 1.5, 6), (18, 1.5, 18)):
                run(1 / 6, h, lambda i: bt[i] > 0 and x.b[1][i] > 0 and Z(i, l) > z)
        if 2 in on:
            sq = [r * r for r in x.r]
            rv = lambda i: math.sqrt(sum(sq[i - 41:i + 1]) / 42)
            for k in (1.5, 2):
                for f in (.6, .7):
                    run(.7 / 4, 18, lambda i: Z(i, 3) > k and rv(i - 3) < f * v[i])
        if 3 in on:
            for k in (.7, 1):
                for h in (6, 12):
                    run(.5 / 4, h, lambda i: Z(i, 42) > k and Z(i, 6) < -1)
        if 4 in on:
            run(.5, 6, lambda i: Z(i, 6) < -3)
        if 5 in on:
            for b in x.b:
                for i in range(NB):
                    if m[i] and b[i] < 0:
                        w[i] -= .4 / 3
        if 6 in on:
            f6 = lambda i: sum(x.f[i - 5:i + 1]) * 1e4
            for n in (120, 150, 180, 240, 360):
                run(-.8 / 5, 18, lambda i: i > 370 and f6(i) > 3.2 and Z(i, n) < -1)
        A = lambda i: x.ar[i] if ok(x.ar[i]) else x.ar[i - 1]
        O = lambda i: x.oi[i] if x.oi[i] > 0 else x.oi[i - 1]
        lg = lambda i: math.log(O(i - 1) / O(i - 43)) * 100 if O(i - 43) > 0 and O(i - 1) > 0 else NAN
        if 7 in on:
            for t in (.5, .52, .55):
                for h in (1, 3):
                    run(.1, h, lambda i: A(i - 1) < t)
        if 8 in on:
            for t in (.06, .08, .1):
                for q in (5, 10):
                    for h in (3, 12):
                        run(-.05, h, lambda i: A(i - 1) - A(i - 43) > t and lg(i) > q)
        W[s] = w
    if 9 in on:
        G = lambda c, i: c.ar[i] if ok(c.ar[i]) else c.ar[i - 1]
        av, k = [0.0] * NB, [0] * NB
        for c in EV.values():
            for i in range(5, NB):
                if c.m[i]:
                    g = G(c, i - 1)
                    if g > 0:
                        av[i] += g; k[i] += 1
        for s, c in EV.items():
            e = h = 0.0; w = W[s]
            for i in range(5, NB):
                g = G(c, i - 1)
                z = clip((av[i] / k[i] - g) / .12) if c.m[i] and k[i] > 5 and g > 0 and ok(c.p[i]) else 0.0
                e = e + 2 / 13 * (z - e) if c.m[i] else 0.0
                if abs(e - h) > .1 or (e == 0 and h) or e * h < 0:
                    h = e
                w[i] += .5 * h
    return W


def book(EV, NB, W, size=.03, mxc=.05, gc=.5, e0=1000.0, slip=0.0, cost=.001):
    e, P, L, eq = e0, {}, {}, []
    for i in range(400, NB):
        g = 0.0
        for s in P:
            p = EV[s].p[i]; g -= P[s] * EV[s].f[i]
            if ok(p):
                r = p / L[s] - 1; g += P[s] * r; P[s] *= 1 + r; L[s] = p
        e += g; T, tot = {}, 0.0
        for s, x in EV.items():
            w0, v = W[s][i - 1], x.v[i - 1]
            if not w0 or not v > 0 or not ok(x.p[i]):
                if s in P:
                    T[s] = 0.0
                continue
            T[s] = clip(w0 * size * min(2, .8 / (v * 46.813)), mxc); tot += abs(T[s])
        f = gc / tot if tot > gc else 1.0
        for s, t in T.items():
            t *= f * e; d = t - P.get(s, 0.0)
            if not d or (t and (abs(d) <= .25 * abs(t) or abs(d) < 10)):
                continue
            e -= abs(d) * (cost + slip * EV[s].rg[i])
            if t:
                P[s] = t; L[s] = EV[s].p[i]
            else:
                P.pop(s, None)
        eq.append((T0 + (i + 1) * B4, e))
    return eq, {s: v / e for s, v in P.items()}


# ---------- the new hourly crowd rules ----------
def load_hours(fd, EV, NB):
    N = NB * 4; a0, c0 = (utc(2026, 11, 10) - T0) // H, (utc(2026, 6, 20) - T0) // H
    live = {s: c for s, c in EV.items() if 1 in c.m[c0 // 4:]}

    def one(it):
        s, c = it; c.hp, c.hr, c.ha = series(N, NAN, "f"), series(N, 0.0, "f"), series(N, NAN, "f")
        for b in range(a0, N, 1000):
            for k in fd.get(f"kline?category=linear&symbol={s}&interval=60&limit=1000&start={T0 + b * H}&end={T0 + min(N, b + 1000) * H - 1}")["list"]:
                i = round((int(k[0]) - T0) / H)
                if 0 <= i < N:
                    c.hp[i] = float(k[4]); c.hr[i] = (float(k[2]) - float(k[3])) / float(k[4])
        for b in range(c0, N, 500):
            for k in fd.get(f"account-ratio?category=linear&symbol={s}&period=1h&limit=500&startTime={T0 + b * H}&endTime={T0 + min(N, b + 500) * H - 1}")["list"]:
                i = round((int(k["timestamp"]) - T0) / H)
                if 0 <= i < N:
                    c.ha[i] = float(k["buyRatio"])
    spread(one, list(live.items()))
    return live


def hourly(HN, NB, want, span, cost=.001, slip=.05):
    """want(coin, hour) in -1..1, followed slowly (average over span hours). Returns hourly gains and what is held."""
    N = NB * 4; s0 = (utc(2026, 12, 18) - T0) // H; al = 2 / (span + 1); S, W, out = {}, {}, {}
    for i in range(s0 + 1, N):
        g, b = 0.0, i >> 2
        for s, w in W.items():
            c = HN[s]; r = c.hp[i] / c.hp[i - 1] - 1; g += w * (r if ok(r) else 0.0)
            if i % 4 == 3:
                g -= w * c.f[b]
        j = i - 1; bj = (j >> 2) - 1
        for s, c in HN.items():
            k = cost + slip * c.hr[i]
            if not c.m[bj] or not c.v[bj] > 0:
                S[s] = 0.0
                if s in W:
                    g -= abs(W.pop(s)) * k
                continue
            y = want(c, j); S[s] = S.get(s, 0.0) + al * ((y if ok(y) else 0.0) - S.get(s, 0.0))
            t = clip(S[s] * .03 * min(2, .8 / (c.v[bj] * 46.8)), .1)
            if abs(t) < .0005:
                t = 0.0
            d = abs(t - W.get(s, 0.0))
            if d > .25 * abs(t) and d > 0:
                g -= d * k
                if t: W[s] = t
                else: W.pop(s, None)
        out[T0 + (i + 1) * H] = g
    return out, dict(W)


def mood(HN, NB):
    """how far the share of accounts betting on a rise sits below its own 7-day average, all coins together"""
    N = NB * 4; s0 = (utc(2026, 6, 28) - T0) // H; ag = series(N)
    for j in range(s0, N):
        t = n = 0; b = (j >> 2) - 1
        for c in HN.values():
            if c.m[b]:
                q = [c.ha[k] for k in range(j - 168, j, 6) if c.ha[k] > 0]
                if len(q) > 14 and ok(c.ha[j]):
                    t += clip((sum(q) / len(q) - c.ha[j]) / .16); n += 1
        if n > 8:
            ag[j] = t / n
    return ag


def usual(ag, n=4320):
    """the mood measured against its own usual size over the last 180 days"""
    z, q, c = series(len(ag)), 0.0, 0
    for j, v in enumerate(ag):
        if ok(v):
            q += v * v; c += 1
        if j >= n and ok(ag[j - n]):
            q -= ag[j - n] ** 2; c -= 1
        if c > 240 and ok(v) and q > 0:
            z[j] = v / math.sqrt(q / c)
    return z


def trend(c, j):
    """+1 when the coin is above its price 7, 14 and 30 days ago, -1 when below all three"""
    return sum(1 if c.hp[j] > c.hp[j - n] else -1 for n in (168, 336, 720)) / 3


# ---------- all accounts ----------
def grow(pts, start):
    """[(time, value)] -> value of $1,000 from start, and the worst fall since"""
    pts = [p for p in pts if p[0] >= start]
    if not pts:
        return 1000.0, 0.0
    hi = low = 0.0
    for _, v in pts:
        hi = max(hi, v); low = min(low, v / hi - 1)
    return 1000 * pts[-1][1] / pts[0][1], low


def count(now=None):
    now = now or int(time.time() * 1000); NB = (now - T0) // B4; fd = Feed()
    EV = load(fd, NB)
    if len(EV) < 30 or "BTCUSDT" not in EV or not ok(EV["BTCUSDT"].p[-1]):
        raise RuntimeError(f"Bybit prices not available ({len(EV)} coins, {fd.bad} failed reads)")
    load_crowd(fd, EV, NB); HN = load_hours(fd, EV, NB)
    if fd.bad > 5:
        raise RuntimeError(f"too many failed reads ({fd.bad})")
    out = {"time": T0 + NB * B4, "books": {}}

    def put(k, pts, start, pos):
        v, low = grow(pts, start)
        out["books"][k] = {"now": round(v, 2), "fall": round(low, 5), "pos": sorted(([s.replace("USDT", ""), round(w, 5)] for s, w in pos.items()), key=lambda x: -abs(x[1]))}
    all9 = signals(EV, NB, range(1, 10))
    put("A", *(lambda r: (r[0], START, r[1]))(book(EV, NB, all9, e0=4800)))
    put("B", *(lambda r: (r[0], START, r[1]))(book(EV, NB, signals(EV, NB, (1, 4, 5)), e0=2300)))
    put("C", *(lambda r: (r[0], START, r[1]))(book(EV, NB, signals(EV, NB, range(1, 7)), e0=3000)))
    put("D", *(lambda r: (r[0], START, r[1]))(book(EV, NB, all9, .15, .3, 3, 5e5)))
    ag = mood(HN, NB)
    g10, p10 = hourly(HN, NB, lambda c, j: clip(ag[j] * 3), 48)
    glo, plo = hourly(HN, NB, lambda c, j: 1.0 if c.ha[j] < .52 else 0.0, 12)
    v, pts = 1000.0, []
    for t in sorted(g10):
        v *= 1 + g10[t]; pts.append((t, v))
    put("E", pts, NOON, p10)
    z = usual(ag)
    want = lambda c, j: clip(z[j] * .3 * (1 + math.copysign(1, z[j]) * trend(c, j))) if ok(z[j]) else 0.0
    under = lambda c, j: 1.0 if c.ha[j] < .52 else 0.0
    n13, p13 = hourly(HN, NB, want, 48, .0008, .01); nlo, qlo = hourly(HN, NB, under, 12, .0008, .01)

    def mix(k, nine, k9, parts):
        """nine rules (every 4 hours) plus hourly rules, each with its own size"""
        eq, p9 = nine; at = dict(eq); v, pts = 1000.0, []
        for t in sorted(g10):
            if t % B4 == 0 and (not k9 or (t in at and t - B4 in at)):
                v *= max(0.0, 1 + (k9 * (at[t] / at[t - B4] - 1) if k9 else 0.0) + sum(w * g.get(u, 0.0) for w, g, _ in parts for u in range(t - 3 * H, t + 1, H)))
                pts.append((t, v))
        pos = {}
        for w, d in [(k9, p9)] + [(w, q) for w, _, q in parts]:
            for s, x in d.items():
                pos[s] = pos.get(s, 0.0) + w * x
        put(k, pts, NOON, {s: x for s, x in pos.items() if x})
    mix("F", book(EV, NB, all9, .05, .1, 1, 7000, slip=.05), 1.5, [(2.8, g10, p10), (3.3, glo, plo)])
    mix("G", ([], {}), 0, [(4.2, n13, p13), (4.2, nlo, qlo)])
    mix("H", book(EV, NB, all9, .05, .1, 1, 14000, slip=.01, cost=.0008), .87, [(3.2, n13, p13), (3.2, nlo, qlo)])
    return out


# ---------- what Telegram shows ----------
def read():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {}


def when(ms_, day=False):
    d = datetime.fromtimestamp(ms_ / 1000, timezone.utc) + timedelta(hours=8)
    return f"{d.day} {d:%b}" if day else f"{d.day} {d:%b}, {d.hour % 12 or 12}{d:%p}".replace("AM", "am").replace("PM", "pm")


def text(cmd, arg=""):
    st = read(); s = st.get("snap"); err = st.get("error")
    if not s:
        return "I am still collecting prices for the first time. Please try again in about 15 minutes." + (f"\nLast problem: {err}" if err else "")
    old = (time.time() * 1000 - s["time"]) / H
    warn = f"\n\n⚠️ These numbers are {old:.0f} hours old. {err or ''}" if old > 5.5 else ""
    if cmd == "holding":
        k = arg.strip().upper()[:1]
        if k not in s["books"]:
            return "Send /holding and a letter, like:  /holding A"
        b = s["books"][k]; f = lambda up: ", ".join(f"{n} ${abs(w) * b['now']:.0f}" for n, w in b["pos"] if (w > 0) == up and abs(w) * b["now"] >= 1) or "nothing"
        return f"Account {k}: ${b['now']:,.2f} (pretend)\n\n🟢 Betting on a rise\n{f(True)}\n\n🔴 Betting on a fall\n{f(False)}\n\nCounted {when(s['time'])}, Singapore time{warn}"
    if cmd == "days":
        last = {}
        for h in st.get("hist", []):
            last[when(h["t"], True)] = h["v"]
        rows = [f"{d}:  " + "  ".join(f"{k} {v:.0f}" for k, v in x.items()) for d, x in list(last.items())[-21:]]
        return "📅 Last count of each day ($)\n" + "\n".join(rows)
    t = f"💼 Pretend accounts, $1,000 each\nCounted {when(s['time'])}, Singapore time\n"
    for k, b in s["books"].items():
        ch = b["now"] / 10 - 100
        t += f"\n{k}  ${b['now']:,.2f}  ({'+' if ch >= 0 else '−'}{abs(ch):.2f}%)\n{NAMES[k]}\nWorst fall so far {abs(b['fall']) * 100:.1f}%\n"
    return t + "\nA to D began 26 Dec 12am, E to H began 26 Dec 12pm.\nSee what one holds: /holding A\nDay by day: /accountdays" + warn


def main():
    st = read()
    try:
        s = count(); st["snap"] = s; st.pop("error", None)
        st["hist"] = ([h for h in st.get("hist", []) if h["t"] != s["time"]] + [{"t": s["time"], "v": {k: b["now"] for k, b in s["books"].items()}}])[-2500:]
        print("counted", when(s["time"]), {k: b["now"] for k, b in s["books"].items()})
    except Exception as e:
        st["error"] = f"{type(e).__name__}: {e}"[:200]; print(st["error"], file=sys.stderr)
    with open(STATE + ".tmp", "w") as f:
        json.dump(st, f)
    os.replace(STATE + ".tmp", STATE)
    return 0 if "error" not in st else 1


def loop(stop):
    """called by bot.py: counts a few minutes after each 4-hour close, in a separate low-priority process"""
    import subprocess
    while not stop.is_set():
        now = time.time() * 1000; due = int((now - 4 * 60000) // B4) * B4; s = read().get("snap")
        wait = 60
        if not s or s["time"] < due:
            try:
                r = subprocess.run(["nice", "-n", "15", sys.executable, os.path.abspath(__file__)], timeout=2400, capture_output=True)
                wait = 60 if r.returncode == 0 else 900
            except Exception:
                wait = 900
        stop.wait(wait)


if __name__ == "__main__":
    sys.exit(main())
