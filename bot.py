"""
Launch Hunter - PRETEND-MONEY (paper trading) bot.

What it does, in plain words:
  1. Every minute it looks for brand-new coins on Solana, Base and TON.
  2. Each new coin goes through safety checks. Any red flag = skip.
  3. If a coin passes, it "buys" $5 with PRETEND money (no wallet, no real money).
  4. It watches every coin it holds. Price 3x or more -> "sells".
     Money pulled out of the pool (rug pull) -> marked as lost ($0).
  5. Every day it sends a Telegram report, split by blockchain, plus a total.
     Telegram commands: /status  /open  /report  /help

This file never touches a wallet, a private key or a seed phrase.
"""

import json
import random
import re
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import requests
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

try:
    from zoneinfo import ZoneInfo
except ImportError:  # very old Python
    ZoneInfo = None


# ---------------------------------------------------------------- settings --

def load_env(path=".env"):
    """Read KEY=VALUE lines from .env into the environment (no extra library)."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))


def env(name, default, cast=str):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return cast(raw)
    except ValueError:
        return default


TELEGRAM_TOKEN = env("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = env("TELEGRAM_CHAT_ID", "")
CHAINS = [c.strip() for c in env("CHAINS", "solana,bsc,base,polygon,ton").split(",") if c.strip()]
BUY_USD = env("BUY_USD", 5.0, float)
TAKE_PROFIT_X = env("TAKE_PROFIT_X", 3.0, float)
MIN_LIQUIDITY_USD = env("MIN_LIQUIDITY_USD", 1000.0, float)
MAX_PAIR_AGE_MIN = env("MAX_PAIR_AGE_MIN", 120.0, float)
MIN_SELLS_1H = env("MIN_SELLS_1H", 5, int)          # proof people CAN sell
MAX_TOP_HOLDER_PCT = env("MAX_TOP_HOLDER_PCT", 20.0, float)
MIN_LP_LOCKED_PCT = env("MIN_LP_LOCKED_PCT", 80.0, float)
MAX_TAX_PCT = env("MAX_TAX_PCT", 10.0, float)
RUG_LIQUIDITY_USD = env("RUG_LIQUIDITY_USD", 500.0, float)
RUG_DROP_X = env("RUG_DROP_X", 0.05, float)          # price fell to 5% of entry = treat as dead
SLIPPAGE_PCT = env("SLIPPAGE_PCT", 2.0, float)
MAX_BUYS_PER_HOUR = env("MAX_BUYS_PER_HOUR", 5, int)  # per chain
MAX_OPEN_PER_CHAIN = env("MAX_OPEN_PER_CHAIN", 100, int)
LADDER_ON = env("LADDER", "1") == "1"              # big-pool rule on/off
BIG_POOL_USD = env("BIG_POOL_USD", 10000.0, float)  # pools this big use the ladder rule
BIG_BUY_USD = env("BIG_BUY_USD", 20.0, float)
LADDER_STEPS = [2.1, 3.1, 4.1, 5.1, 6.1, 7.1, 8.1, 9.1, 10.0]   # 50% at 2.1x, 25% of rest each +1x, all at 10x
SMALL_STEPS = [2.1, 3.0]                            # small pools: 50% at 2.1x, the rest at 3x
STOP_LOSS_X = env("STOP_LOSS_X", 0.75, float)       # all coins: sell the rest if price falls this far
START_WALLET_USD = env("START_WALLET_USD", 500.0, float)   # pretend money per chain
DASHBOARD_PORT = env("DASHBOARD_PORT", 8080, int)
DASHBOARD_KEY = env("DASHBOARD_KEY", "")
PUBLIC_URL = env("PUBLIC_URL", "")                         # e.g. http://123.45.67.89:8080
POLL_SECONDS = env("POLL_SECONDS", 20, int)
REPORT_HOUR = env("REPORT_HOUR", 9, int)
TIMEZONE = env("TIMEZONE", "Asia/Singapore")
DB_PATH = env("DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "paper.db"))

# Network fee per trade side, in US$ (rough, change in .env if fees move).
FEE_USD = {
    "solana": env("FEE_USD_SOLANA", 0.02, float),
    "base": env("FEE_USD_BASE", 0.05, float),
    "bsc": env("FEE_USD_BSC", 0.05, float),
    "polygon": env("FEE_USD_POLYGON", 0.03, float),
    "ton": env("FEE_USD_TON", 0.25, float),
}
CHAIN_NAMES = {"solana": "Solana", "bsc": "BNB", "base": "Base", "polygon": "Polygon", "ton": "TON",
               "surv_a": "Solana A", "surv_b": "Solana B", "surv_r": "Solana Random"}
# Survivor test (agreed by the 8-AI sparring, 20 Dec 2026): two pretend accounts that trade the
# SAME Solana coins. They are stored as two "chains" so every report and dashboard just works.
# The yardstick is 200 simulated random runs (see random_picks), kept in their own small file.
SURV_CHAINS = ["surv_a", "surv_b"]
SURV_TIERS = ("survA", "survB", "survR")      # survR / surv_r: the single Random account of 20-22 Dec, retired
API_CHAIN = {"surv_a": "solana", "surv_b": "solana", "surv_r": "solana"}   # which real blockchain an account trades on
FEE_USD["surv_a"] = FEE_USD["surv_b"] = FEE_USD["surv_r"] = FEE_USD["solana"]


def api_chain(c):
    return API_CHAIN.get(c, c)
GOPLUS_CHAIN_ID = {"base": "8453", "bsc": "56", "polygon": "137"}
EVM_CHAINS = set(GOPLUS_CHAIN_ID)

DEX = "https://api.dexscreener.com"
RUGCHECK = "https://api.rugcheck.xyz"
GOPLUS = "https://api.gopluslabs.io"
TONAPI = "https://tonapi.io"
GECKO = "https://api.geckoterminal.com/api/v2"
GECKO_NET = {"solana": "solana", "base": "base", "bsc": "bsc", "polygon": "polygon_pos", "ton": "ton"}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("launchbot")


def tz():
    if ZoneInfo:
        try:
            return ZoneInfo(TIMEZONE)
        except Exception:
            pass
    return timezone(timedelta(hours=8))


def now_ts():
    return time.time()


# ------------------------------------------------------------------- http --

class _Sessions(threading.local):
    """One web connection per thread: price watching and coin searching run at the same time."""
    def __init__(self):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "launch-hunter-paper/1.0"

    def get(self, *a, **k):
        return self.s.get(*a, **k)


_session = _Sessions()


def get_json(url, params=None, tries=3):
    """GET a URL and return JSON, or None. Waits and retries on rate limits."""
    for attempt in range(tries):
        try:
            r = _session.get(url, params=params, timeout=20)
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code >= 400:
                log.debug("HTTP %s for %s", r.status_code, url)
                return None
            return r.json()
        except (requests.RequestException, ValueError) as e:
            log.debug("request failed %s: %s", url, e)
            time.sleep(2 * (attempt + 1))
    return None


def fnum(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def same_addr(chain, a, b):
    if not a or not b:
        return False
    return a.lower() == b.lower() if chain in EVM_CHAINS else a == b


# --------------------------------------------------------------- database --

class DB:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS seen(
                chain TEXT, token TEXT, symbol TEXT, first_seen REAL,
                decision TEXT, reason TEXT, PRIMARY KEY(chain, token));
            CREATE TABLE IF NOT EXISTS positions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chain TEXT, token TEXT, symbol TEXT, pair TEXT,
                opened_at REAL, entry_price REAL, amount REAL, cost_usd REAL,
                sell_tax REAL, status TEXT, peak_x REAL DEFAULT 1,
                last_price REAL, closed_at REAL, exit_price REAL,
                proceeds_usd REAL, note TEXT);
            CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS history(t REAL, chain TEXT, cash REAL, worth REAL);
            CREATE TABLE IF NOT EXISTS fills(t REAL, pos_id INTEGER, chain TEXT, symbol TEXT,
                frac REAL, usd REAL, x REAL, note TEXT);
            CREATE TABLE IF NOT EXISTS candidates(t REAL, token TEXT, symbol TEXT, age_h REAL,
                liq REAL, vol24 REAL, h6 REAL, h24 REAL, rank REAL, reason TEXT);
            CREATE TABLE IF NOT EXISTS qualified(token TEXT PRIMARY KEY, t REAL);
            """
        )
        for col in ("tier TEXT DEFAULT 'basic'", "sold_frac REAL DEFAULT 0",
                    "realized REAL DEFAULT 0", "next_x REAL", "impact REAL DEFAULT 0",
                    "low_x REAL", "after_peak REAL", "watch_until REAL",
                    "shadow TEXT", "shadow_flag INTEGER", "min_x REAL"):
            try:
                self.conn.execute("ALTER TABLE positions ADD COLUMN " + col)
            except sqlite3.OperationalError:
                pass  # column already there
        try:
            self.conn.execute("ALTER TABLE seen ADD COLUMN name TEXT")
        except sqlite3.OperationalError:
            pass
        self.conn.commit()

    def q(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def x(self, sql, args=()):
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def get(self, k, default=None):
        rows = self.q("SELECT v FROM kv WHERE k=?", (k,))
        return rows[0]["v"] if rows else default

    def put(self, k, v):
        self.x("INSERT OR REPLACE INTO kv(k, v) VALUES(?, ?)", (k, str(v)))


# -------------------------------------------------------------- discovery --

class _LowerSet(set):
    """EVM addresses (Base, BNB, Polygon) ignore capital letters, so store them lowercase."""
    def add(self, x):
        super().add(x.lower())


def discover(chains):
    """Return {chain: set(token addresses)} of recently listed coins."""
    found = {c: _LowerSet() if c in EVM_CHAINS else set() for c in chains}
    for path in ("/token-profiles/latest/v1", "/token-boosts/latest/v1"):
        data = get_json(DEX + path) or []
        if isinstance(data, dict):
            data = [data]
        for item in data:
            c = item.get("chainId")
            addr = item.get("tokenAddress")
            if c in found and addr:
                found[c].add(addr)
    for c in found:  # GeckoTerminal: brand-new pools on each chain
        data = get_json(f"{GECKO}/networks/{GECKO_NET.get(c, c)}/new_pools", tries=2) or {}
        for pool in (data.get("data") or []) if isinstance(data, dict) else []:
            rel = pool.get("relationships") or {}
            for side in ("base_token", "quote_token"):
                tid = ((rel.get(side) or {}).get("data") or {}).get("id", "")
                net = GECKO_NET.get(c, c) + "_"
                if tid.startswith(net):
                    found[c].add(tid[len(net):])
        time.sleep(2.2)
    if "solana" in found:
        data = get_json(RUGCHECK + "/v1/stats/new_tokens") or []
        if isinstance(data, list):
            for item in data[:100]:
                if isinstance(item, dict):
                    addr = item.get("mint") or item.get("address") or item.get("tokenAddress")
                    if addr:
                        found["solana"].add(addr)
    return found


def best_pairs(chain, tokens, failed=None):
    """DexScreener: biggest-liquidity pool for each token. {token: pair_dict}
    failed: a set that collects tokens we could NOT ask about (site down). That is not the same as
    a coin whose pool is gone, and must never be treated as a rug."""
    chain = api_chain(chain)
    out = {}
    tokens = list(tokens)
    for i in range(0, len(tokens), 30):
        batch = tokens[i:i + 30]
        data = get_json(f"{DEX}/tokens/v1/{chain}/{','.join(batch)}")
        if data is None:
            if failed is not None:
                failed.update(batch)
            continue
        if isinstance(data, dict):
            data = data.get("pairs") or []
        for p in data:
            base = (p.get("baseToken") or {}).get("address")
            for t in batch:
                if same_addr(chain, base, t):
                    liq = fnum((p.get("liquidity") or {}).get("usd"))
                    if t not in out or liq > fnum((out[t].get("liquidity") or {}).get("usd")):
                        out[t] = p
        time.sleep(0.3)
    return out


# ---------------------------------------------------------- safety checks --

def market_checks(pair):
    """Checks every chain gets, using DexScreener numbers. Returns reason or None."""
    liq = fnum((pair.get("liquidity") or {}).get("usd"))
    if liq < MIN_LIQUIDITY_USD:
        return f"pool too small (${liq:,.0f})"
    created = pair.get("pairCreatedAt")
    if not created:
        return "no launch time"
    age_min = (now_ts() * 1000 - fnum(created)) / 60000
    if age_min > MAX_PAIR_AGE_MIN:
        return "too old (not a fresh launch)"
    if fnum(pair.get("priceUsd")) <= 0:
        return "no price"
    h1 = (pair.get("txns") or {}).get("h1") or {}
    if fnum(h1.get("sells")) < MIN_SELLS_1H:
        return "too few sells (may be unsellable)"
    return None


# ------------------------------------------------- watch-only holder check --
# Idea from the 8-AI sparring (Dec 2026): skip coins where a few wallets, the creator,
# or a group of linked wallets (bundles/insiders) hold too much. WATCH-ONLY: it never
# changes a trade; it only records what it WOULD have said, so /shadow can compare.
SHADOW_TOP10_PCT = 30.0     # top 10 real holders (pools, lockers and burn wallets left out)
SHADOW_CREATOR_PCT = 5.0    # creator still holds this much or more
SHADOW_INSIDER_PCT = 10.0   # linked wallets (bundles / insider networks) hold this much or more
SHADOW = {}                 # token -> result, filled by check_solana, used by buy()
BURN_OWNERS = {"1nc1nerator11111111111111111111111111111111", "11111111111111111111111111111111"}


def holder_check(full):
    """Numbers + flags from a RugCheck full report. Returns a dict (watch-only)."""
    tok = full.get("token") or {}
    supply = fnum(tok.get("supply"))
    known = full.get("knownAccounts") or {}
    skip_owners = set(BURN_OWNERS)
    for addr, info in known.items():
        if (info or {}).get("type") not in ("CREATOR", None, ""):
            skip_owners.add(addr)        # AMM pools, lockers, etc. are not real holders
    for m in full.get("markets") or []:
        skip_owners.add(m.get("pubkey"))
    real = [h for h in (full.get("topHolders") or []) if h.get("owner") not in skip_owners
            and h.get("address") not in skip_owners]
    top10 = sum(fnum(h.get("pct")) for h in real[:10])
    creator = fnum(full.get("creatorBalance")) / supply * 100 if supply else 0.0
    insider = sum(fnum(n.get("currentHolding")) for n in (full.get("insiderNetworks") or []))
    insider = insider / supply * 100 if supply else 0.0
    flags = []
    if top10 >= SHADOW_TOP10_PCT:
        flags.append(f"top 10 hold {top10:.0f}%")
    if creator >= SHADOW_CREATOR_PCT:
        flags.append(f"creator holds {creator:.0f}%")
    if insider >= SHADOW_INSIDER_PCT:
        flags.append(f"linked wallets hold {insider:.0f}%")
    return {"top10": round(top10, 1), "creator": round(creator, 1), "insider": round(insider, 1),
            "linked": int(fnum(full.get("graphInsidersDetected"))), "flags": flags}


def check_solana(token):
    """RugCheck. Returns (reason_or_None, sell_tax)."""
    s = get_json(f"{RUGCHECK}/v1/tokens/{token}/report/summary")
    if not isinstance(s, dict):
        return "safety data unavailable", 0
    for r in s.get("risks") or []:
        name = (r.get("name") or "").lower()
        level = (r.get("level") or "").lower()
        if level == "danger":
            return f"danger: {r.get('name')}", 0
        if "mint authority" in name or "freeze authority" in name:
            return r.get("name"), 0
        if ("top" in name and "holder" in name) or "single holder" in name:
            return r.get("name"), 0
    lp = s.get("lpLockedPct")
    if lp is not None and fnum(lp) < MIN_LP_LOCKED_PCT:
        return f"pool money not locked ({fnum(lp):.0f}%)", 0
    full = get_json(f"{RUGCHECK}/v1/tokens/{token}/report")
    if isinstance(full, dict):
        if full.get("rugged"):
            return "already rugged", 0
        if full.get("mintAuthority"):
            return "creator can print more coins", 0
        if full.get("freezeAuthority"):
            return "creator can freeze wallets", 0
        try:
            SHADOW[token] = holder_check(full)
        except Exception as e:
            log.warning("holder_check: %s", type(e).__name__)
        # (big-holder risk is already flagged in the summary's risk list,
        #  which knows to ignore the trading pool's own wallet)
    else:
        return "safety data unavailable", 0
    return None, 0


def check_solana_goplus(token):
    """Second opinion for Solana from GoPlus. Returns reason or None."""
    data = get_json(f"{GOPLUS}/api/v1/solana/token_security", {"contract_addresses": token}, tries=2)
    info = ((data or {}).get("result") or {}).get(token)
    if not isinstance(info, dict):
        return None  # no second opinion available; RugCheck already passed it
    traps = {"mintable": "creator can print more coins", "freezable": "creator can freeze wallets",
             "closable": "creator can close accounts", "balance_mutable_authority": "creator can change balances"}
    for key, why in traps.items():
        if str((info.get(key) or {}).get("status", "0")) == "1":
            return f"GoPlus: {why}"
    if str(info.get("non_transferable", "0")) == "1":
        return "GoPlus: coin can't be moved"
    if info.get("transfer_hook"):
        return "GoPlus: hidden transfer code"
    fee = info.get("transfer_fee") or {}
    if fee and fnum((fee.get("current_fee_rate") or fee.get("fee_rate") or 0)) * 100 > MAX_TAX_PCT:
        return "GoPlus: transfer tax too high"
    return None


def check_honeypot_is(token, chain_id):
    """Second opinion for Base: honeypot.is pretends to buy AND sell. Returns reason or None."""
    data = get_json("https://api.honeypot.is/v2/IsHoneypot",
                    {"address": token, "chainID": chain_id}, tries=2)
    if not isinstance(data, dict):
        return None  # site not reachable; GoPlus already passed it
    hp = data.get("honeypotResult") or {}
    if hp.get("isHoneypot"):
        return "honeypot.is: can't sell (" + str(hp.get("honeypotReason") or "trap") + ")"
    sim = data.get("simulationResult") or {}
    if data.get("simulationSuccess") is False:
        return "honeypot.is: test sell failed"
    if fnum(sim.get("sellTax")) > MAX_TAX_PCT or fnum(sim.get("buyTax")) > MAX_TAX_PCT:
        return f"honeypot.is: tax too high (buy {fnum(sim.get('buyTax')):.0f}%, sell {fnum(sim.get('sellTax')):.0f}%)"
    return None


def check_evm(chain, token):
    """GoPlus for Base. Returns (reason_or_None, sell_tax_fraction)."""
    data = get_json(f"{GOPLUS}/api/v1/token_security/{GOPLUS_CHAIN_ID[chain]}",
                    {"contract_addresses": token})
    res = ((data or {}).get("result") or {})
    info = res.get(token.lower()) or res.get(token)
    if not isinstance(info, dict) or not info:
        return "safety data unavailable", 0
    flags = {
        "is_honeypot": "honeypot (can't sell)",
        "cannot_sell_all": "can't sell everything",
        "hidden_owner": "hidden owner",
        "owner_change_balance": "owner can change balances",
        "selfdestruct": "contract can self-destruct",
        "transfer_pausable": "trading can be paused",
        "slippage_modifiable": "owner can change tax",
        "is_mintable": "creator can print more coins",
        "is_blacklisted": "has a blacklist",
        "can_take_back_ownership": "owner can take control back",
        "trading_cooldown": "trading cooldown trap",
    }
    for key, why in flags.items():
        if str(info.get(key, "0")) == "1":
            return why, 0
    if str(info.get("is_open_source", "0")) != "1":
        return "code not public", 0
    buy_tax = fnum(info.get("buy_tax"))
    sell_tax = fnum(info.get("sell_tax"))
    if info.get("sell_tax") in (None, ""):
        # GoPlus doesn't know the tax yet: honeypot.is MUST do a test sell, or we skip
        sim = get_json("https://api.honeypot.is/v2/IsHoneypot",
                       {"address": token, "chainID": GOPLUS_CHAIN_ID[chain]}, tries=2)
        if not isinstance(sim, dict) or not sim.get("simulationSuccess"):
            return "tax unknown and test sell not possible", 0
        sell_tax = fnum((sim.get("simulationResult") or {}).get("sellTax")) / 100
        buy_tax = fnum((sim.get("simulationResult") or {}).get("buyTax")) / 100
    if buy_tax * 100 > MAX_TAX_PCT or sell_tax * 100 > MAX_TAX_PCT:
        return f"tax too high (buy {buy_tax:.0%}, sell {sell_tax:.0%})", 0
    lp_holders = info.get("lp_holders") or []
    if lp_holders:
        locked = sum(fnum(h.get("percent")) for h in lp_holders
                     if str(h.get("is_locked")) == "1"
                     or (h.get("address") or "").lower().startswith("0x000000000000000000000000000000000000dead")
                     or (h.get("address") or "") == "0x0000000000000000000000000000000000000000")
        if locked * 100 < MIN_LP_LOCKED_PCT:
            return f"pool money not locked ({locked:.0%})", 0
    else:
        return "pool lock unknown", 0
    for h in (info.get("holders") or [])[:5]:
        if str(h.get("is_contract")) == "1" or str(h.get("is_locked")) == "1":
            continue
        if fnum(h.get("percent")) * 100 > MAX_TOP_HOLDER_PCT:
            return f"one wallet holds {fnum(h.get('percent')):.0%}", 0
        break
    return None, sell_tax


def check_ton(token, pair):
    """tonapi.io for TON jettons. Returns (reason_or_None, sell_tax)."""
    info = get_json(f"{TONAPI}/v2/jettons/{token}")
    if not isinstance(info, dict) or not info:
        return "safety data unavailable", 0
    if str(info.get("verification", "")).lower() == "blacklist":
        return "on TON scam blacklist", 0
    if info.get("mintable") and info.get("admin"):
        return "creator can print more coins", 0
    supply = fnum(info.get("total_supply"))
    hold = get_json(f"{TONAPI}/v2/jettons/{token}/holders", {"limit": 10})
    addrs = (hold or {}).get("addresses") if isinstance(hold, dict) else None
    if not addrs or supply <= 0:
        return "holder data unavailable", 0
    pool = (pair.get("pairAddress") or "")
    parsed = get_json(f"{TONAPI}/v2/address/{pool}/parse") if pool else None
    pool_raw = (parsed or {}).get("raw_form", "") if isinstance(parsed, dict) else ""
    for h in addrs:
        owner = ((h.get("owner") or {}).get("address") or "")
        if pool_raw and owner == pool_raw:
            continue
        name = ((h.get("owner") or {}).get("name") or "").lower()
        # skip the trading pool itself and known DEX/lock contracts
        if (pool and owner and (owner == pool or owner.endswith(pool[-20:]))) or \
           any(w in name for w in ("ston", "dedust", "pool", "vault", "lock", "burn")):
            continue
        pct = fnum(h.get("balance")) / supply * 100
        if pct > MAX_TOP_HOLDER_PCT:
            return f"one wallet holds {pct:.0f}%", 0
        break
    return None, 0


def safety_check(chain, token, pair):
    reason = market_checks(pair)
    if reason:
        return reason, 0
    if chain == "solana":
        reason, tax = check_solana(token)
        if reason is None:
            reason = check_solana_goplus(token)
        return reason, tax
    if chain in GOPLUS_CHAIN_ID:
        reason, tax = check_evm(chain, token)
        if reason is None:
            reason = check_honeypot_is(token, GOPLUS_CHAIN_ID[chain])
        return reason, tax
    if chain == "ton":
        return check_ton(token, pair)
    return "chain not supported", 0


# ------------------------------------------------------------ paper trades --

GONE_CHECKS, GONE_MIN = 10, 30      # pool missing for 10 checks AND 30 minutes = gone
RUG_CONFIRM = 3                     # an empty pool must show 3 readings in a row


def refresh(traders, notify):
    """Fetch each held coin's price once and give the SAME price to every account.
    Returns (coins asked about, coins the price site didn't answer for)."""
    want = {}
    for t in traders:
        for p in t.open_positions():
            want.setdefault(api_chain(p["chain"]), set()).add(p["token"])
    prices, asked, failed = {}, set(), set()
    for chain, tokens in want.items():
        bad = set()
        got = best_pairs(chain, tokens, bad)
        prices.update({(chain, k): v for k, v in got.items()})
        asked.update((chain, k) for k in tokens)
        failed.update((chain, k) for k in bad)
    for i, t in enumerate(traders):
        with t.lock:
            t.apply_prices(prices, asked, failed, notify if i == 0 else (lambda m: None))
    return len(asked), len(failed)


class Health:
    """Telegram alert when a data source stays down, and again when it is back."""
    AFTER = 600

    def __init__(self):
        self.since, self.told = {}, set()

    def note(self, what, ok, notify):
        if ok:
            self.since.pop(what, None)
            if what in self.told:
                self.told.discard(what)
                notify(f"✅ {what}: working again.")
            return
        first = self.since.setdefault(what, now_ts())
        if what not in self.told and now_ts() - first >= self.AFTER:
            self.told.add(what)
            notify(f"⚠️ {what}: no answer for over 10 minutes. Nothing is counted as a rug because of this; "
                   "the bot keeps trying and will tell you when it is back.")


HEALTH = Health()


class PaperTrader:
    def __init__(self, db):
        self.db = db
        self.quiet = False
        self.lock = threading.RLock()   # buying, selling and resetting never overlap
        self.gone, self.low = {}, {}    # coins whose pool can't be seen / looks empty, and for how long

    def buys_last_hour(self, chain):
        return self.db.q("SELECT COUNT(*) n FROM positions WHERE chain=? AND opened_at>?",
                         (chain, now_ts() - 3600))[0]["n"]

    def open_count(self, chain):
        return self.db.q("SELECT COUNT(*) n FROM positions WHERE chain=? AND status='open'",
                         (chain,))[0]["n"]

    def cash(self, chain):
        r = self.db.q("SELECT COALESCE(SUM(cost_usd),0) spent, COALESCE(SUM(CASE WHEN status='open'"
                      " THEN COALESCE(realized,0) ELSE COALESCE(proceeds_usd,0) END),0) back"
                      " FROM positions WHERE chain=?", (chain,))[0]
        return START_WALLET_USD - r["spent"] + r["back"]

    @staticmethod
    def is_big(pair):
        return LADDER_ON and fnum((pair.get("liquidity") or {}).get("usd")) >= BIG_POOL_USD

    def buy(self, chain, token, pair, sell_tax, cost=None, tier=None):
        price = fnum(pair.get("priceUsd"))
        fee = FEE_USD.get(chain, 0.1)
        big = self.is_big(pair) and tier is None
        if cost is None:
            cost = BIG_BUY_USD if big else BUY_USD
        # price impact: in a small pool our own buy pushes the price up (and our sell pushes it down)
        liq = fnum((pair.get("liquidity") or {}).get("usd"))
        impact = min(0.5, cost / (liq / 2)) if liq > 0 else 0.5
        fill = price * (1 + SLIPPAGE_PCT / 100) * (1 + impact)   # we pay more than screen price
        amount = max(cost - fee, 0) / fill
        sym = (pair.get("baseToken") or {}).get("symbol") or "?"
        self.db.x(
            "INSERT INTO positions(chain, token, symbol, pair, opened_at, entry_price, amount,"
            " cost_usd, sell_tax, status, last_price, tier, sold_frac, realized, next_x, impact)"
            " VALUES(?,?,?,?,?,?,?,?,?, 'open', ?, ?, 0, 0, ?, ?)",
            (chain, token, sym, pair.get("pairAddress"), now_ts(), fill, amount, cost,
             sell_tax, price, tier or ("ladder" if big else "basic"), LADDER_STEPS[0] if big else None, impact))
        sh = SHADOW.pop(token, None)
        if sh is not None:
            self.db.x("UPDATE positions SET shadow=?, shadow_flag=? WHERE id=(SELECT MAX(id) FROM positions WHERE token=? AND chain=?)",
                      (json.dumps(sh), 1 if sh["flags"] else 0, token, chain))
        if len(SHADOW) > 500:
            SHADOW.clear()
        self.quiet or log.info("PAPER BUY %s %s at $%.10g ($%.0f, %s)", chain, sym, fill, cost, "ladder" if big else "basic")
        return sym, cost, big

    def value_now(self, pos, price, frac=None):
        """What selling `frac` of the ORIGINAL amount (default: all that is left) brings, after costs."""
        if frac is None:
            frac = 1 - (pos["sold_frac"] or 0)
        fee = FEE_USD.get(pos["chain"], 0.1)
        gross = (pos["amount"] * frac * price * (1 - SLIPPAGE_PCT / 100) * (1 - (pos["sell_tax"] or 0))
                 * (1 - (pos["impact"] or 0)))
        return max(gross - fee, 0.0)

    def update(self, notify):
        """Check every open position: sell steps, stop-loss, rugs."""
        return refresh([self], notify)

    def open_positions(self):
        return self.db.q("SELECT * FROM positions WHERE status='open'")

    def apply_prices(self, prices, asked, failed, notify):
        """prices / asked / failed use (real chain, token). Only coins we asked about are touched."""
        for p in self.open_positions():
            key = (api_chain(p["chain"]), p["token"])
            if key not in asked or key in failed:
                continue                      # price site didn't answer: we know nothing, so change nothing
            try:
                self.apply_one(p, prices.get(key), notify)
            except Exception as e:            # one odd coin must not stop the others
                log.warning("price check %s: %s", p["symbol"], type(e).__name__)

    def apply_one(self, p, pair, notify):
        pid, realized = p["id"], p["realized"] or 0
        price = fnum((pair or {}).get("priceUsd"))
        raw_liq = ((pair or {}).get("liquidity") or {}).get("usd")
        if pair is None or price <= 0 or raw_liq is None:
            first, n = self.gone.get(pid, (now_ts(), 0))
            self.gone[pid] = (first, n + 1)
            if n + 1 >= GONE_CHECKS and now_ts() - first >= GONE_MIN * 60:
                self.close(p, 0, realized, "rugged", "pool disappeared", notify)   # keep what was already sold
            return
        self.gone.pop(pid, None)
        liq = fnum(raw_liq)
        x = price / p["entry_price"] if p["entry_price"] else 0
        surv = p["tier"] in SURV_TIERS
        rug_liq = SURV_RUG_LIQ_USD if surv else min(RUG_LIQUIDITY_USD, MIN_LIQUIDITY_USD * 0.5)
        if liq < rug_liq or x <= RUG_DROP_X:
            self.low[pid] = self.low.get(pid, 0) + 1
            if self.low[pid] >= RUG_CONFIRM:   # one strange reading is not a rug
                self.close(p, price, realized, "rugged", f"pool ${liq:,.0f}, {x:.2f}x", notify)
            return
        self.low.pop(pid, None)
        # low_x = lowest point BEFORE the coin first reached the first sell step (e.g. 2.1x)
        self.db.x("UPDATE positions SET last_price=?, peak_x=MAX(peak_x, ?),"
                  " low_x=CASE WHEN COALESCE(peak_x,1) < ? THEN MIN(COALESCE(low_x,1), ?) ELSE low_x END,"
                  " min_x=MIN(COALESCE(min_x,1), ?) WHERE id=?", (price, x, SMALL_STEPS[0], x, x, pid))
        if surv:
            self.survivor_exit(p, price, x, notify)
        else:
            self.ladder(p, price, x, notify)

    def watch_stopped(self):
        """Keep watching coins sold by the stop-loss for 24 hours: did they come back?"""
        rows = self.db.q("SELECT * FROM positions WHERE watch_until>?", (now_ts(),))
        by_chain = {}
        for p in rows:
            by_chain.setdefault(p["chain"], []).append(p)
        for chain, poss in by_chain.items():
            try:
                pairs = best_pairs(chain, {p["token"] for p in poss})
            except Exception as e:
                log.warning("watch_stopped: %s", type(e).__name__)
                continue
            for p in poss:
                pair = pairs.get(p["token"])
                if not pair or not p["entry_price"]:
                    continue
                x = fnum(pair.get("priceUsd")) / p["entry_price"]
                self.db.x("UPDATE positions SET after_peak=MAX(COALESCE(after_peak,0), ?) WHERE id=?", (x, p["id"]))

    def sell_all(self, chain=None, only_profit=False):
        """Sell every coin held right now (pretend), at the current price. Returns (count, money back).
        only_profit: sell only coins that are worth more than they cost (counting any part already sold)."""
        with self.lock:
            return self._sell_all(chain, only_profit)

    def _sell_all(self, chain, only_profit):
        rows = self.db.q("SELECT * FROM positions WHERE status='open'" + (" AND chain=?" if chain else ""),
                         (chain,) if chain else ())
        by_chain, n, back = {}, 0, 0.0
        for p in rows:
            by_chain.setdefault(p["chain"], []).append(p)
        for ch, poss in by_chain.items():
            pairs = best_pairs(ch, {p["token"] for p in poss})
            for p in poss:
                pair = pairs.get(p["token"])
                price = fnum(pair.get("priceUsd")) if pair else (p["last_price"] or 0)
                got = self.value_now(p, price) if price > 0 else 0.0
                total = (p["realized"] or 0) + got
                if only_profit and total <= p["cost_usd"]:
                    continue
                x = price / p["entry_price"] if p["entry_price"] else 0
                self.db.x("UPDATE positions SET status='sold', closed_at=?, exit_price=?, proceeds_usd=?, note=? WHERE id=?",
                          (now_ts(), price, total, f"manual {'sell-profit' if only_profit else 'sell-all'} {x:.2f}x", p["id"]))
                n += 1
                back += got
        log.info("SELL ALL: %d coins, $%.2f back", n, back)
        return n, back

    def survivor_exit(self, p, price, x, notify):
        """Survivor test exits. A = old plan (2.1x/3x/4x, stop 0.6x). B = 50% at 1.5x, then trail the
        rest 20% below its peak, stop 0.8x. Both sell everything after 72 hours."""
        name = CHAIN_NAMES.get(p["chain"], p["chain"])
        sold, realized = p["sold_frac"] or 0, p["realized"] or 0
        if now_ts() - p["opened_at"] >= SURV_MAX_HOLD_H * 3600:
            final = self.value_now(p, price)
            self.close(p, price, realized + final, "sold", f"72h time exit {x:.2f}x", notify)
            return
        if p["tier"] in ("survA", "survR"):
            return self.ladder(p, price, x, notify, steps=SURV_A_STEPS, stop=SURV_A_STOP)
        peak = max(p["peak_x"] or 1, x)
        if sold == 0:
            if x <= SURV_B_STOP:
                final = self.value_now(p, price)
                self.close(p, price, realized + final, "sold", f"stop-loss {x:.2f}x", notify)
                return
            if x >= SURV_B_HALF:
                got = self.value_now(p, price, 0.5)
                self.db.x("INSERT INTO fills(t, pos_id, chain, symbol, frac, usd, x, note) VALUES(?,?,?,?,?,?,?,?)",
                          (now_ts(), p["id"], p["chain"], p["symbol"], 0.5, got, x, f"50% at {x:.2f}x"))
                self.db.x("UPDATE positions SET sold_frac=0.5, realized=? WHERE id=?", (realized + got, p["id"]))
                notify(f"💰 {name}: sold 50% of {p['symbol']} at {x:.2f}x → +${got:.2f}; the rest now follows the price (pretend money)")
            return
        if x <= peak * (1 - SURV_B_TRAIL):
            final = self.value_now(p, price)
            self.close(p, price, realized + final, "sold", f"trailing stop {x:.2f}x (peak {peak:.2f}x)", notify)

    def ladder(self, p, price, x, notify, steps=None, stop=None):
        """Big pools: 50% at 2.1x, 25% of what is left at each +1x, all at 10x, rest out if price halves.
        Small pools: 50% at 2.1x, the rest at 3x."""
        big = p["tier"] == "ladder"
        if steps is None:
            steps = LADDER_STEPS if big else SMALL_STEPS
        if stop is None:
            stop = STOP_LOSS_X
        sold, realized, nxt = p["sold_frac"] or 0, p["realized"] or 0, p["next_x"] or steps[0]
        if sold == 0:
            nxt = steps[0]                       # follow the current "half" setting
        else:                                    # settings may have changed: snap to a valid later step
            later = [v for v in steps[1:] if v >= nxt - 1e-9]
            nxt = later[0] if later else steps[-1]
        name = CHAIN_NAMES.get(p["chain"], p["chain"])
        if x <= stop:
            final = self.value_now(p, price)
            self.close(p, price, realized + final, "sold", f"stop-loss {x:.2f}x", notify)
            self.db.x("UPDATE positions SET watch_until=?, after_peak=? WHERE id=?",
                      (now_ts() + 86400, x, p["id"]))
            return
        while x >= nxt:
            if nxt >= steps[-1]:
                final = self.value_now(dict(p, sold_frac=sold), price)
                self.close(p, price, realized + final, "sold", f"{x:.1f}x (rest sold at {steps[-1]:g}x)", notify)
                return
            first = sold == 0
            part = 0.5 if first else 0.5 * (1 - sold)
            got = self.value_now(p, price, part)
            sold += part
            realized += got
            note = f"{'50%' if first else '50% of rest'} at {nxt:.1f}x"
            self.db.x("INSERT INTO fills(t, pos_id, chain, symbol, frac, usd, x, note) VALUES(?,?,?,?,?,?,?,?)",
                      (now_ts(), p["id"], p["chain"], p["symbol"], part, got, x, note))
            notify(f"💰 {name}: sold {note} of {p['symbol']} → +${got:.2f} (pretend money)")
            self.quiet or log.info("PART SELL %s %s %s $%.2f", p["chain"], p["symbol"], note, got)
            later = [v for v in steps[1:] if v > nxt + 1e-9]
            nxt = later[0] if later else steps[-1]
        self.db.x("UPDATE positions SET sold_frac=?, realized=?, next_x=? WHERE id=?",
                  (sold, realized, nxt, p["id"]))

    def close(self, p, price, proceeds, status, note, notify):
        self.db.x("UPDATE positions SET status=?, closed_at=?, exit_price=?, proceeds_usd=?,"
                  " note=? WHERE id=?", (status, now_ts(), price, proceeds, note, p["id"]))
        name = CHAIN_NAMES.get(p["chain"], p["chain"])
        if status == "sold":
            notify(f"✅ {name}: sold {p['symbol']} at {note}. "
                   f"${p['cost_usd']:.2f} → ${proceeds:.2f} in total (pretend money)")
        else:
            res = proceeds - p["cost_usd"]
            notify(f"❌ {name}: {p['symbol']} rugged ({note}). " +
                   (f"Already sold part earlier, so overall +${res:.2f}" if res >= 0 else f"Lost ${-res:.2f}") +
                   " (pretend money)")
        self.quiet or log.info("CLOSE %s %s %s %s", p["chain"], p["symbol"], status, note)


# ----------------------------------------------------------------- reports --

def chain_stats(db, chain, since=0.0):
    rows = db.q("SELECT * FROM positions WHERE chain=? AND opened_at>=?", (chain, since))
    seen = db.q("SELECT decision, COUNT(*) n FROM seen WHERE chain=? AND first_seen>=? GROUP BY decision",
                (chain, since))
    seen = {r["decision"]: r["n"] for r in seen}
    s = {"checked": sum(seen.values()), "rejected": seen.get("rejected", 0),
         "bought": len(rows), "sold": 0, "stopped": 0, "rugged": 0, "open": 0,
         "spent": 0.0, "got_back": 0.0, "open_value": 0.0, "best": None}
    for p in rows:
        s["spent"] += p["cost_usd"]
        if p["status"] == "sold":
            if (p["proceeds_usd"] or 0) < p["cost_usd"]:
                s["stopped"] += 1        # sold, but for less than it cost (stop-loss or manual) = a loss
            else:
                s["sold"] += 1
            s["got_back"] += p["proceeds_usd"] or 0
        elif p["status"] == "rugged":
            s["rugged"] += 1
            s["got_back"] += p["proceeds_usd"] or 0   # ladder coins may have sold part before the rug
        else:
            s["open"] += 1
            s["got_back"] += p["realized"] or 0
            fee = FEE_USD.get(chain, 0.1)
            left = 1 - (p["sold_frac"] or 0)
            val = p["amount"] * left * (p["last_price"] or 0) * (1 - SLIPPAGE_PCT / 100) * (1 - (p["sell_tax"] or 0)) * (1 - (p["impact"] or 0)) - fee
            s["open_value"] += max(val, 0)
        if s["best"] is None or (p["peak_x"] or 0) > (s["best"]["peak_x"] or 0):
            s["best"] = p
    s["net"] = s["got_back"] + s["open_value"] - s["spent"]
    return s


def what_if_half_at_2x(db, chain, since=0.0):
    """Comparison: the OLD rule (sell everything at 3x) on the same small-pool coins. Profit/loss in $."""
    keep = (1 - SLIPPAGE_PCT / 100)
    fee = FEE_USD.get(chain, 0.1)
    net = 0.0
    for p in db.q("SELECT * FROM positions WHERE chain=? AND opened_at>=?", (chain, since)):
        tax = 1 - (p["sell_tax"] or 0)
        if (p["tier"] or "basic") == "ladder":   # big-pool coins: same as now, so totals compare fairly
            left = 1 - (p["sold_frac"] or 0)
            got = (p["proceeds_usd"] or 0) if p["status"] != "open" else \
                (p["realized"] or 0) + max(p["amount"] * left * (p["last_price"] or 0) * keep * tax - fee, 0)
        elif (p["peak_x"] or 0) >= 3:
            got = max(p["amount"] * p["entry_price"] * 3 * keep * tax - fee, 0)
        elif p["status"] == "open":
            got = max(p["amount"] * (p["last_price"] or 0) * keep * tax - fee, 0)
        else:
            got = 0.0
        net += got - p["cost_usd"]
    return net


def wallet(db, chain):
    """Pretend wallet right now: cash left, value of coins held, total worth."""
    s = chain_stats(db, chain, 0)
    cash = START_WALLET_USD - s["spent"] + s["got_back"]
    return {"id": chain, "name": CHAIN_NAMES.get(chain, chain), "start": START_WALLET_USD,
            "cash": round(cash, 2), "holding": round(s["open_value"], 2),
            "worth": round(cash + s["open_value"], 2), "bought": s["bought"], "sold": s["sold"], "stopped": s["stopped"],
            "rugged": s["rugged"], "open": s["open"], "checked": s["checked"],
            "rejected": s["rejected"], "alt_net": round(what_if_half_at_2x(db, chain), 2)}


def fmt_block(title, s):
    lines = [title,
             f"Coins checked: {s['checked']}  (failed safety: {s['rejected']})",
             f"Pretend buys: {s['bought']}  → sold at a profit: {s['sold']} | sold at a loss: {s['stopped']} | "
             f"rugged: {s['rugged']} | still holding: {s['open']}",
             f"Spent ${s['spent']:.2f} | got back ${s['got_back']:.2f} | holding worth ${s['open_value']:.2f}",
             f"Profit/loss: {'+' if s['net'] >= 0 else '-'}${abs(s['net']):.2f}"]
    if s["best"] is not None and (s["best"]["peak_x"] or 0) > 0:
        lines.append(f"Best coin: {s['best']['symbol']} (peaked {s['best']['peak_x']:.1f}x)")
    return "\n".join(lines)


def build_report(db, since=0.0, heading="📊 Daily report (PRETEND money)"):
    parts = [heading]
    total = None
    for c in CHAINS:
        s = chain_stats(db, c, since)
        parts.append(fmt_block(f"\n🔹 {CHAIN_NAMES.get(c, c)}", s))
        if total is None:
            total = dict(s)
        else:
            for k in ("checked", "rejected", "bought", "sold", "rugged", "open",
                      "spent", "got_back", "open_value", "net"):
                total[k] += s[k]
    if total:
        total["best"] = None
        parts.append(fmt_block(f"\n🧮 ALL {len(CHAINS)} TOGETHER", total))
    if CHAINS != SURV_CHAINS:
        alt = [(CHAIN_NAMES.get(c, c), what_if_half_at_2x(db, c, since)) for c in CHAINS]
        parts.append("\n🔀 What-if OLD rule: sell ALL at 3x (same small-pool coins):")
        for name, v in alt:
            parts.append(f"{name}: {'+' if v >= 0 else '-'}${abs(v):.2f}")
        tot = sum(v for _, v in alt)
        parts.append(f"All {len(CHAINS)}: {'+' if tot >= 0 else '-'}${abs(tot):.2f}  (compare with the 3x-only profit above)")
    ws = [wallet(db, c) for c in CHAINS]
    parts.append("\n💰 Pretend wallets now (cash left / total worth):")
    for w in ws:
        parts.append(f"{w['name']}: ${w['cash']:.2f} / ${w['worth']:.2f}  (started ${w['start']:.0f})")
    parts.append(f"Total: ${sum(w['cash'] for w in ws):.2f} / ${sum(w['worth'] for w in ws):.2f}"
                 f"  (started ${START_WALLET_USD * len(ws):.0f})")
    started = db.get("started_at")
    if started:
        days = (now_ts() - float(started)) / 86400
        parts.append(f"\nRunning for {days:.1f} days. No real money is used.")
    return "\n".join(parts)


def position_pl(p):
    """Profit/loss of one coin so far (closed = final, open = if sold now)."""
    if p["status"] != "open":
        return (p["proceeds_usd"] or 0) - p["cost_usd"]
    fee = FEE_USD.get(p["chain"], 0.1)
    left = 1 - (p["sold_frac"] or 0)
    val = (p["amount"] * left * (p["last_price"] or 0) * (1 - SLIPPAGE_PCT / 100) * (1 - (p["sell_tax"] or 0))
           * (1 - (p["impact"] or 0)) - fee)
    return (p["realized"] or 0) + max(val, 0) - p["cost_usd"]


def shadow_report(db):
    """Watch-only test: would skipping 'flagged' Solana coins have helped?"""
    rows = db.q("SELECT * FROM positions WHERE chain='solana' AND shadow IS NOT NULL")
    if not rows:
        return ("🔬 Holder check (watch-only) – no Solana coins bought since it started.\n"
                "It records, for every Solana coin the bot buys, whether it WOULD have skipped it.")
    def grp(ps):
        n = len(ps)
        pl = sum(position_pl(p) for p in ps)
        win = sum(1 for p in ps if p["status"] != "open" and close_type(p) == "sold")
        rug = sum(1 for p in ps if p["status"] == "rugged")
        lost = sum(1 for p in ps if p["status"] != "open" and close_type(p) == "loss")
        opn = sum(1 for p in ps if p["status"] == "open")
        return n, pl, win, lost, rug, opn
    flagged = [p for p in rows if p["shadow_flag"]]
    clean = [p for p in rows if not p["shadow_flag"]]
    def line(title, g):
        n, pl, win, lost, rug, opn = g
        return (f"{title}: {n} coins | profit {'+' if pl >= 0 else '-'}${abs(pl):.2f}\n"
                f"   won {win} | stop-loss {lost} | rugged {rug} | still holding {opn}")
    reasons = {}
    for p in flagged:
        for f in json.loads(p["shadow"]).get("flags", []):
            k = f.split(" hold")[0]
            reasons[k] = reasons.get(k, 0) + 1
    all_pl = sum(position_pl(p) for p in rows)
    clean_pl = sum(position_pl(p) for p in clean)
    out = ["🔬 Holder check – WATCH-ONLY test (Solana, PRETEND money)",
           f"Rule: skip if top 10 hold ≥{SHADOW_TOP10_PCT:.0f}%, creator ≥{SHADOW_CREATOR_PCT:.0f}%, "
           f"or linked wallets ≥{SHADOW_INSIDER_PCT:.0f}%", "",
           line("🚩 Coins it WOULD have skipped", grp(flagged)),
           line("✅ Coins it would have kept", grp(clean)), ""]
    if reasons:
        out.append("Why flagged: " + ", ".join(f"{k} ({v})" for k, v in reasons.items()))
    out += ["", f"Bot as it is now: {'+' if all_pl >= 0 else '-'}${abs(all_pl):.2f}",
            f"If it had skipped the 🚩 coins: {'+' if clean_pl >= 0 else '-'}${abs(clean_pl):.2f}",
            "", "Small samples lie – wait for 100+ Solana coins before deciding."]
    return "\n".join(out)


def dips_report(db):
    """Facts to choose the stop-loss: how low did coins dip before winning, and did stopped coins come back?"""
    since = float(db.get("dips_since", now_ts()))
    rows = db.q("SELECT * FROM positions WHERE opened_at>=?", (since,))
    first = SMALL_STEPS[0]
    win = [p for p in rows if (p["peak_x"] or 0) >= first and p["low_x"] is not None]
    lows = [p["low_x"] for p in win if p["low_x"] is not None]
    stopped = [p for p in rows if (p["note"] or "").startswith("stop-loss")]
    watching = sum(1 for p in stopped if (p["watch_until"] or 0) > now_ts())
    back1 = sum(1 for p in stopped if (p["after_peak"] or 0) >= 1)
    back2 = sum(1 for p in stopped if (p["after_peak"] or 0) >= first)
    rugs = sum(1 for p in rows if p["status"] == "rugged")
    hrs = (now_ts() - since) / 3600
    out = [f"📉 Dips report – last {hrs:.0f} hours (PRETEND money)",
           f"Coins bought: {len(rows)}  |  rugged: {rugs}",
           f"Current stop-loss: {STOP_LOSS_X:g}x", "",
           f"🏆 Winners (reached {first:g}x): {len(win)}",
           "How low they dipped BEFORE winning:",
           f"  never below 0.9x: {sum(1 for v in lows if v >= 0.9)}",
           f"  0.75x – 0.9x: {sum(1 for v in lows if 0.75 <= v < 0.9)}",
           f"  0.6x – 0.75x: {sum(1 for v in lows if 0.6 <= v < 0.75)}",
           f"  below 0.6x: {sum(1 for v in lows if v < 0.6)}", "",
           f"🛑 Sold by stop-loss: {len(stopped)}" + (f" ({watching} still being watched)" if watching else ""),
           f"  came back to 1x or more within 24h: {back1}",
           f"  went on to {first:g}x or more within 24h: {back2}", "",
           "Winners that dipped below your stop-loss can't show up here (they were already sold) – "
           "the 'came back' lines count those."]
    return "\n".join(out)


def open_list(db):
    rows = db.q("SELECT * FROM positions WHERE status='open' ORDER BY chain, opened_at")
    if not rows:
        return "No coins held right now."
    out = ["Coins held now (pretend):"]
    for p in rows[:40]:
        x = (p["last_price"] or 0) / p["entry_price"] if p["entry_price"] else 0
        out.append(f"{CHAIN_NAMES.get(p['chain'], p['chain'])} | {p['symbol']} | peak {p['peak_x']:.2f}x | now {x:.2f}x")
    if len(rows) > 40:
        out.append(f"...and {len(rows) - 40} more")
    return "\n".join(out)


# ---------------------------------------------------------------- settings --
# name: (what it changes, type, smallest, largest, explanation)
SETTINGS = {
    "pool":    ("MIN_LIQUIDITY_USD", float, 50, 1_000_000, "smallest pool the bot will buy ($)"),
    "bigpool": ("BIG_POOL_USD", float, 1000, 10_000_000, "pool size that counts as BIG ($)"),
    "buy":     ("BUY_USD", float, 1, 100, "buy amount for small pools ($)"),
    "bigbuy":  ("BIG_BUY_USD", float, 1, 500, "buy amount for big pools ($)"),
    "half":    ("HALF_AT_X", float, 1.05, 20, "sell 50% at this price (x)"),
    "second":  ("SECOND_AT_X", float, 1.3, 50, "then sell 50% of what is left at this price (x)"),
    "allout":  ("ALL_AT_X", float, 1.05, 100, "sell everything left at this price (x); at or below 'half' = sell 100% at once"),
    "stop":    ("STOP_LOSS_X", float, 0.05, 0.95, "all coins: sell the rest if price falls to this (x)"),
    "scan":    ("POLL_SECONDS", int, 10, 600, "seconds between scans"),
}
HALF_AT_X, SECOND_AT_X, ALL_AT_X = 2.1, 3.0, 4.0


def rebuild_steps():
    """Selling plan for every coin: 50% at 'half', 50% of the rest at 'second', everything at 'allout'."""
    global SMALL_STEPS, LADDER_STEPS
    if ALL_AT_X <= HALF_AT_X:                  # quick-flip mode: sell 100% at one price
        SMALL_STEPS = LADDER_STEPS = [ALL_AT_X]
        return
    a = HALF_AT_X
    b = max(SECOND_AT_X, a + 0.1)
    c = max(ALL_AT_X, b + 0.1)
    SMALL_STEPS = LADDER_STEPS = [a, b, c]


rebuild_steps()


def set_setting(db, name, value, save=True):
    var, typ, lo, hi, _ = SETTINGS[name]
    v = typ(float(value))
    if not lo <= v <= hi:
        raise ValueError(f"must be between {lo:g} and {hi:g}")
    globals()[var] = v
    if name in ("half", "second", "allout"):
        rebuild_steps()
    if save:
        db.put("cfg:" + name, v)
    return v


def load_settings(db):
    for name in SETTINGS:
        v = db.get("cfg:" + name)
        if v is not None:
            try:
                set_setting(db, name, v, save=False)
            except ValueError:
                pass


def reset_all(db):
    """Fresh start: every account back to its starting money. A backup copy is kept."""
    import shutil
    stamp = datetime.now(tz()).strftime("%Y%m%d-%H%M")
    with db.lock:
        db.conn.commit()
        shutil.copyfile(DB_PATH, DB_PATH.replace(".db", f"-backup-{stamp}.db"))
    for table in ("positions", "fills", "seen", "history"):
        db.x(f"DELETE FROM {table}")
    db.x("DELETE FROM kv WHERE k LIKE 'miss:%' OR k IN ('last_snapshot')")
    db.put("started_at", now_ts())
    db.put("dips_since", now_ts())
    return stamp


def settings_text():
    lines = ["⚙️ Current settings (change with /set name value):"]
    for name, (var, typ, lo, hi, what) in SETTINGS.items():
        lines.append(f"{name} = {globals()[var]:g}  – {what}")
    lines.append("\nExample: /set pool 3000")
    return "\n".join(lines)


# ---------------------------------------------------------------- telegram --

class Telegram:
    def __init__(self, token, chat_id):
        self.token, self.chat_id = token, str(chat_id)
        self.enabled = bool(token and chat_id)
        self.offset = 0

    def send(self, text):
        if not self.enabled:
            print("[telegram]", text)
            return
        for chunk in [text[i:i + 3900] for i in range(0, len(text), 3900)]:
            try:
                requests.post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                              json={"chat_id": self.chat_id, "text": chunk,
                                    "disable_web_page_preview": True}, timeout=20)
            except requests.RequestException as e:
                log.warning("telegram send failed: %s", type(e).__name__)  # never log the token

    def offset_save(self, db):
        db.put("tg_offset", self.offset)

    def listen(self, db, stop):
        """Answer /status /open /report /help, only in YOUR chat."""
        if not self.enabled:
            return
        self.offset = int(fnum(db.get("tg_offset"), 0))
        log.info("telegram listener started (offset %s)", self.offset)
        if not self.offset:   # first run: ignore old messages waiting in Telegram
            try:
                old = _session.get(f"https://api.telegram.org/bot{self.token}/getUpdates",
                                   params={"timeout": 0, "offset": -1}, timeout=20).json().get("result") or []
                if old:
                    self.offset = old[-1]["update_id"] + 1
                    self.offset_save(db)
            except Exception:
                pass
        while not stop.is_set():
            try:
                r = requests.get(f"https://api.telegram.org/bot{self.token}/getUpdates",
                                 params={"timeout": 30, "offset": self.offset}, timeout=40)
                data = r.json()
                if not data.get("ok"):
                    log.warning("telegram getUpdates refused: %s %s", data.get("error_code"), data.get("description"))
                    if data.get("error_code") == 409:   # a webhook or another copy is listening: clear the webhook
                        requests.get(f"https://api.telegram.org/bot{self.token}/deleteWebhook", timeout=20)
                    time.sleep(5)
                    continue
                if data.get("result"):
                    log.info("telegram: %d new message(s)", len(data["result"]))
                for u in data.get("result") or []:
                    self.offset = u["update_id"] + 1
                    self.offset_save(db)            # never handle the same command twice
                    msg = u.get("message") or {}
                    if str((msg.get("chat") or {}).get("id")) != self.chat_id:
                        continue
                    cmd = (msg.get("text") or "").split()[0].split("@")[0].lower() if msg.get("text") else ""
                    if cmd in ("/sellallprofit", "/sellprofit"):
                        parts = (msg.get("text") or "").split()
                        if len(parts) == 2 and parts[1].lower() == "yes":
                            self.send("⏳ Selling only the coins that are in profit (pretend money)…")
                            n, back = self.trader.sell_all(only_profit=True)
                            self.send(f"✅ Sold {n} coin(s) in profit. ${back:.2f} went back into the accounts.\n"
                                      "Coins that are down are still held." if n else
                                      "No coin is in profit right now, so nothing was sold.")
                        else:
                            self.send("⚠️ This sells only the coins that are worth MORE than they cost, "
                                      "at today's price. Coins that are down stay.\nTo confirm, send:  /sellallprofit yes")
                    elif cmd == "/sellall":
                        parts = (msg.get("text") or "").split()
                        held = db.q("SELECT chain, COUNT(*) n FROM positions WHERE status='open' GROUP BY chain")
                        if not held:
                            self.send("Nothing to sell: the bot holds no coins right now.")
                        elif len(parts) == 2 and parts[1].lower() == "yes":
                            self.send("⏳ Selling every coin held (pretend money)…")
                            n, back = self.trader.sell_all()
                            self.send(f"✅ Sold all {n} coins. ${back:.2f} went back into the accounts.\n"
                                      "The bot keeps hunting for NEW coins. Send /wallet to see the money.")
                        else:
                            lines = ", ".join(f"{CHAIN_NAMES.get(r['chain'], r['chain'])} {r['n']}" for r in held)
                            self.send(f"⚠️ This sells ALL coins held right now ({lines}) at today's price.\n"
                                      "To confirm, send:  /sellall yes")
                    elif cmd == "/whale":
                        self.send(install_whale(self, msg))
                    elif cmd == "/update":
                        here = os.path.dirname(os.path.abspath(__file__))
                        self.send("⏳ Checking GitHub for a new version…")
                        import subprocess
                        r = subprocess.run(["git", "-C", here, "pull", "--ff-only"], capture_output=True, text=True, timeout=120)
                        out = (r.stdout + r.stderr).strip()
                        if r.returncode != 0:
                            self.send("❌ Update failed:\n" + out[-600:])
                        elif "Already up to date" in out:
                            self.send("✅ Already up to date. Nothing to change.")
                        else:
                            self.send("✅ New version downloaded. Restarting… (back in about 15 seconds; "
                                      "your records and settings are kept)")
                            self.offset_save(db)
                            subprocess.run(["systemctl", "try-restart", "whalewatch"], capture_output=True, timeout=30)
                            threading.Timer(2.0, lambda: os._exit(0)).start()   # the server starts it again
                    elif cmd == "/startsurvivor":
                        parts = (msg.get("text") or "").split()
                        if len(parts) == 2 and parts[1].lower() == "yes":
                            stamp = start_survivor(db, self.trader)
                            self.send("🧪 SURVIVOR TEST STARTED (pretend money).\n"
                                      "• Solana coins 1-3 days old, pool $20k+, still rising, holder check ON\n"
                                      "• $10 per coin, max 6 a day, bought in BOTH Solana A and Solana B\n"
                                      "• A: 2.1x/3x/4x, stop 0.6x · B: 50% at 1.5x, trail 20%, stop 0.8x\n"
                                      "• 🎲 200 simulated random runs as the yardstick: A and B must beat 95% of them\n"
                                      "• Both sell everything after 72h · 100 buys or 21 days\n"
                                      f"Old record saved as a backup ({stamp}). Send /survivor any time for the scorecard.")
                        else:
                            self.send("⚠️ This ENDS the new-launch strategy, clears all pretend trades, and starts the "
                                      "survivor test with Solana A and Solana B ($500 each) against 200 random runs. A backup is kept.\n"
                                      "To confirm, send:  /startsurvivor yes")
                    elif cmd in ("/survivor", "/test", "/scorecard"):
                        self.send(survivor_report(db) if is_survivor_mode(db) else
                                  "The survivor test isn't running. Start it with /startsurvivor")
                    elif cmd == "/candidates":
                        rows = db.q("SELECT reason, COUNT(*) n FROM candidates WHERE t>? GROUP BY reason ORDER BY n DESC",
                                    (now_ts() - 86400,))
                        self.send("🔎 Coins looked at in the last 24h, and why they were skipped:\n" +
                                  ("\n".join(f"{r['n']:>4} × {r['reason']}" for r in rows) or "none yet"))
                    elif cmd == "/reset" and is_survivor_mode(db):
                        self.send("In the survivor test, use /startsurvivor yes to restart the test from zero.")
                    elif cmd == "/reset":
                        parts = (msg.get("text") or "").split()
                        if len(parts) == 2 and parts[1].lower() == "yes":
                            stamp = reset_all(db)
                            self.send(f"🔄 Fresh start! Every account is back to ${START_WALLET_USD:.0f}. "
                                      f"Old record saved as a backup ({stamp}). Settings kept.")
                        else:
                            self.send("⚠️ This clears ALL pretend trades and puts every account back to "
                                      f"${START_WALLET_USD:.0f}. A backup of the old record is kept.\n"
                                      "To confirm, send:  /reset yes")
                    elif cmd == "/settings":
                        self.send(settings_text())
                    elif cmd == "/set":
                        parts = (msg.get("text") or "").split()
                        if len(parts) != 3 or parts[1].lower() not in SETTINGS:
                            self.send("Use: /set name value\nNames: " + ", ".join(SETTINGS) +
                                      "\nSend /settings to see them all.")
                        else:
                            try:
                                v = set_setting(db, parts[1].lower(), parts[2])
                                self.send(f"✅ {parts[1].lower()} is now {v:g}. Takes effect right away.")
                            except ValueError as e:
                                self.send(f"❌ Not changed: {e}")
                    elif cmd == "/status":
                        self.send(build_report(db, 0, "📈 Status since start (PRETEND money)"))
                    elif cmd == "/report":
                        self.send(build_report(db, now_ts() - 86400, "📊 Last 24 hours (PRETEND money)"))
                    elif cmd in ("/show", "/d2"):
                        base = PUBLIC_URL.rstrip("/") if PUBLIC_URL else f"http://YOUR-SERVER-IP:{DASHBOARD_PORT}"
                        self.send("D2 - public showcase you can share:\n" + base + "/show")
                    elif cmd == "/wallet":
                        ws = [wallet(db, c) for c in CHAINS]
                        self.send("Pretend wallets (cash left / total worth)\n" + "\n".join(
                            f"{w['name']}: ${w['cash']:.2f} / ${w['worth']:.2f}" for w in ws))
                    elif cmd == "/dashboard":
                        self.send("Your live screen (keep this link private):\n" + dashboard_link(db)
                                  + "\n\nWhale Watch page (private too):\n" + dashboard_link(db).replace("/?key=", "/whale?key="))
                    elif cmd in ("/shadow", "/holders"):
                        self.send(shadow_report(db))
                    elif cmd in ("/dips", "/lows"):
                        self.send(dips_report(db))
                    elif cmd in ("/accounts", "/account", "/holding", "/accountdays"):
                        import accounts
                        self.send(accounts.text({"/holding": "holding", "/accountdays": "days"}.get(cmd, ""),
                                                " ".join((msg.get("text") or "").split()[1:])))
                    elif cmd == "/open":
                        self.send(open_list(db))
                    elif cmd in ("/help", "/start"):
                        self.send("Trading research accounts (pretend money):\n"
                                  "/accounts – what each account is worth now\n"
                                  "/holding A – what one account holds\n/accountdays – day by day\n\n"
                                  "Survivor test:\n/survivor – the scorecard (A vs B vs Random, pass/fail)\n"
                                  "/candidates – coins looked at today and why they were skipped\n"
                                  "/startsurvivor – start (or restart) the survivor test\n\n"
                                  "Commands:\n/status – results since start, split by account\n"
                                  "/report – last 24 hours, split by chain\n/open – coins held now\n"
                                  "/dips – how low coins dipped before winning (to pick the stop-loss)\n"
                                  "/shadow – watch-only holder check: would skipping risky-holder coins help?\n"
                                  "/wallet – pretend money left in each account\n"
                                  "/dashboard – D1, your private live screen\n"
                                  "/show – D2, the public showcase link\n"
                                  "/settings – see the settings\n/set name value – change one (e.g. /set pool 3000)\n"
                                  "/reset – start fresh: all accounts back to $500\n"
                                  "/update – download the newest version from GitHub\n"
                                  "/whale – set up the Whale Watch alert bot\n"
                                  "/sellall – sell every coin held right now\n"
                                  "/sellallprofit – sell only the coins in profit")
            except Exception as e:  # keep listening no matter what
                log.warning("telegram listen error: %s", type(e).__name__)
                time.sleep(5)


