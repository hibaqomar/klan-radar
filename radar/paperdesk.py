"""Live PAPER test of the 'Grok desk' dip rule. Never trades: it only simulates and alerts.

Feed   : PumpPortal websocket (free) 'subscribeMigration' -> every pump.fun graduation, live.
Prices : DexScreener batch (30 mints per call) every POLL_S seconds.
Rule   : pass at age >= 10 min if liquidity >= $20k and 1h change <= +200 %; dip entry within 30 min:
         price <= high10 * 0.85 and >= high10 * 0.65 (deeper = crash, skip).
         Exit: stop -25 % · at 2x sell 50 %, then trail 40 % from peak · 3 h and < +5 % -> sell ·
         liquidity down > 80 % -> sell. Size: 12 % of free cash (3 % risk / 25 % stop), min $2,
         max $50, max 2 % of pool liquidity. Costs: FOMO fee model + slippage per side.
State  : data/paper.json (bank, positions, watch list, closed trades). Resumable across runs.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import requests

from . import telegram

STATE = Path("data/paper.json")
WS = "wss://pumpportal.fun/api/data"
POLL_S = 15
MIN_LIQ = 10000     # live: the -100 % losses came from ~$1k pools; $20k skipped 85 %
SLIP = 1.0


def fomo_fee(usd: float) -> float:
    if usd < 5:
        return 0.10
    if usd <= 47.5:
        return usd * 0.02
    if usd <= 190:
        return 0.95
    return usd * 0.0045


def dex_link(m):
    return f"https://dexscreener.com/solana/{m}"


class Desk:
    def __init__(self, state: dict | None = None, send=telegram.send, now=time.time, gated=False, label="PAPER",
                 fixed_size: float | None = None):
        s = state or {}
        self.gated, self.label, self.fixed_size = gated, label, fixed_size
        self.heat = s.get("heat", {"state": None, "value": None, "ts": 0})
        self.bank = s.get("bank", 36.42)
        self.start_bank = s.get("start_bank", 36.42)
        self.watch = s.get("watch", {})           # mint -> {t0, hist:[[ts,price]], passed, sym}
        self.pos = s.get("pos", {})               # mint -> position
        self.closed = s.get("closed", [])
        self.stats = s.get("stats", {"seen": 0, "skip": {}})
        self.send, self.now = send, now

    def dump(self):
        return {"bank": round(self.bank, 4), "start_bank": self.start_bank, "heat": self.heat, "watch": self.watch, "pos": self.pos,
                "closed": self.closed[-500:], "stats": self.stats, "updated": int(self.now())}

    # ---- events
    def on_migration(self, mint: str, ts: float | None = None):
        if mint in self.watch or mint in self.pos:
            return
        self.watch[mint] = {"t0": ts or self.now(), "hist": [], "passed": None, "sym": None}
        self.stats["seen"] += 1

    def _skip(self, mint, why):
        self.stats["skip"][why] = self.stats["skip"].get(why, 0) + 1
        self.watch.pop(mint, None)
        r = self.stats.setdefault("reasons", {})            # why each graduate was skipped (for winner post-mortems)
        r[mint] = why
        if len(r) > 4000:
            for k in list(r)[:1000]:
                del r[k]

    def on_prices(self, quotes: dict):
        """quotes: mint -> {price, liq, h1, sym}"""
        now = self.now()
        for m, w in list(self.watch.items()):
            q = quotes.get(m)
            age = now - w["t0"]
            if q and q.get("price"):
                w["hist"].append([now, q["price"]])
                w["hist"] = [h for h in w["hist"] if now - h[0] <= 600]
                w["sym"] = q.get("sym") or w["sym"]
            if w["passed"] is None:
                if age > 3600:
                    self._skip(m, "never on DexScreener")
                elif age >= 600 and q:
                    liq = q.get("liq") or 0
                    self.stats.setdefault("liq_at_pass", []).append(round(liq))
                    self.stats["liq_at_pass"] = self.stats["liq_at_pass"][-300:]
                    if liq < MIN_LIQ:
                        self._skip(m, f"liquidity < ${MIN_LIQ:,.0f}")
                    elif (q.get("h1") or 0) > 200:
                        self._skip(m, "1h > +200%")
                    else:
                        w["passed"] = now
                continue
            if now - w["passed"] > 1800:
                self._skip(m, "no dip")
                continue
            if not q or not w["hist"]:
                continue
            hi10 = max(h[1] for h in w["hist"])
            p = q["price"]
            if p < hi10 * 0.65:
                self._skip(m, "crash")
            elif p <= hi10 * 0.85:
                self._buy(m, q, hi10)
        for m, ps in list(self.pos.items()):
            q = quotes.get(m)
            if q and q.get("price"):
                self._manage(m, ps, q)

    # ---- trading (paper)
    def _buy(self, m, q, hi10):
        self.watch.pop(m, None)
        if self.gated and self.heat.get("state") != "HOT":
            self.stats["skip"]["market cold"] = self.stats["skip"].get("market cold", 0) + 1
            self.stats.setdefault("reasons", {})[m] = "market cold"
            return
        free = self.bank
        if self.fixed_size:                       # shadow: same stake every time so measurement never stops
            size = min(self.fixed_size, (q.get("liq") or 0) * 0.02)
        else:
            size = min(free * 0.12, 50.0, (q.get("liq") or 0) * 0.02)
        if size < 2:
            self.stats["skip"]["under $2"] = self.stats["skip"].get("under $2", 0) + 1
            self.stats.setdefault("reasons", {})[m] = "under $2"
            return
        self.stats.setdefault("reasons", {})[m] = "bought"
        self.stats["last_buy"], self.stats["seen_at_buy"] = self.now(), self.stats["seen"]
        size = round(size, 2)
        fill = q["price"] * (1 + SLIP / 100)
        fee = fomo_fee(size)
        tokens = (size - fee) / fill
        self.bank -= size
        self.pos[m] = {"sym": q.get("sym") or m[:6], "t": self.now(), "entry": fill, "cost": size, "tokens": tokens,
                       "peak": fill, "tp": False, "liq0": q.get("liq") or 0, "got": 0.0,
                       "feat": {"liq": round(q.get("liq") or 0), "h1": q.get("h1"), "dip": round(q["price"] / hi10 - 1, 3),
                                "heat": self.heat.get("state"), "heat_v": self.heat.get("value"),
                                "pulse": getattr(self, "pulse", None)}}
        self.send(f"{self.label} · Bought {self.pos[m]['sym']} · ${size:.2f} ({size / free:.0%} of cash)\n"
                  f"dip {q['price'] / hi10 - 1:+.0%} from 10-min high · liq ${q.get('liq', 0):,.0f}\n{dex_link(m)}")

    def _sell(self, m, ps, price, frac, why):
        fill = price * (1 - SLIP / 100)
        tok = ps["tokens"] * frac
        gross = tok * fill
        net = gross - fomo_fee(gross)
        ps["tokens"] -= tok
        ps["got"] += net
        self.bank += net
        if frac >= 1 or ps["tokens"] <= 1e-12:
            pnl = ps["got"] - ps["cost"]
            self.closed.append({"mint": m, "sym": ps["sym"], "t_in": ps["t"], "t_out": self.now(), "cost": ps["cost"],
                                "got": round(ps["got"], 4), "pnl": round(pnl, 4), "why": why, "feat": ps.get("feat")})
            del self.pos[m]
            self.send(f"{self.label} · {'Stopped' if why == 'stop' else 'Sold'} {ps['sym']} · {why} · "
                      f"{'+' if pnl >= 0 else '-'}${abs(pnl):.2f} ({pnl / ps['cost']:+.0%})\n"
                      f"Bank ${self.bank:.2f} (start ${self.start_bank:.2f})\n{dex_link(m)}")
        else:
            self.send(f"{self.label} · Took profit on {ps['sym']} · sold 50% at 2x · +${net - ps['cost'] / 2:.2f}\n{dex_link(m)}")

    def _manage(self, m, ps, q):
        p, e = q["price"], ps["entry"]
        ps["peak"] = max(ps["peak"], p)
        if p <= e * 0.75:
            return self._sell(m, ps, p, 1.0, "stop")
        if (q.get("liq") or 0) < ps["liq0"] * 0.2:
            return self._sell(m, ps, p, 1.0, "liquidity pulled")
        if not ps["tp"] and p >= 2 * e:
            ps["tp"] = True
            return self._sell(m, ps, p, 0.5, "take profit")
        if ps["tp"] and p <= ps["peak"] * 0.6:
            return self._sell(m, ps, p, 1.0, "trail 40%")
        if not ps["tp"] and self.now() - ps["t"] >= 3 * 3600 and p < e * 1.05:
            return self._sell(m, ps, p, 1.0, "dead money (3h)")

    def health(self, hours=6, min_seen=30):
        """Watchdog: a desk that should trade but has bought nothing for `hours` while >= min_seen graduates passed by."""
        if self.gated and self.heat.get("state") != "HOT":
            return None
        last = self.stats.get("last_buy") or self.stats.setdefault("watch_since", self.now())
        new = self.stats["seen"] - self.stats.get("seen_at_buy", self.stats.setdefault("seen_at_watch", self.stats["seen"]))
        if self.now() - last >= hours * 3600 and new >= min_seen and self.now() - self.stats.get("warned", 0) >= hours * 3600:
            self.stats["warned"] = self.now()
            top = sorted(self.stats["skip"].items(), key=lambda kv: -kv[1])[:3]
            return (f"⚠️ {self.label}: ingen kjøp på {(self.now() - last) / 3600:.0f} t, {new} graduates sett. "
                    f"Vanligste skip: {', '.join(f'{k} {v}' for k, v in top)}")
        return None

    def summary(self):
        c = self.closed
        wins = sum(1 for x in c if x["pnl"] > 0)
        open_val = sum(ps["cost"] for ps in self.pos.values())
        return (f"{self.label} · market {self.heat.get('state')} ({(self.heat.get('value') or 0):+.1%} meme 7d) · bank ${self.bank:.2f} + ${open_val:.2f} in {len(self.pos)} open "
                f"(start ${self.start_bank:.2f})\nclosed {len(c)} trades, {wins} winners, "
                f"total {sum(x['pnl'] for x in c):+.2f} $ · graduations seen {self.stats['seen']}\n"
                f"skips {self.stats['skip']}")


class PumpPulse:
    """pump.fun-specific heat, logged only: graduations per day vs the prior 14-day average, and the share
    of graduates that reach 2x within 6 h after the price 10 min after graduation."""

    def __init__(self, state=None, now=time.time):
        s = state or {}
        self.now = now
        self.days = s.get("days", {})          # "yday" -> [graduations, tracked, hit2x]
        self.track = s.get("track", {})        # mint -> [t0, p0, peak]
        self.outcomes = s.get("outcomes", {})  # mint -> [t0, peak multiple in 6 h]

    def dump(self):
        keep = sorted(self.days)[-60:]
        return {"days": {k: self.days[k] for k in keep}, "track": self.track, "outcomes": self.outcomes}

    def _day(self, t):
        return str(int(t // 86400))

    def on_migration(self, mint):
        d = self.days.setdefault(self._day(self.now()), [0, 0, 0])
        d[0] += 1
        self.track[mint] = [self.now(), None, None]

    def mints(self):
        return list(self.track)

    def on_prices(self, quotes):
        now = self.now()
        for m, tr in list(self.track.items()):
            t0, p0, peak = tr
            q = quotes.get(m)
            age = now - t0
            if p0 is None:
                if age >= 600 and q and q.get("price"):
                    tr[1] = tr[2] = q["price"]
                elif age > 3600:
                    del self.track[m]
                continue
            if q and q.get("price"):
                tr[2] = max(peak, q["price"])
            if age >= 600 + 6 * 3600:
                d = self.days.setdefault(self._day(t0), [0, 0, 0])
                d[1] += 1
                d[2] += tr[2] >= 2 * p0
                self.outcomes[m] = [int(t0), round(tr[2] / p0, 3)]   # peak multiple within 6 h of the 10-min price
                if len(self.outcomes) > 4000:
                    for k in list(self.outcomes)[:1000]:
                        del self.outcomes[k]
                del self.track[m]

    def snapshot(self):
        today = int(self.now() // 86400)
        y = self.days.get(str(today - 1))
        prev = [self.days[str(today - 1 - k)][0] for k in range(1, 15) if str(today - 1 - k) in self.days]
        g_ratio = (y[0] / (sum(prev) / len(prev))) if y and len(prev) >= 3 else None
        hit = (y[2] / y[1]) if y and y[1] >= 20 else None
        return {"grads_yday": y[0] if y else None, "grads_vs_14d": g_ratio, "share_2x_yday": hit}


def meme_heat():
    """Median 7-day return of CoinGecko meme coins (top 1000 by market cap). > 0 = HOT."""
    vals = []
    for page in (1, 2, 3, 4):
        try:
            rows = requests.get("https://api.coingecko.com/api/v3/coins/markets", timeout=30,
                                params={"vs_currency": "usd", "category": "meme-token", "order": "market_cap_desc",
                                        "per_page": 250, "page": page, "price_change_percentage": "7d"}).json()
        except Exception:
            rows = []
        vals += [r["price_change_percentage_7d_in_currency"] / 100 for r in rows if isinstance(r, dict)
                 and r.get("price_change_percentage_7d_in_currency") is not None]
        time.sleep(7)
    if len(vals) < 100:
        return None
    vals.sort()
    v = vals[len(vals) // 2]
    return {"state": "HOT" if v > 0 else "COLD", "value": v, "ts": int(time.time())}


def dex_quotes(mints):
    out = {}
    for i in range(0, len(mints), 30):
        chunk = mints[i:i + 30]
        try:
            ps = requests.get("https://api.dexscreener.com/tokens/v1/solana/" + ",".join(chunk), timeout=20).json()
        except Exception:
            continue
        for p in ps if isinstance(ps, list) else []:
            m = (p.get("baseToken") or {}).get("address")
            liq = (p.get("liquidity") or {}).get("usd") or 0
            if m in chunk and (m not in out or liq > out[m]["liq"]):
                out[m] = {"price": float(p.get("priceUsd") or 0), "liq": liq,
                          "h1": (p.get("priceChange") or {}).get("h1") or 0,
                          "sym": (p.get("baseToken") or {}).get("symbol")}
    return out


async def run(minutes: float):
    import websockets
    st_all = json.loads(STATE.read_text()) if STATE.exists() else {}
    if "hot" not in st_all:                                   # migrate old single-desk state
        st_all = {"hot": None, "shadow": None}
    desk = Desk(st_all.get("hot"), gated=True, label="PAPER")
    shadow = Desk(st_all.get("shadow"), send=lambda *_: None, label="SHADOW", fixed_size=4.37)
    pulse = PumpPulse(st_all.get("pulse"))
    end = time.time() + minutes * 60
    last_save = last_push = 0
    first = not STATE.exists()
    if first or not st_all.get("hot"):
        telegram.send("PAPER desk v2 · $36.42 · trades only when meme market is HOT (meme coins up over 7d) · "
                      "liquidity >= $10k · dip -15%, 2x half, trail 40%, stop -25%")

    def save():
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps({"hot": desk.dump(), "shadow": shadow.dump(), "pulse": pulse.dump()}))

    async def heat_loop():
        while time.time() < end:
            h = await asyncio.to_thread(meme_heat)
            if h:
                changed = desk.heat.get("state") != h["state"]
                desk.heat = shadow.heat = h
                print(f"[heat] {h['state']} {h['value']:+.2%}", flush=True)
                if changed:
                    telegram.send(f"Memecoin-marked: {h['state']} (median 7d {h['value']:+.1%}). "
                                  + ("Papirhandel er PÅ." if h["state"] == "HOT" else "Papirhandel venter (logger i skygge)."))
            nxt = time.time() + 6 * 3600
            while time.time() < min(nxt, end):          # short sleeps so the run can end on time
                await asyncio.sleep(30)

    async def feed():
        while time.time() < end:
            try:
                async with websockets.connect(WS, ping_interval=20) as ws:
                    await ws.send(json.dumps({"method": "subscribeMigration"}))
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except Exception:
                            continue
                        m = msg.get("mint")
                        if m and (msg.get("txType") in (None, "migrate", "migration")):
                            desk.on_migration(m)
                            shadow.on_migration(m)
                            pulse.on_migration(m)
                        if time.time() >= end:
                            return
            except Exception as e:
                print(f"[feed] {str(e)[:100]} – reconnecting", flush=True)
                await asyncio.sleep(5)

    async def loop():
        nonlocal last_save, last_push
        while time.time() < end:
            mints = sorted(set(desk.watch) | set(desk.pos) | set(shadow.watch) | set(shadow.pos) | set(pulse.mints()))
            if mints:
                q = await asyncio.to_thread(dex_quotes, mints)
                pv = pulse.snapshot()
                desk.pulse = shadow.pulse = pv
                desk.on_prices(q)
                shadow.on_prices(q)
                pulse.on_prices(q)
            if time.time() - last_save > 300:
                save()
                last_save = time.time()
                print(desk.summary(), flush=True)
                print(shadow.summary(), flush=True)
            for d_ in (desk, shadow):
                w = d_.health()
                if w:
                    print(w, flush=True)
                    telegram.send(w)
            day = time.gmtime().tm_yday
            if time.gmtime().tm_hour == 7 and day != desk.stats.get("summary_day"):   # 08:00 Oslo
                pv = pulse.snapshot()
                telegram.send(desk.summary() + "\n\n" + shadow.summary() +
                              f"\n\npump.fun i går: {pv['grads_yday']} graduations "
                              f"({'%.2fx' % pv['grads_vs_14d'] if pv['grads_vs_14d'] else '–'} av 14-d snitt), "
                              f"andel som nådde 2x: {('%.0f%%' % (100 * pv['share_2x_yday'])) if pv['share_2x_yday'] is not None else '–'}")
                desk.stats["summary_day"] = day
            if os.environ.get("GITHUB_ACTIONS") and time.time() - last_push > 1800:
                await asyncio.to_thread(commit_state)
                last_push = time.time()
            await asyncio.sleep(POLL_S)

    await asyncio.gather(feed(), loop(), heat_loop())
    save()
    print(desk.summary(), flush=True)
    print(shadow.summary(), flush=True)


def commit_state():
    import subprocess
    cmds = ['git config user.name "klan-radar"', 'git config user.email "klan-radar@users.noreply.github.com"',
            "git add data/paper.json data/telegram_chat.txt", 'git commit -m "paper desk state" -q || true',
            "git pull --rebase -q && git push -q || true"]
    for c in cmds:
        subprocess.run(c, shell=True, timeout=120)


def main(minutes: float):
    asyncio.run(run(minutes))
