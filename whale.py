#!/usr/bin/env python3
"""Whale Watch: Telegram alerts and a live board for public Hyperliquid wallets.
A live line tells at once when one of LIVE trades; every trader is also checked each minute, so a lost line loses nothing.
Watches only. It holds no wallet keys and cannot trade."""
import json, logging, os, threading, time
from concurrent.futures import ThreadPoolExecutor
import requests
import perp
try:
    import websocket  # the live line. Without it, every trader is checked once a minute
except ImportError:
    websocket = None

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "whale.json")
MIN_DEFAULT, HOUR, QUIET, FAILS = 50000, 3600, 600, 15
REST = 7 * 24 * HOUR  # a trader with no trade for 7 days rests, and the next big trade wakes them
WALLETS = [
    ("hype", "HYPE whale", "0x082e843a431aef031264dc232693dd710aedca88"),
    ("bear", "BTC bear", "0x218a65e21eddeece7a9df38c6bbdd89f692b7da2"),
    ("dip", "BTC buyer", "0x5d2822d7cf7f3aeefa3b92826645b5838b75caca"),
    ("eth", "ETH whale", "0xeeade075ad49c18774e0aee2443633389226ec4d"),
    ("flip", "BTC flipper", "0xf17ee7727b73d356efcca6156f96e0be27de1332"),
    ("six", "Machi Big Brother", "0x020ca66c30bec2c4fe3861a94e4db4a498a35872"),
    ("bobby", "BobbyBigSize", "0x7fdafde5cfb5465924316eced2d3715494c517d1"),
    ("pension", "pension-usdt.eth", "0x0ddf9bae2af4b874b96d287a5ad42eb47138a902"),
    ("abraxas", "Abraxas Capital", "0xb83de012dba672c76a7dbbbf3e459cb59d7d6e36"),
    ("loracle", "Loracle", "0x8def9f50456c6c4e37fa5d3d57f108ed23992dae"),
    ("cbb", "CBB", "0x49e96e255ba418d08e66c35b588e2f2f3766e1d0"),
    ("wynn", "James Wynn", "0x5078c2fbea2b2ad61bc840bc023e35fce56bedb6"),
]
POLLED = ("loracle", "cbb")  # Hyperliquid allows 10 wallets on a live line, so the two quietest are checked each minute
LIVE = [w for w in WALLETS if w[0] not in POLLED]
LINK = os.path.join(HERE, "whale.link")  # written by Launch Hunter, which serves the page
ACTIONS = {
    "Open Long": "opened or added to a LONG (bets the price goes up)",
    "Open Short": "opened or added to a SHORT (bets the price goes down)",
    "Close Long": "closed some or all of a LONG", "Close Short": "closed some or all of a SHORT",
    "Long > Short": "FLIPPED from long to short", "Short > Long": "FLIPPED from short to long",
    "Buy": "bought", "Sell": "sold",
}
HELP = ("What you can send me:\n/dashboard – your private link to the full page\n/board – show the live board here\n/jupiter – the pretend-money Jupiter test\n/min 100000 – only alert on trades of $100,000 or more\n"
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
    last = max(state["last"], cursor if cursor > state["cursor"] else 0)
    return {"cursor": cursor, "last": last, "rest": state["rest"] or now - last / 1000 > REST, "acc": acc, "told": {k: t for k, t in state["told"].items() if now - t < QUIET}}


def due(state, minimum):
    return sorted((k for k, a in state["acc"].items() if a["value"] >= minimum and k not in state["told"]),
                  key=lambda k: -state["acc"][k]["value"])


def describe(name, state, keys):
    lines = ["Back after at least 7 quiet days"] if state["rest"] else []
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
    """(danger rank, text, money in longs, money in shorts) for one trader."""
    if not isinstance(reply, dict) or not isinstance(reply.get("assetPositions"), list):
        return 1e9, f"{name}\nCould not be read this time", 0, 0
    ps = [a["position"] for a in reply["assetPositions"] if float(a["position"]["szi"])]
    if not ps:
        return 1e8, f"{name}\nNo open bets", 0, 0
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
    longs, shorts = (sum(float(q["positionValue"]) for q in ps if (float(q["szi"]) > 0) == up) for up in (True, False))
    return (1e7 if gap is None else gap), text, longs, shorts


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
        self.bell, self.rung, self.heard, self.line = threading.Event(), {}, {}, False
        self.test = perp.Test(os.path.join(os.path.dirname(path), "perp.json"), self.say)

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

    def hear(self, text):
        """One message from the live line. It only rings the bell: the trades themselves are then read the usual way."""
        m = json.loads(text)
        d = m.get("data")
        if m.get("channel") != "userFills" or not isinstance(d, dict) or d.get("isSnapshot"):
            return
        w = next((w for w in LIVE if w[2] == str(d.get("user")).lower()), None)
        if not w:
            return
        with self.lock:
            value = self.heard[w[0]] = self.heard.get(w[0], 0) + sum(float(f["px"]) * float(f["sz"]) for f in d.get("fills", []))
        waiting = max((a["value"] for a in list(self.s["wallets"].get(w[0], {}).get("acc", {}).values())), default=0)
        if value + waiting >= self.s["min"]:
            self.rung.setdefault(w[0], time.time())
            self.bell.set()

    def stay_on_line(self):
        while True:
            ws = None
            try:
                ws = websocket.create_connection("wss://api.hyperliquid.xyz/ws", timeout=20)
                for w in LIVE:
                    ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "userFills", "user": w[2], "aggregateByTime": True}}))
                ping, seen = time.time(), time.time()
                while time.time() - seen < 90:  # a ping gets an answer, so 90 silent seconds mean a dead line
                    if time.time() - ping > 30:
                        ws.send('{"method":"ping"}')
                        ping = time.time()
                    try:
                        text = ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not text:
                        break
                    seen, self.line = time.time(), True
                    self.hear(text)
            except Exception as e:  # reconnect no matter what
                log.warning("live line: %s", type(e).__name__)
            self.line = False
            try:
                ws and ws.close()
            except Exception:
                pass
            time.sleep(15)

    def answer_bell(self, last):
        """Reads the traders that rang, each at most once in 15 seconds. Returns the seconds to wait before looking again."""
        now, soon = time.time(), 60
        for w in LIVE:
            if w[0] in self.rung:
                wait = max(self.rung[w[0]] + 1, last.get(w[0], 0) + 15) - now
                if wait <= 0:
                    del self.rung[w[0]]
                    last[w[0]] = now
                    self.watch([w])
                else:
                    soon = min(soon, wait)
        return soon

    def watch(self, wallets=WALLETS):
        now = time.time()
        with self.lock:
            for w in wallets:
                self.heard.pop(w[0], None)
        minimum, paused = self.s["min"], self.s["paused"]

        def get(w):
            old = self.s["wallets"].get(w[0])
            start = old["cursor"] + 1 if old else int((now - REST) * 1000)  # the first look asks who traded in the last 7 days
            try:
                fills = ask({"type": "userFillsByTime", "user": w[2], "startTime": start, "aggregateByTime": True})
                return fills if isinstance(fills, list) else False
            except (requests.RequestException, ValueError) as e:
                log.warning("%s: %s", w[1], type(e).__name__)
                return False

        with ThreadPoolExecutor(len(wallets)) as pool:
            answers = list(pool.map(get, wallets))
        for (wid, name, at), fills in zip(wallets, answers):
            if fills is False:
                continue
            old = self.s["wallets"].get(wid)
            if not old:  # start from now: old trades only tell whether this trader is resting
                last = max((int(f["time"]) for f in fills), default=0)
                self.s["wallets"][wid] = {"cursor": int(now * 1000), "last": last, "rest": not last, "acc": {}, "told": {}}
            else:
                state = self.s["wallets"][wid] = add_fills(old, fills, now)
                if paused:
                    state["acc"] = {}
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
                    state["rest"] = False
        self.save()
        if wallets is not WALLETS:
            return
        fails = self.s["fails"]
        self.s["fails"] = 0 if any(a is not False for a in answers) else fails + 1
        self.save()
        # Silence must not look like "no trades".
        if self.s["fails"] == FAILS:
            self.say("⚠️ I have had no trade data for 15 minutes, so you may miss alerts. I will keep trying.")
        elif not self.s["fails"] and fails >= FAILS:
            self.say("✅ Trade data is back. I am watching again.")

    def board_text(self):
        def row(w):
            try:
                rank, text, longs, shorts = board_row(w[1], ask({"type": "clearinghouseState", "user": w[2]}))
                if rank == 1e8 and self.s["wallets"].get(w[0], {}).get("rest"):
                    return None, w[1], 0, 0  # resting, and nothing open. A quiet trader with an open bet stays on the board
                try:
                    text += month_line(ask({"type": "portfolio", "user": w[2]}))
                except (requests.RequestException, ValueError):
                    pass  # the board is still useful without it
                return rank, text, longs, shorts
            except (requests.RequestException, ValueError, KeyError, TypeError) as e:
                log.warning("board %s: %s", w[1], type(e).__name__)
                return board_row(w[1], None)
        with ThreadPoolExecutor(len(WALLETS)) as pool:
            found = list(pool.map(row, WALLETS))
        rows, resting = sorted((r for r in found if r[0] is not None), key=lambda r: r[0]), [r[1] for r in found if r[0] is None]
        clock = time.strftime("%H:%M", time.gmtime(time.time() + 8 * HOUR))
        return ("🐋 Whale board\n" + f"Longs {money(sum(r[2] for r in rows))} · Shorts {money(sum(r[3] for r in rows))}\n"
                + "Closest to liquidation first\n\n" + "\n\n".join(r[1] for r in rows)
                + (f"\n\n💤 Resting, no trade for 7 days: {', '.join(resting)}" if resting else "")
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
                     f"or more.\n\n{HELP}\n\nI only watch. I cannot trade or touch any wallet. The Jupiter test uses pretend money.")
            self.new_board()
        elif cmd == "/board":
            self.new_board()
        elif cmd == "/dashboard":
            try:
                with open(LINK) as f:
                    self.say("Your Whale Watch page. Keep this link private:\n" + f.read().strip())
            except OSError:
                self.say("The page is not ready yet. Send /dashboard to your Launch Hunter bot instead.")
        elif cmd == "/jupiter":
            self.say(self.test.text())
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
        if websocket:
            threading.Thread(target=self.stay_on_line, daemon=True).start()
        else:
            log.warning("no live line: python3-websocket is not installed")
        minute, last = 0, {}
        while True:
            start = time.time()
            for job in [self.watch, self.test.tick] + ([self.refresh_board] if minute % 5 == 0 else []):
                try:
                    job()
                except Exception as e:
                    log.warning("%s: %s", job.__name__, e if isinstance(e, TgError) else type(e).__name__)
            minute += 1
            soon = 5
            while time.time() - start < 60:
                self.bell.wait(max(0.2, min(soon, 60 - (time.time() - start))))
                self.bell.clear()
                try:
                    soon = self.answer_bell(last)
                except Exception as e:
                    soon = 5
                    log.warning("bell: %s", e if isinstance(e, TgError) else type(e).__name__)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    Bot(os.environ["WHALE_TOKEN"], os.environ["TELEGRAM_CHAT_ID"]).run()