WHALE_UNIT = """[Unit]
Description=Whale Watch (alerts only, cannot trade)
After=network-online.target

[Service]
WorkingDirectory={here}
EnvironmentFile={here}/.env
EnvironmentFile={here}/whale.env
ExecStart=/usr/bin/python3 {here}/whale.py
Restart=always
RestartSec=10
MemoryMax=200M

[Install]
WantedBy=multi-user.target
"""


def install_whale(tg, msg, unit="/etc/systemd/system/whalewatch.service"):
    """/whale TOKEN sets up the separate Whale Watch bot on this server. Returns the text to send."""
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    parts = (msg.get("text") or "").split()
    if len(parts) != 2:
        return "To set up Whale Watch, send:  /whale  then a space, then the NEW bot's token from BotFather."
    token, chat = parts[1], (msg.get("chat") or {}).get("id")
    try:  # take the token out of the chat history
        requests.post(f"https://api.telegram.org/bot{tg.token}/deleteMessage",
                      json={"chat_id": chat, "message_id": msg.get("message_id")}, timeout=15)
    except requests.RequestException:
        pass
    if not re.fullmatch(r"\d{6,12}:[A-Za-z0-9_-]{30,60}", token):
        return "❌ That does not look like a bot token. Copy the whole line from BotFather and try again."
    if token == TELEGRAM_TOKEN:
        return "❌ That is this bot's own token. Whale Watch needs a NEW bot."
    try:
        me = requests.post(f"https://api.telegram.org/bot{token}/getMe", timeout=15).json()
    except (requests.RequestException, ValueError):
        return "❌ Could not reach Telegram. Please try again."
    if not me.get("ok"):
        return "❌ Telegram does not know that token. Copy it again from BotFather."
    live = True
    try:  # the live line needs one small add-on from Ubuntu. Without it the bot checks every minute
        import importlib.util
        if not importlib.util.find_spec("websocket"):
            tg.send("⏳ Installing the live line. This can take 1 to 3 minutes…")
            quiet = dict(capture_output=True, timeout=240, env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
            subprocess.run(["apt-get", "update", "-qq"], **quiet)
            subprocess.run(["apt-get", "install", "-y", "-qq", "python3-websocket"], check=True, **quiet)
    except (OSError, subprocess.SubprocessError):
        live = False
    try:
        fd = os.open(os.path.join(here, "whale.env"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(f"WHALE_TOKEN={token}\n")
        with open(unit, "w") as f:
            f.write(WHALE_UNIT.format(here=here))
        for args in (["daemon-reload"], ["enable", "whalewatch"], ["restart", "whalewatch"]):
            subprocess.run(["systemctl", *args], check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return f"❌ Whale Watch could not be set up ({type(e).__name__}). This bot is not affected."
    return (f"✅ Whale Watch is running{'' if live else ' (checking once a minute, the live line could not be installed)'}. "
            f"Now open @{me['result']['username']} and press Start.")


# --------------------------------------------------------------- dashboard --

def close_type(p):
    """'sold' = sold for more than it cost, 'loss' = sold for less (stop-loss), 'rugged' = rug pull."""
    if p["status"] == "sold" and (p["proceeds_usd"] or 0) < p["cost_usd"]:
        return "loss"
    return p["status"]


SURV_GATES = ["AGE", "POOL", "RISING", "SAFETY", "HOLDERS"]


def survivor_gate(reason):
    """Which of the 5 gates a coin failed at (0-4), or 5 = passed every gate."""
    r = (reason or "").lower()
    if r in ("", "bought") or r.startswith("limit"):
        return 5
    if "24h" in r and ("younger" in r or "older" in r) or "launch time" in r or "72h" in r:
        return 0
    if "pool" in r or "trading smaller" in r:
        return 1
    if "rising" in r or "price 24h" in r or "3x" in r:
        return 2
    if "holder" in r:
        return 4
    return 3


def survivor_card(db):
    """Small public-safe summary of the survivor test for the dashboards."""
    st = survivor_status(db)
    accts = {}
    for acct in SURV_CHAINS:
        ps = db.q("SELECT * FROM positions WHERE chain=?", (acct,))
        pls = [position_pl(p) for p in ps]
        total = sum(pls)
        rugs = sum(1 for p in ps if p["status"] == "rugged")
        accts[acct] = {"pl": round(total, 2), "pct": round(total / START_WALLET_USD * 100, 1),
                       "no_best": round(total - max(pls), 2) if pls else 0.0,
                       "rug_pct": round(rugs / len(ps) * 100, 1) if ps else 0.0, "coins": len(ps)}
    rs = random_stats()
    for acct in SURV_CHAINS:
        accts[acct].update(random_verdict(rs, acct, accts[acct]["pl"]))
    ring = {}
    for acct in SURV_CHAINS:
        codes = []
        for p in db.q("SELECT * FROM positions WHERE chain=? ORDER BY opened_at", (acct,)):
            if p["status"] == "open":
                codes.append("h")
            elif p["status"] == "rugged":
                codes.append("r")
            else:
                codes.append("w" if close_type(p) == "sold" else "l")
        ring[acct] = codes
    return {"ring": ring, "gates": SURV_GATES, "random_runs": rs["runs"], "beat_pct": SURV_BEAT_PCT,
            "day": round(st["days"], 1), "limit_days": st["limit_days"], "buys": st["buys"],
            "target": SURV_TARGET_BUYS, "buying": st["buying"], "qualified": st["qualified"],
            "today": st["today"], "max_day": SURV_MAX_BUYS_DAY, "accounts": accts,
            "pass_pct": SURV_PASS_PCT, "max_rug_pct": SURV_MAX_RUG_PCT}


def dashboard_data(db):
    ws = [wallet(db, c) for c in CHAINS]
    events = []
    for p in db.q("SELECT * FROM positions ORDER BY id DESC LIMIT 150"):
        events.append({"t": p["opened_at"], "chain": p["chain"], "type": "buy",
                       "symbol": p["symbol"], "usd": p["cost_usd"], "note": ""})
        if p["closed_at"]:
            events.append({"t": p["closed_at"], "chain": p["chain"], "type": close_type(p),
                           "symbol": p["symbol"], "usd": p["proceeds_usd"] or 0,
                           "note": p["note"] or "", "cost": p["cost_usd"]})
    for f in db.q("SELECT * FROM fills ORDER BY t DESC LIMIT 100"):
        events.append({"t": f["t"], "chain": f["chain"], "type": "sold", "symbol": f["symbol"],
                       "usd": f["usd"], "note": f["note"]})
    events.sort(key=lambda e: e["t"], reverse=True)
    hist = {}
    for h in db.q("SELECT * FROM history WHERE t>? ORDER BY t", (now_ts() - 14 * 86400,)):
        hist.setdefault(h["chain"], []).append([h["t"], h["cash"], h["worth"]])
    holding = []
    for p in db.q("SELECT * FROM positions WHERE status='open' ORDER BY opened_at DESC LIMIT 60"):
        x = (p["last_price"] or 0) / p["entry_price"] if p["entry_price"] else 0
        holding.append({"chain": p["chain"], "symbol": p["symbol"], "x": round(x, 3),
                        "peak": round(p["peak_x"] or 0, 3), "since": p["opened_at"],
                        "sold": round(p["sold_frac"] or 0, 2), "tier": p["tier"]})
    return {"now": now_ts(), "started": fnum(db.get("started_at")), "chains": ws,
            "buy_usd": BUY_USD, "take_profit_x": TAKE_PROFIT_X,
            "total": {"start": START_WALLET_USD * len(ws),
                      "cash": round(sum(w["cash"] for w in ws), 2),
                      "worth": round(sum(w["worth"] for w in ws), 2)},
            "events": events[:120], "history": hist, "holding": holding,
            "survivor": survivor_card(db) if is_survivor_mode(db) else None}


def reason_group(reason):
    r = (reason or "").lower()
    if not r:
        return "passed"
    if "pool too small" in r or "pool money" in r or "lp" in r or "pool lock" in r:
        return "pool"
    if "too old" in r or "launch time" in r:
        return "fresh"
    if "sells" in r or "honeypot" in r or "test sell" in r or "can't sell" in r:
        return "sell"
    if "print more" in r or "mint" in r or "freeze" in r:
        return "mint"
    if "holds" in r or "holder" in r:
        return "whale"
    if "tax" in r:
        return "tax"
    return "contract"


def public_data(db):
    """Shareable data for D2: totals and coin names only. Nothing private."""
    d = dashboard_data(db)
    seen = db.q("SELECT chain, symbol, name, decision, reason, first_seen FROM seen ORDER BY first_seen DESC LIMIT 40")
    groups = {}
    for r in db.q("SELECT reason, COUNT(*) n FROM seen GROUP BY reason"):
        g = reason_group(r["reason"])
        groups[g] = groups.get(g, 0) + r["n"]
    d["scans"] = [{"chain": r["chain"], "symbol": r["symbol"], "name": r["name"] or "", "ok": r["decision"] == "bought",
                   "why": reason_group(r["reason"]), "t": r["first_seen"]} for r in seen]
    if is_survivor_mode(db):
        # every coin the survivor test looks at becomes a shooting star. A bought coin flies to BOTH
        # planets (both accounts buy it); a skipped coin goes to one of them.
        scans = []
        for r in db.q("SELECT t, token, symbol, reason FROM candidates ORDER BY t DESC LIMIT 40"):
            ok = r["reason"] == "BOUGHT"
            why = "" if ok else (r["reason"] or "").replace("holder check: ", "")[:34]
            for ch in (SURV_CHAINS if ok else [SURV_CHAINS[sum(map(ord, r["token"] or "")) % 2]]):
                scans.append({"chain": ch, "symbol": r["symbol"], "name": "", "ok": ok, "why": why, "t": r["t"],
                              "gate": survivor_gate(r["reason"])})
        d["scans"] = scans
    d["agents"] = groups
    d["simulated"] = True
    return d


def chain_history(db, chain, hours=48):
    """Every buy, part-sale, sale and rug on one chain in the last `hours`. Public-safe (names and amounts only)."""
    since = now_ts() - hours * 3600
    ev = []
    for p in db.q("SELECT * FROM positions WHERE chain=? AND (opened_at>=? OR closed_at>=?)", (chain, since, since)):
        if p["opened_at"] >= since:
            ev.append({"t": p["opened_at"], "type": "buy", "symbol": p["symbol"], "usd": p["cost_usd"], "note": ""})
        if p["closed_at"] and p["closed_at"] >= since:
            ev.append({"t": p["closed_at"], "type": close_type(p), "symbol": p["symbol"],
                       "usd": p["proceeds_usd"] or 0, "note": p["note"] or "", "cost": p["cost_usd"]})
    for f in db.q("SELECT * FROM fills WHERE chain=? AND t>=?", (chain, since)):
        ev.append({"t": f["t"], "type": "part", "symbol": f["symbol"], "usd": f["usd"], "note": f["note"]})
    ev.sort(key=lambda e: e["t"], reverse=True)
    spent = sum(e["usd"] for e in ev if e["type"] == "buy")
    back = sum(r["proceeds_usd"] or 0 for r in db.q(
        "SELECT proceeds_usd FROM positions WHERE chain=? AND status!='open' AND closed_at>=?", (chain, since)))
    back += sum(r["usd"] for r in db.q(
        "SELECT f.usd FROM fills f JOIN positions p ON p.id=f.pos_id WHERE f.chain=? AND f.t>=? AND p.status='open'",
        (chain, since)))
    w = wallet(db, chain)
    return {"chain": chain, "name": CHAIN_NAMES.get(chain, chain), "hours": hours, "wallet": w,
            "buys": sum(1 for e in ev if e["type"] == "buy"), "wins": sum(1 for e in ev if e["type"] == "sold"),
            "parts": sum(1 for e in ev if e["type"] == "part"), "rugs": sum(1 for e in ev if e["type"] == "rugged"),
            "spent": round(spent, 2), "back": round(back, 2), "events": ev[:300]}


def snapshot(db):
    """Save wallet values every 5 minutes for the chart."""
    last = fnum(db.get("last_snapshot"), 0)
    if now_ts() - last < 300:
        return
    for c in CHAINS:
        w = wallet(db, c)
        db.x("INSERT INTO history(t, chain, cash, worth) VALUES(?,?,?,?)",
             (now_ts(), c, w["cash"], w["worth"]))
    db.put("last_snapshot", now_ts())


def dashboard_key(db):
    key = DASHBOARD_KEY or db.get("dashboard_key")
    if not key:
        key = secrets.token_urlsafe(12)
        db.put("dashboard_key", key)
    return key


def dashboard_link(db):
    base = PUBLIC_URL.rstrip("/") if PUBLIC_URL else f"http://YOUR-SERVER-IP:{DASHBOARD_PORT}"
    return f"{base}/?key={dashboard_key(db)}"


def start_dashboard(db):
    here = os.path.dirname(os.path.abspath(__file__))
    key = dashboard_key(db)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path in ("/show", "/show/", "/show/a", "/show/b", "/show/c"):   # D2: public showcase, no key
                page = {"/show/a": "show.html", "/show/c": "arena.html"}.get(u.path, "galaxy.html")  # B is the main D2
                with open(os.path.join(here, page), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if u.path == "/show/api/chain":
                q = parse_qs(u.query)
                ch = q.get("id", [""])[0]
                if ch not in CHAINS:
                    return self._send(404, b"Unknown chain", "text/plain")
                hours = max(1, min(168, int(fnum(q.get("hours", ["48"])[0], 48))))
                return self._send(200, json.dumps(chain_history(db, ch, hours)).encode(), "application/json")
            if u.path in ("/show/accounts", "/show/prices"):   # read-only: pretend balances and public prices
                import accounts
                code, data = accounts.window(u.path, parse_qs(u.query))
                return self._send(code, json.dumps(data).encode(), "application/json")
            if u.path == "/show/api":
                return self._send(200, json.dumps(public_data(db)).encode(), "application/json")
            if parse_qs(u.query).get("key", [""])[0] != key:
                return self._send(403, b"Wrong or missing key", "text/plain")
            if u.path == "/whale":
                with open(os.path.join(here, "whale.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if u.path == "/whale/api":
                import perp
                return self._send(200, json.dumps({"jupiter": perp.Test(os.path.join(here, "perp.json"), None).data()}).encode(), "application/json")
            if u.path == "/api/data":
                return self._send(200, json.dumps(dashboard_data(db)).encode(), "application/json")
            if u.path in ("/", "/index.html"):
                with open(os.path.join(here, "dashboard.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            self._send(404, b"Not found", "text/plain")

    srv = ThreadingHTTPServer(("0.0.0.0", DASHBOARD_PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("Dashboard: %s", dashboard_link(db))
    try:  # the Whale Watch bot reads its page link here
        with os.fdopen(os.open(os.path.join(here, "whale.link"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(dashboard_link(db).replace("/?key=", "/whale?key="))
    except OSError as e:
        log.warning("whale.link: %s", type(e).__name__)
    return srv


# -------------------------------------------------------------------- main --

# ---------------------------------------------------------- survivor test --
# Rules agreed by all 8 AIs (20 Dec 2026). Fixed on purpose: they are NOT changeable with /set,
# so the test can't be tuned half-way through.
SURV_MIN_AGE_H, SURV_MAX_AGE_H = 24.0, 72.0
SURV_MIN_POOL_USD = 20000.0
SURV_MAX_H6_PCT = 200.0          # not up more than 3x in 6 hours
SURV_BUY_USD = 10.0
SURV_MAX_BUYS_DAY = 6
SURV_TARGET_BUYS = 100
SURV_DAYS, SURV_DAYS_EXTENDED = 21, 42
SURV_A_STEPS, SURV_A_STOP = [2.1, 3.0, 4.0], 0.6
SURV_B_HALF, SURV_B_TRAIL, SURV_B_STOP = 1.5, 0.20, 0.8
SURV_MAX_HOLD_H = 72
SURV_RUG_LIQ_USD = 2000.0        # a $20k+ pool that drops under $2k = rug
SURV_SCAN_MIN = 10
SURV_PASS_PCT, SURV_MAX_RUG_PCT, SURV_LOW_WARN = 10.0, 5.0, 400.0
SURV_RANDOM_RUNS, SURV_BEAT_PCT = 200, 95.0   # yardstick: 200 random runs; beat 95% of them
STABLE_MINTS = {"So11111111111111111111111111111111111111112",
                "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}


def is_survivor_mode(db):
    return db.get("mode") == "survivor"


def apply_mode(db):
    """Point every report and dashboard at the right accounts."""
    if is_survivor_mode(db):
        CHAINS[:] = SURV_CHAINS
    else:
        CHAINS[:] = [c.strip() for c in env("CHAINS", "solana,bsc,base,polygon,ton").split(",") if c.strip()]


def start_survivor(db, trader):
    with trader.lock:
        return _start_survivor(db, trader)


def _start_survivor(db, trader):
    stamp = reset_all(db)
    trader.gone.clear()
    trader.low.clear()
    random_reset(stamp)
    db.x("DELETE FROM qualified")
    db.x("DELETE FROM candidates")
    db.put("mode", "survivor")
    db.put("surv_start", now_ts())
    db.put("surv_last_scan", 0)
    apply_mode(db)
    return stamp


def survivor_candidates():
    """Solana pools from GeckoTerminal's busiest lists. {token: (gecko attributes)}"""
    out = {}
    paths = [f"trending_pools?duration=24h&page={i}" for i in range(1, 6)] + \
            [f"trending_pools?duration=6h&page={i}" for i in range(1, 4)] + \
            [f"pools?sort=h24_volume_usd_desc&page={i}" for i in range(1, 9)] + \
            [f"pools?sort=h24_tx_count_desc&page={i}" for i in range(1, 5)]
    for path in paths:
        data = get_json(f"{GECKO}/networks/solana/{path}", tries=2) or {}
        for pool in (data.get("data") or []) if isinstance(data, dict) else []:
            tid = (((pool.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id", "")
            if tid.startswith("solana_"):
                mint = tid[len("solana_"):]
                if mint not in STABLE_MINTS:
                    out.setdefault(mint, pool.get("attributes") or {})
        time.sleep(2.2)
    for path in ("/token-boosts/top/v1", "/token-boosts/latest/v1", "/token-profiles/latest/v1"):
        data = get_json(DEX + path) or []
        for item in data if isinstance(data, list) else []:
            if item.get("chainId") == "solana" and item.get("tokenAddress") not in STABLE_MINTS:
                out.setdefault(item.get("tokenAddress"), {})
    return out


def survivor_rules(pair):
    """Entry rules on DexScreener numbers. Returns (reason or None, details)."""
    liq = fnum((pair.get("liquidity") or {}).get("usd"))
    created = fnum(pair.get("pairCreatedAt"))
    age_h = (now_ts() * 1000 - created) / 3600000 if created else -1
    vol = pair.get("volume") or {}
    ch = pair.get("priceChange") or {}
    v24, v6 = fnum(vol.get("h24")), fnum(vol.get("h6"))
    h6, h24 = fnum(ch.get("h6")), fnum(ch.get("h24"))
    info = {"age_h": round(age_h, 1), "liq": round(liq), "vol24": round(v24), "h6": h6, "h24": h24,
            "rank": round(v6 / liq, 3) if liq else 0}
    if age_h < 0:
        return "no launch time", info
    if age_h < SURV_MIN_AGE_H:
        return "younger than 24h", info
    if age_h > SURV_MAX_AGE_H:
        return "older than 72h", info
    if liq < SURV_MIN_POOL_USD:
        return "pool under $20k", info
    if v24 < liq:
        return "24h trading smaller than pool", info
    if h24 <= 0:
        return "below its price 24h ago", info
    if h6 <= 0:
        return "not rising over last 6h", info
    if h6 > SURV_MAX_H6_PCT:
        return "up more than 3x in 6h", info
    return None, info


def survivor_status(db):
    """Where the test stands: buys, days, deadline, whether new buys are still allowed."""
    start = fnum(db.get("surv_start"), now_ts())
    days = (now_ts() - start) / 86400
    buys = db.q("SELECT COUNT(*) n FROM positions WHERE chain='surv_a'")[0]["n"]
    qual = db.q("SELECT COUNT(*) n FROM qualified")[0]["n"]      # different coins, each counted once
    limit = SURV_DAYS
    if days >= 5 and qual / max(days, 1e-9) < 3:
        limit = SURV_DAYS_EXTENDED          # too few coins qualify: run longer, never change the rules
    buying = buys < SURV_TARGET_BUYS and days < limit
    today = db.q("SELECT COUNT(*) n FROM positions WHERE chain='surv_a' AND opened_at>?",
                 (now_ts() - 86400,))[0]["n"]
    return {"start": start, "days": days, "buys": buys, "qualified": qual, "limit_days": limit,
            "buying": buying, "today": today}


def survivor_scan(db, trader, notify):
    if now_ts() - fnum(db.get("surv_last_scan"), 0) < SURV_SCAN_MIN * 60:
        return
    db.put("surv_last_scan", now_ts())
    st = survivor_status(db)
    if not st["buying"]:
        if db.get("surv_done_told") != "1":
            db.put("surv_done_told", "1")
            notify("🏁 Survivor test: no more new buys (limit reached). Open coins finish within 72h. "
                   "Send /survivor for the result.")
        return
    epoch = db.get("surv_start")               # if the test is restarted while we search, drop this search
    cands = survivor_candidates()
    HEALTH.note("Coin list (GeckoTerminal / DexScreener)", bool(cands), notify)
    if not cands:
        return
    pairs = best_pairs("solana", cands)
    bought_before = {r["token"] for r in db.q("SELECT DISTINCT token FROM positions WHERE chain='surv_a'")}
    shelf = [t for t, p in pairs.items() if on_shelf(survivor_rules(p)[1])]
    # step 1: rules and safety checks (slow, minutes)
    good, asked, dead = [], 0, 0
    for t, pair in pairs.items():
        if t in bought_before:
            continue
        reason, info = survivor_rules(pair)
        if reason is None:
            asked += 1
            SHADOW.pop(t, None)                      # never reuse an old holder check
            reason, _ = check_solana(t)              # RugCheck: mint/freeze/danger flags
            dead += reason == "safety data unavailable"
            if reason is None:
                reason = check_solana_goplus(t)
            if reason is None:
                sh = SHADOW.get(t)
                if sh is None:
                    reason = "holder data unavailable"
                elif sh["flags"]:
                    reason = "holder check: " + ", ".join(sh["flags"])
        if reason is None:
            good.append(t)
        else:
            log_candidate(db, t, pair, info, reason)
    if asked:
        HEALTH.note("Safety checks (RugCheck)", dead < asked, notify)
    if not good:
        return
    # step 2: fetch fresh prices for everything at once, check the rules again, buy at that moment
    fresh = best_pairs("solana", set(good) | set(shelf))
    with trader.lock:
        if db.get("surv_start") != epoch or not is_survivor_mode(db):
            return
        bought = 0
        for t in good:
            pair = fresh.get(t)
            if pair is None:
                continue                             # no fresh price: try again next search
            reason, info = survivor_rules(pair)
            if reason is None:
                db.x("INSERT OR IGNORE INTO qualified(token, t) VALUES(?,?)", (t, now_ts()))
                if survivor_status(db)["today"] >= SURV_MAX_BUYS_DAY:
                    reason = "limit: 6 buys in 24h"
                elif trader.cash("surv_a") < SURV_BUY_USD or trader.cash("surv_b") < SURV_BUY_USD:
                    reason = "limit: pretend wallet empty"
                elif survivor_status(db)["buys"] >= SURV_TARGET_BUYS:
                    reason = "limit: 100 coins reached"
            sym = log_candidate(db, t, pair, info, reason)
            if reason:
                continue
            for acct, tier in (("surv_a", "survA"), ("surv_b", "survB")):
                trader.buy(acct, t, pair, 0, cost=SURV_BUY_USD, tier=tier)
            bought += 1
            notify(f"🟡 Survivor test: pretend-bought ${SURV_BUY_USD:.0f} of {sym} in Solana A and B "
                   f"(age {info['age_h']:.0f}h, pool ${info['liq']:,.0f}, +{info['h24']:.0f}% in 24h)")
        if bought:
            random_picks({t: fresh[t] for t in set(shelf) | set(good)
                          if t in fresh and on_shelf(survivor_rules(fresh[t])[1])}, bought)


def on_shelf(info):
    """Right age and pool size, whatever else is wrong with the coin: what a random picker could buy."""
    return SURV_MIN_AGE_H <= info["age_h"] <= SURV_MAX_AGE_H and info["liq"] >= SURV_MIN_POOL_USD


def log_candidate(db, t, pair, info, reason):
    """Remember what happened to a coin (for /candidates and the shooting stars). Returns its symbol."""
    sym = ((pair.get("baseToken") or {}).get("symbol") or "?")[:20]
    pname = ((pair.get("baseToken") or {}).get("name") or "")[:40]
    last = db.q("SELECT MAX(t) m FROM candidates WHERE token=?", (t,))[0]["m"]
    if reason is None or not last or now_ts() - last > 4 * 3600:   # log each coin at most every 4h
        db.x("INSERT INTO candidates(t, token, symbol, age_h, liq, vol24, h6, h24, rank, reason)"
             " VALUES(?,?,?,?,?,?,?,?,?,?)", (now_ts(), t, sym, info["age_h"], info["liq"], info["vol24"],
                                              info["h6"], info["h24"], info["rank"], reason or "BOUGHT"))
    hard = reason and (reason.startswith("holder check") or reason.startswith("danger")
                       or "print more" in reason or "freeze" in reason or "GoPlus" in reason)
    if reason is None or hard:
        db.x("INSERT OR IGNORE INTO seen(chain, token, symbol, first_seen, decision, reason, name)"
             " VALUES(?,?,?,?,?,?,?)", ("surv_a", t, sym, now_ts(),
                                        "rejected" if reason else "bought", reason or "", pname))
    return sym


# ---------------------------------------------------- the random yardstick --
# Each time A and B buy, all 200 random runs buy too: same moment, same $10, same costs, same prices
# afterwards, but the coin is drawn at random from every coin of the right age and pool size.
# Each run is followed twice: with A's selling rules (to judge A) and with B's (to judge B).
# Kept in a separate file so these pretend-pretend trades never mix with the real records.
_RANDOM = {"trader": None, "t": 0.0, "stats": None}
_RANDOM_LOCK = threading.RLock()


def random_path():
    return os.path.splitext(DB_PATH)[0] + "-random.db"


def random_trader():
    with _RANDOM_LOCK:
        if _RANDOM["trader"] is None:
            rdb = DB(random_path())
            rdb.x("PRAGMA synchronous=OFF")
            rdb.x("CREATE TABLE IF NOT EXISTS picks(run INTEGER, pos_a INTEGER, pos_b INTEGER)")
            _RANDOM["trader"] = PaperTrader(rdb)
            _RANDOM["trader"].quiet = True
        return _RANDOM["trader"]


def random_reset(stamp):
    import shutil
    rt = random_trader()
    with rt.lock:
        with rt.db.lock:
            rt.db.conn.commit()
            shutil.copyfile(random_path(), random_path().replace(".db", f"-backup-{stamp}.db"))
        for table in ("positions", "fills", "picks"):
            rt.db.x(f"DELETE FROM {table}")
        rt.gone.clear()
        rt.low.clear()
        _RANDOM["stats"] = None


def random_picks(shelf, n):
    """Every random run buys n coins off the shelf, avoiding coins it already had while it can."""
    if not shelf:
        return
    rt = random_trader()
    with rt.lock:
        ids = {}
        for t, pair in shelf.items():
            pos = []
            for acct, tier in (("surv_a", "survA"), ("surv_b", "survB")):
                rt.buy(acct, t, pair, 0, cost=SURV_BUY_USD, tier=tier)
                pos.append(rt.db.q("SELECT MAX(id) m FROM positions")[0]["m"])
            ids[t] = pos
        had = {}
        for row in rt.db.q("SELECT DISTINCT k.run, p.token FROM picks k JOIN positions p ON p.id=k.pos_a"):
            had.setdefault(row["run"], set()).add(row["token"])
        rows = []
        for run in range(SURV_RANDOM_RUNS):
            tokens = list(shelf)
            random.shuffle(tokens)
            tokens.sort(key=lambda t: t in had.get(run, ()))      # new coins first, otherwise random order
            for i in range(n):
                rows.append((run, *ids[tokens[i % len(tokens)]]))
        with rt.db.lock:
            rt.db.conn.executemany("INSERT INTO picks(run, pos_a, pos_b) VALUES(?,?,?)", rows)
            rt.db.conn.commit()
        _RANDOM["stats"] = None


def random_stats():
    """Profit/loss of every random run, per account. Remembered for 30 seconds."""
    with _RANDOM_LOCK:
        if _RANDOM["stats"] and now_ts() - _RANDOM["t"] < 30:
            return _RANDOM["stats"]
    rt = random_trader()
    with rt.lock:
        pl = {p["id"]: position_pl(p) for p in rt.db.q("SELECT * FROM positions")}
        tot = {}
        for k in rt.db.q("SELECT run, pos_a, pos_b FROM picks"):
            a, b = tot.get(k["run"], (0.0, 0.0))
            tot[k["run"]] = (a + pl.get(k["pos_a"], 0.0), b + pl.get(k["pos_b"], 0.0))
        st = {"runs": len(tot), "surv_a": sorted(v[0] for v in tot.values()),
              "surv_b": sorted(v[1] for v in tot.values())}
        _RANDOM["stats"], _RANDOM["t"] = st, now_ts()
    return st


def random_verdict(rs, acct, total):
    runs = rs[acct]
    if not runs:
        return {"beats": None, "beats_pct": None, "random_pct": 0.0}
    beats = sum(1 for v in runs if total > v + 0.005)
    return {"beats": beats, "beats_pct": round(beats / len(runs) * 100, 1),
            "random_pct": round(runs[len(runs) // 2] / START_WALLET_USD * 100, 1)}


def survivor_report(db):
    """The pass/fail scorecard agreed in advance."""
    st = survivor_status(db)
    out = ["🧪 SURVIVOR TEST – PRETEND money (rules fixed in advance)",
           f"Day {st['days']:.1f} of {st['limit_days']} | buys {st['buys']}/{SURV_TARGET_BUYS} | "
           f"bought in last 24h: {st['today']}/{SURV_MAX_BUYS_DAY}",
           f"Coins that passed every rule so far: {st['qualified']}"
           + ("" if st["buying"] else "  |  🏁 buying has ended"), ""]
    rs = random_stats()
    for acct, title in (("surv_a", "🅰️ Account A – old exits (2.1x / 3x / 4x, stop 0.6x)"),
                        ("surv_b", "🅱️ Account B – 50% at 1.5x, trail rest 20%, stop 0.8x")):
        ps = db.q("SELECT * FROM positions WHERE chain=?", (acct,))
        pls = [position_pl(p) for p in ps]
        total = sum(pls)
        no_best = total - max(pls) if pls else 0.0
        rugs = sum(1 for p in ps if p["status"] == "rugged")
        rug_pct = rugs / len(ps) * 100 if ps else 0.0
        wins = sum(1 for p in ps if p["status"] != "open" and close_type(p) == "sold")
        losses = sum(1 for p in ps if p["status"] != "open" and close_type(p) == "loss")
        timed = sum(1 for p in ps if "72h" in (p["note"] or ""))
        opn = sum(1 for p in ps if p["status"] == "open")
        worth = START_WALLET_USD + total
        pct = total / START_WALLET_USD * 100
        ok1, ok2, ok3 = pct >= SURV_PASS_PCT, no_best > 0, rug_pct <= SURV_MAX_RUG_PCT
        sign = lambda v: ("+" if v >= 0 else "-") + f"${abs(v):.2f}"
        out += [title,
                f"Worth ${worth:.2f} (started $500) → {sign(total)} ({pct:+.1f}%)",
                f"Coins: {len(ps)} | won {wins} | lost {losses} | rugged {rugs} | 72h exits {timed} | holding {opn}"]
        v = random_verdict(rs, acct, total)
        out += [f"{'✅' if ok1 else '❌'} up at least 10%   {'✅' if ok2 else '❌'} still positive without best coin ({sign(no_best)})"
                f"   {'✅' if ok3 else '❌'} rugs ≤5% ({rug_pct:.0f}%)"]
        if v["beats"] is None:
            out.append("🎲 random runs start with the next buy")
        else:
            out.append(f"{'✅' if v['beats_pct'] >= SURV_BEAT_PCT else '❌'} beats {v['beats']} of {rs['runs']} random runs "
                       f"(needs {rs['runs'] * SURV_BEAT_PCT / 100:.0f}) – a typical random run is at {v['random_pct']:+.1f}%")
        if worth < SURV_LOW_WARN:
            out.append("⚠️ Below $400: this account can no longer pass, but keeps recording for the comparison.")
        out.append("")
    out.append("PASS needs all 4 ✅ at the END of the test (not part-way). A pass means a longer "
               "pretend test next – still no real money. If neither passes: stop the project.")
    return "\n".join(out)


def scan_once(db, trader, notify):
    found = discover(CHAINS)
    for chain, tokens in found.items():
        new = [t for t in tokens
               if not db.q("SELECT 1 FROM seen WHERE chain=? AND token=?", (chain, t))]
        if not new:
            continue
        pairs = best_pairs(chain, new)
        for t in new:
            pair = pairs.get(t)
            if pair is None:
                continue  # no pool yet - look again next minute
            sym = (pair.get("baseToken") or {}).get("symbol") or "?"
            pname = ((pair.get("baseToken") or {}).get("name") or "")[:40]
            reason, sell_tax = safety_check(chain, t, pair)
            if reason is None and trader.open_count(chain) >= MAX_OPEN_PER_CHAIN:
                reason = "limit: too many coins held"
            if reason is None and trader.cash(chain) < (BIG_BUY_USD if trader.is_big(pair) else BUY_USD):
                reason = "limit: pretend wallet empty"
            if reason is None and trader.buys_last_hour(chain) >= MAX_BUYS_PER_HOUR:
                reason = "limit: too many buys this hour"
            if reason and reason.startswith("limit"):
                continue  # don't mark as seen; may buy later if still fresh
            db.x("INSERT OR IGNORE INTO seen(chain, token, symbol, first_seen, decision, reason, name)"
                 " VALUES(?,?,?,?,?,?,?)", (chain, t, sym, now_ts(),
                                         "rejected" if reason else "bought", reason or "", pname))
            if reason:
                log.info("skip %s %s: %s", chain, sym, reason)
            else:
                _, cost, big = trader.buy(chain, t, pair, sell_tax)
                notify(f"🟡 {CHAIN_NAMES.get(chain, chain)}: pretend-bought ${cost:.0f} of {sym} "
                       f"{'(big pool: ladder rule) ' if big else ''}"
                       f"(passed all safety checks)")
            time.sleep(0.5)


def search_loop(db, trader, notify):
    """Looks for new coins on its own, so the main loop never stops watching prices."""
    while True:
        try:
            if is_survivor_mode(db):
                survivor_scan(db, trader, notify)
            else:
                scan_once(db, trader, notify)
        except Exception as e:
            log.exception("search error: %s", type(e).__name__)
        time.sleep(POLL_SECONDS)


def main():
    db = DB(DB_PATH)
    load_settings(db)
    apply_mode(db)
    if not db.get("started_at"):
        db.put("started_at", now_ts())
    if not db.get("dips_since"):
        db.put("dips_since", now_ts())
    tg = Telegram(TELEGRAM_TOKEN, TELEGRAM_CHAT_ID)
    trader = PaperTrader(db)
    tg.trader = trader
    stop = threading.Event()
    start_dashboard(db)
    threading.Thread(target=tg.listen, args=(db, stop), daemon=True).start()
    try:   # pretend accounts: counted every 4 hours in a separate small process, one message each morning
        import accounts
        threading.Thread(target=accounts.loop, args=(stop, tg.send), daemon=True).start()
    except Exception as e:
        log.warning("accounts not started: %s", type(e).__name__)
    if is_survivor_mode(db):
        tg.send("🤖 StarRadar started – SURVIVOR TEST (pretend money): Solana coins 1-3 days old, "
                "Solana A vs Solana B vs 200 random runs. Send /survivor for the scorecard, /help for commands.")
    else:
        tg.send(f"🤖 Launch Hunter started (PRETEND money). Watching: "
                f"{', '.join(CHAIN_NAMES.get(c, c) for c in CHAINS)}. Send /help for commands.")
    notify = tg.send if os.environ.get("NOTIFY_EVERY_TRADE", "1") == "1" else (lambda m: None)
    threading.Thread(target=search_loop, args=(db, trader, notify), daemon=True).start()
    while True:
        try:
            asked, failed = refresh([trader, random_trader()], notify)
            if asked:
                HEALTH.note("Coin prices (DexScreener)", failed < asked, notify)
            trader.watch_stopped()
            snapshot(db)
            local = datetime.now(tz())
            today = local.strftime("%Y-%m-%d")
            if local.hour >= REPORT_HOUR and db.get("last_report") != today:
                if is_survivor_mode(db):
                    tg.send(survivor_report(db))
                else:
                    tg.send(build_report(db, now_ts() - 86400, "📊 Daily report – last 24 hours (PRETEND money)")
                            + "\n\n" + build_report(db, 0, "📈 Since start"))
                db.put("last_report", today)
        except Exception as e:
            log.exception("loop error: %s", e)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
