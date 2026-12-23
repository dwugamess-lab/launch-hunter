#!/usr/bin/env python3
"""Whale Watch: Telegram alerts and a live board for public Hyperliquid wallets.
Watches only. It holds no wallet keys and cannot trade."""
import json, logging, os, threading, time
from concurrent.futures import ThreadPoolExecutor
import requests

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "whale.json")
MIN_DEFAULT, HOUR, QUIET, FAILS = 50000, 3600, 600, 15
WALLETS = [
    ("hype", "HYPE whale", "0x082e843a431aef031264dc232693dd710aedca88"),
    ("bear", "BTC bear", "0x218a65e21eddeece7a9df38c6bbdd89f692b7da2"),
    ("dip", "BTC buyer", "0x5d2822d7cf7f3aeefa3b92826645b5838b75caca"),
    ("eth", "ETH whale", "0xeeade075ad49c18774e0aee2443633389226ec4d"),
    ("flip", "BTC flipper", "0xf17ee7727b73d356efcca6156f96e0be27de1332"),
    ("six", "Machi Big Brother", "0x020ca66c30bec2c4fe3861a94e4db4a498a35872"),
    ("bobby", "BobbyBigSize", "0x7fdafde5cfb5465924316eced2d3715494c517d1"),
    ("pension", "pension-usdt.eth", "0x0ddf9bae2af4b874b96d287a5ad42eb47138a902"),
]
ACTIONS = {
    "Open Long": "opened or added to a LONG (bets the price goes up)",
    "Open Short": "opened or added to a SHORT (bets the price goes down)",
    "Close Long": "closed some or all of a LONG", "Close Short": "closed some or all of a SHORT",
    "Long > Short": "FLIPPED from long to short", "Short > Long": "FLIPPED from short to long",
    "Buy": "bought", "Sell": "sold",
}
HELP = ("What you can send me:\n/board – show the live board\n/min 100000 – only alert on trades of $100,000 or more\n"
        "/pause – stop alerts\n/resume – start alerts again")
log = logging.getLogger("whale")


class TgError(Exception):
    def __init__(self, code, text):
        super().__init__(f"Telegram {code}: {text}")
        self.code, self.text = code, text


def money(n):
    v, s = abs(n), "-$" if n < 0 else "$"
    if v >= 999.5e6: return f"{s}{v / 1e9:.2f}B"
    if v >= 999.5e3: return f"{s}{v / 1e6:.2f}M"
    if v >= 1e3: return f"{s}{v / 1e3:.1f}K"
    return f"{s}{v:.0f}"


def price(n):
    return f"${n:,.0f}" if n >= 1000 else f"${n:.2f}" if n >= 1 else f"${n:.3g}"


def coin_name(c):
    return "spot token " + c if c.startswith("@") else c.split(":")[-1]


def ask(body):
    r = requests.post("https://api.hyperliquid.xyz/info", json=body, timeout=15)
    r.raise_for_status()
    return r.json()


def add_fills(state, fills, now):
    """Adds new fills to running totals, so an order split into many pieces counts as one trade."""
    acc = {k: dict(a) for k, a in state["acc"].items() if now - a["at"] < HOUR}
    cursor = state["cursor"]
    for f in fills:
        t, value = int(f["time"]), float(f["px"]) * float(f["sz"])
        if t <= state["cursor"] or value <= 0:
            continue
        a = acc.setdefault(f["coin"] + "|" + f["dir"], {"value": 0, "size": 0, "pnl": 0, "at": now, "liq": False})
        a["value"] += value
        a["size"] += float(f["sz"])
        a["pnl"] += float(f.get("closedPnl") or 0)
        a["at"] = now
        a["liq"] = a["liq"] or bool(f.get("liquidation"))
        cursor = max(cursor, t)
    return {"cursor": cursor, "acc": acc, "told": {k: t for k, t in state["told"].items() if now - t < QUIET}}


def due(state, minimum):
    return sorted((k for k, a in state["acc"].items() if a["value"] >= minimum and k not in state["told"]),
                  key=lambda k: -state["acc"][k]["value"])


def describe(name, state, keys):
    lines = []
    for k in keys[:8]:
        a, (coin, way) = state["acc"][k], k.split("|", 1)
        s = f"{coin_name(coin)}: {ACTIONS.get(way, way)}\n{money(a['value'])} at about {price(a['value'] / a['size'])}"
        if abs(a["pnl"]) >= 1:
            s += f"\n{'Profit' if a['pnl'] > 0 else 'Loss'} taken: {money(abs(a['pnl']))}"
        if a["liq"]:
            s += "\n⚠️ Part of this was a forced liquidation"
        lines.append(s)
    if len(keys) > 8:
        lines.append(f"…and {len(keys) - 8} more")
    return f"🐋 {name}\n\n" + "\n\n".join(lines)


def month_line(reply):
    """The trader's own 30-day result, so nobody looks like a sure winner. Empty if it cannot be read."""
    try:
        month = dict(reply)["month"]["pnlHistory"]
        pnl = float(month[-1][1])
    except (KeyError, IndexError, TypeError, ValueError):
        return ""
    return f"\n30 days: {'lost' if pnl < 0 else 'made'} {money(abs(pnl))}"


def board_row(name, reply):
    """(danger rank, text) for one trader."""
    if not isinstance(reply, dict) or not isinstance(reply.get("assetPositions"), list):
        return 1e9, f"{name}\nCould not be read this time"
    ps = [a["position"] for a in reply["assetPositions"] if float(a["position"]["szi"])]
    if not ps:
        return 1e8, f"{name}\nNo open bets"
    ps.sort(key=lambda p: -float(p["positionValue"]))
    p = ps[0]
    size, value, pnl, liq = float(p["szi"]), float(p["positionValue"]), float(p["unrealizedPnl"]), float(p.get("liquidationPx") or 0)
    now = value / abs(size)
    gap = abs(now - liq) / now * 100 if liq > 0 and now > 0 else None
    text = (f"{name}\n{'🟢 Long' if size > 0 else '🔴 Short'} {coin_name(p['coin'])} {money(value)}, "
            f"{'down' if pnl < 0 else 'up'} {money(abs(pnl))}\n")
    text += "No liquidation price" if gap is None else f"{gap:.1f}% from liquidation{' ⚠️' if gap < 5 else ''}"
    if len(ps) > 1:
        text += f"\nplus {len(ps) - 1} smaller bet{'s' if len(ps) > 2 else ''}"
    return (1e7 if gap is None else gap), text


class Bot:
    def __init__(self, token, owner, path=STATE):
        self.token, self.owner, self.path, self.lock = token, int(owner), path, threading.RLock()
        try:
            with open(path) as f:
                self.s = json.load(f)
        except (OSError, ValueError):
            self.s = {}
        for k, v in {"wallets": {}, "min": MIN_DEFAULT, "paused": False, "board": None, "fails": 0, "offset": 0}.items():
            self.s.setdefault(k, v)

    def save(self):
        with self.lock:
            with open(self.path + ".new", "w") as f:
                json.dump(self.s, f)
            os.replace(self.path + ".new", self.path)

    def tg(self, method, wait=15, **params):
        try:
            r = requests.post(f"https://api.telegram.org/bot{self.token}/{method}", json=params, timeout=wait).json()
        except (requests.RequestException, ValueError) as e:
            raise TgError(0, type(e).__name__) from None  # the full error text would show the token
        if not r.get("ok"):
            raise TgError(r.get("error_code"), r.get("description", ""))
        return r["result"]

    def say(self, text, **more):
        return self.tg("sendMessage", chat_id=self.owner, text=text, **more)

    def watch(self):
        now = time.time()
        minimum, paused = self.s["min"], self.s["paused"]

        def get(w):
            old = self.s["wallets"].get(w[0])
            if not old or paused:
                return None
            try:
                fills = ask({"type": "userFillsByTime", "user": w[2], "startTime": old["cursor"] + 1, "aggregateByTime": True})
                return fills if isinstance(fills, list) else False
            except (requests.RequestException, ValueError) as e:
                log.warning("%s: %s", w[1], type(e).__name__)
                return False

        with ThreadPoolExecutor(len(WALLETS)) as pool:
            answers = list(pool.map(get, WALLETS))
        for (wid, name, at), fills in zip(WALLETS, answers):
            if fills is None:  # first look, or paused: start from now, with no old trades
                self.s["wallets"][wid] = {"cursor": int(now * 1000), "acc": {}, "told": {}}
            elif fills is not False:
                state = self.s["wallets"][wid] = add_fills(self.s["wallets"][wid], fills, now)
                keys = due(state, minimum)
                if keys:
                    try:
                        self.say(describe(name, state, keys), reply_markup={"inline_keyboard": [[
                            {"text": "See this wallet", "url": "https://hypurrscan.io/address/" + at}]]})
                    except TgError as e:  # stays in the totals, goes out next minute
                        log.warning("alert not sent: %s", e)
                        continue
                    for k in keys:
                        del state["acc"][k]
                        state["told"][k] = now
        self.save()
        tried = [a for a in answers if a is not None]
        if not tried:
            return
        fails = self.s["fails"]
        self.s["fails"] = 0 if any(a is not False for a in tried) else fails + 1
        self.save()
        # Silence must not look like "no trades".
        if self.s["fails"] == FAILS:
            self.say("⚠️ I have had no trade data for 15 minutes, so you may miss alerts. I will keep trying.")
        elif not self.s["fails"] and fails >= FAILS:
            self.say("✅ Trade data is back. I am watching again.")

    def board_text(self):
        def row(w):
            try:
                rank, text = board_row(w[1], ask({"type": "clearinghouseState", "user": w[2]}))
                try:
                    text += month_line(ask({"type": "portfolio", "user": w[2]}))
                except (requests.RequestException, ValueError):
                    pass  # the board is still useful without it
                return rank, text
            except (requests.RequestException, ValueError, KeyError, TypeError) as e:
                log.warning("board %s: %s", w[1], type(e).__name__)
                return board_row(w[1], None)
        with ThreadPoolExecutor(len(WALLETS)) as pool:
            rows = sorted(pool.map(row, WALLETS), key=lambda r: r[0])
        clock = time.strftime("%H:%M", time.gmtime(time.time() + 8 * HOUR))
        return ("🐋 Whale board\nClosest to liquidation first\n\n" + "\n\n".join(r[1] for r in rows)
                + f"\n\nRead at {clock} Singapore time")

    def new_board(self):
        m = self.say(self.board_text(), disable_notification=True)
        self.s["board"] = m["message_id"]
        self.save()
        try:
            self.tg("pinChatMessage", chat_id=self.owner, message_id=m["message_id"], disable_notification=True)
        except TgError as e:
            log.warning("pin: %s", e)

    def refresh_board(self):
        if not self.s["board"]:
            return
        try:
            self.tg("editMessageText", chat_id=self.owner, message_id=self.s["board"], text=self.board_text())
        except TgError as e:
            if e.code != 400:
                raise
            if "not modified" not in e.text.lower():
                self.new_board()  # the old board was deleted

    def command(self, message):
        if message["chat"]["id"] != self.owner:
            return
        parts = (message.get("text") or "").split() or [""]
        cmd = parts[0].lower()
        if cmd == "/start":
            self.say(f"Whale Watch is on. I will message you when one of {len(WALLETS)} traders makes a trade of {money(self.s['min'])} "
                     f"or more.\n\n{HELP}\n\nI only watch. I cannot trade or touch any wallet.")
            self.new_board()
        elif cmd == "/board":
            self.new_board()
        elif cmd == "/min":
            try:
                n = float(parts[1].replace("$", "").replace(",", ""))
                assert 1000 <= n < 1e12
            except (IndexError, ValueError, AssertionError):
                self.say("Send an amount of 1000 or more, like this: /min 100000")
                return
            self.s["min"] = n
            self.save()
            self.say(f"Done. I will only alert on trades of {money(n)} or more.")
        elif cmd in ("/pause", "/resume"):
            self.s["paused"] = cmd == "/pause"
            self.save()
            self.say("Alerts are paused. The board still updates." if self.s["paused"] else "Alerts are on again.")
        else:
            self.say(HELP)

    def listen(self):
        while True:
            try:
                for u in self.tg("getUpdates", wait=60, offset=self.s["offset"], timeout=50, allowed_updates=["message"]):
                    self.s["offset"] = u["update_id"] + 1
                    self.save()
                    if "message" in u:
                        self.command(u["message"])
            except Exception as e:  # keep listening no matter what
                log.warning("listen: %s", e if isinstance(e, TgError) else type(e).__name__)
                time.sleep(5)

    def run(self):
        threading.Thread(target=self.listen, daemon=True).start()
        minute = 0
        while True:
            start = time.time()
            for job in [self.watch] + ([self.refresh_board] if minute % 5 == 0 else []):
                try:
                    job()
                except Exception as e:
                    log.warning("%s: %s", job.__name__, e if isinstance(e, TgError) else type(e).__name__)
            minute += 1
            time.sleep(max(5, 60 - (time.time() - start)))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    Bot(os.environ["WHALE_TOKEN"], os.environ["TELEGRAM_CHAT_ID"]).run()
