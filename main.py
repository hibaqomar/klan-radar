"""KLAN-RADAR v2 – measuring bot for coordinated early buys, on Solana and EVM chains.

  python main.py poll            one round: read wallets, alert, score old alerts
  python main.py loop --every 60 run rounds forever (VPS / your own machine)
  python main.py discover        find your own 'clans' from early buyers of winners
  python main.py report          send the daily scorecard to Telegram
  python main.py test-telegram   check that Telegram works

This bot NEVER trades. It only alerts and measures.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

import yaml

from radar import discover as disc
from radar import evm, prices, safety, solana, telegram
from radar.detector import Buy, detect
from radar.measure import due_horizons, net_return, scorecard, verdict

ROOT = Path(__file__).parent
DATA = ROOT / "data"
STATE_F = DATA / "state.json"
ALERTS_F = DATA / "alerts.json"
GROUPS_F = DATA / "groups.json"
SEEN_PER_WALLET = 300
MAX_RECEIPTS_PER_CHAIN = 300
MAX_CATCHUP_BLOCKS = 60000


# ---------- storage ----------
def load_cfg(path: Path = ROOT / "config.yaml") -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_json(p: Path, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def save_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def chains(cfg: dict, kind: str | None = None) -> dict[str, dict]:
    return {n: c for n, c in (cfg.get("chains") or {}).items()
            if c.get("enabled") and (kind is None or c.get("kind") == kind)}


def rpc_url(c: dict) -> str | None:
    return os.environ.get(c.get("rpc_env") or "") or c.get("rpc_default")


def all_clans(cfg: dict) -> dict[str, list[str]]:
    clans = {k: list(v or []) for k, v in (cfg.get("clans") or {}).items()}
    if (cfg.get("discover") or {}).get("use_discovered_groups"):
        for g in load_json(GROUPS_F, {}).get("groups", []):
            clans.setdefault(g["name"], []).extend(g["wallets"])
    return clans


def wallet_clans(cfg: dict) -> dict[str, list[str]]:
    """wallet -> clans (EVM addresses lowercased)."""
    m: dict[str, list[str]] = defaultdict(list)
    for clan, wallets in all_clans(cfg).items():
        for w in wallets:
            w = str(w).strip()
            if not w or w.startswith("LIM_INN"):
                continue
            w = w.lower() if w.startswith("0x") else w
            if clan not in m[w]:
                m[w].append(clan)
    return dict(m)


def split_key(key: str) -> tuple[str, str]:
    ch, tok = key.split(":", 1)
    return ch, tok


# ---------- formatting ----------
def fmt_usd(x) -> str:
    if x is None:
        return "?"
    x = float(x)
    for unit, div in (("B", 1e9), ("M", 1e6), ("k", 1e3)):
        if abs(x) >= div:
            return f"${x / div:.1f}{unit}"
    return f"${x:.0f}" if x >= 1 else f"${x:.6g}"


def fmt_dur(sec: float) -> str:
    sec = max(0, int(sec))
    if sec < 3600:
        return f"{sec // 60} min"
    if sec < 86400:
        return f"{sec / 3600:.1f} t"
    return f"{sec / 86400:.1f} d"


def pct(x: float) -> str:
    return f"{x * 100:+.1f} %"


LEVEL_ICON = {"green": "🟢", "yellow": "🟡", "red": "🔴"}


def alert_text(a: dict) -> str:
    clans = "\n".join(f"  • {c}: {n} lommebøker" for c, n in a["clans"].items())
    age = (f" · Alder: {fmt_dur(a['detected_ts'] - a['pair_created_at'] / 1000)}"
           if a.get("pair_created_at") else "")
    kind = "FLERE GRUPPER" if a["kind"] == "multi-clan" else "GRUPPE"
    risk = LEVEL_ICON.get(a.get("safety", "yellow"), "🟡") + " Risiko: " + (
        "; ".join(a.get("safety_reasons") or []) or "ingen røde flagg funnet (ikke en garanti)")
    return (
        f"🚨 {kind}-SIGNAL: ${a['symbol']} på {a['chain'].upper()}\n"
        f"{a['total_wallets']} lommebøker kjøpte innen {fmt_dur(a['last_buy_ts'] - a['first_buy_ts'])}:\n"
        f"{clans}\n"
        f"Første kjøp: for {fmt_dur(a['detected_ts'] - a['first_buy_ts'])} siden (så langt bak er du)\n"
        f"Pris nå: {fmt_usd(a['entry_price'])} · Likviditet: {fmt_usd(a['liquidity_usd'])}"
        f" · FDV: {fmt_usd(a.get('fdv'))}{age}\n"
        f"{risk}\n"
        f"{a['url']}\n"
        f"Token: {a['token']}\n"
        f"📏 Målepunkt, ikke kjøpsråd. Resultat måles etter 1 t, 24 t og 7 d."
    )


# ---------- reading buys ----------
def poll_solana(cfg: dict, state: dict, wmap: dict, now: int) -> tuple[list[dict], int]:
    key = os.environ.get("HELIUS_API_KEY")
    wallets = {w: c for w, c in wmap.items() if not w.startswith("0x")}
    if not wallets or "solana" not in chains(cfg):
        return [], 0
    if not key:
        print("[solana] mangler HELIUS_API_KEY – hopper over Solana")
        return [], 0
    quote = set(cfg.get("quote_mints") or [])
    hcfg = cfg.get("helius") or {}
    buys, errors = [], 0
    for wallet, clans in wallets.items():
        try:
            txs = solana.fetch_wallet_txs(hcfg.get("base_url", solana.HELIUS_API), key, wallet,
                                          int(hcfg.get("tx_per_wallet", 50)))
        except Exception as e:
            errors += 1
            print(f"[solana] {wallet[:6]}…: {e}")
            continue
        first_time = wallet not in state["seen"]
        seen = set(state["seen"].get(wallet, []))
        if not first_time:   # first sighting = warm-up: remember history, don't alert on it
            for tx in (t for t in txs if t.get("signature") and t["signature"] not in seen):
                for mint in solana.extract_buys(tx, wallet, quote):
                    for clan in clans:
                        buys.append(asdict(Buy(wallet, clan, f"solana:{mint}",
                                               int(tx.get("timestamp") or now), tx["signature"])))
        order = [t["signature"] for t in txs if t.get("signature")]
        state["seen"][wallet] = (order + [s for s in state["seen"].get(wallet, []) if s not in order])[:SEEN_PER_WALLET]
    return buys, errors


def poll_evm(cfg: dict, state: dict, wmap: dict, now: int, clients: dict | None = None) -> tuple[list[dict], int]:
    wallets = {w: c for w, c in wmap.items() if w.startswith("0x")}
    buys, errors = [], 0
    if not wallets:
        return buys, errors
    for name, c in chains(cfg, "evm").items():
        client = (clients or {}).get(name)
        if client is None:
            url = rpc_url(c)
            if not url:
                print(f"[{name}] mangler RPC ({c.get('rpc_env')}) – hopper over")
                continue
            client = evm.EvmClient(url, int(c.get("max_log_range", 2000)))
        try:
            head = client.head()
            cur = state["cursor"].get(name)
            if cur is None:                      # warm-up: start from now
                state["cursor"][name] = head
                continue
            frm = max(cur + 1, head - MAX_CATCHUP_BLOCKS)
            if frm > head:
                continue
            logs = evm.incoming_transfers(client, list(wallets), frm, head)
            pairs = {(l["transactionHash"], evm.unpad(l["topics"][2]), int(l["blockNumber"], 16)) for l in logs}
            for txh, w, blk in sorted(pairs, key=lambda x: x[2])[:MAX_RECEIPTS_PER_CHAIN]:
                rc = client.receipt(txh)
                if rc.get("status") not in (None, "0x1"):
                    continue
                for tok in evm.buys_from_receipt(rc, w, set()):
                    for clan in wallets.get(w, []):
                        buys.append(asdict(Buy(w, clan, f"{name}:{tok}", client.block_ts(blk), txh)))
            state["cursor"][name] = head
        except Exception as e:
            errors += 1
            print(f"[{name}] {e}")
    return buys, errors


# ---------- core ----------
def poll(cfg: dict, now: int | None = None, clients: dict | None = None) -> dict:
    now = now or int(time.time())
    state = load_json(STATE_F, {})
    state.setdefault("seen", {}), state.setdefault("buys", []), state.setdefault("last_alert", {})
    state.setdefault("cursor", {})
    alerts = load_json(ALERTS_F, [])
    wmap = wallet_clans(cfg)
    if not wmap:
        print("Ingen lommebøker ennå – legg inn under 'clans' eller kjør discover.")

    sb, se = poll_solana(cfg, state, wmap, now)
    eb, ee = poll_evm(cfg, state, wmap, now, clients)
    state["buys"] += sb + eb
    keep = max(int(cfg["signal"]["window_minutes"]) * 60, 7200)
    state["buys"] = [b for b in state["buys"] if b["ts"] >= now - keep]

    signals = detect([Buy(**b) for b in state["buys"]], now, cfg["signal"],
                     state["last_alert"], set(cfg.get("ignore_mints") or []))
    sent = blocked = 0
    by_chain: dict[str, list] = defaultdict(list)
    for s in signals:
        by_chain[split_key(s.mint)[0]].append(s)
    ignore_sym = {x.upper() for x in cfg["signal"].get("ignore_symbols") or []}
    scfg = cfg.get("safety") or {}
    for ch, sigs in by_chain.items():
        c = (cfg.get("chains") or {}).get(ch, {})
        try:
            info = prices.best_pairs(c.get("dexscreener", ch), [split_key(s.mint)[1] for s in sigs])
        except Exception as e:
            print(f"[dexscreener] {ch}: {e}")
            continue
        for s in sigs:
            tok = split_key(s.mint)[1]
            p = info.get(tok.lower() if tok.startswith("0x") else tok)
            if not p:
                print(f"[skip] {s.mint}: ingen handelspar på DexScreener ennå")
                continue
            if p["symbol"].upper() in ignore_sym:
                state["last_alert"][s.mint] = now
                continue
            auth = None
            if c.get("kind") == "solana" and os.environ.get("HELIUS_API_KEY"):
                try:
                    auth = solana.mint_authorities(os.environ["HELIUS_API_KEY"], tok)
                except Exception as e:
                    print(f"[safety] {tok[:6]}…: {e}")
            gp = safety.goplus_token(c.get("kind", ""), c.get("goplus"), tok) \
                if (c.get("kind") == "solana" or c.get("goplus")) else None
            level, reasons = safety.assess(p, now, scfg, auth if c.get("kind") == "solana" else None, gp)
            a = {
                "id": f"{tok[:8]}-{now}", "detected_ts": now, "chain": ch, "token": tok, "mint": s.mint,
                "kind": s.kind, "clans": s.clans, "total_wallets": s.total_wallets, "wallets": s.wallets,
                "first_buy_ts": s.first_buy_ts, "last_buy_ts": s.last_buy_ts,
                "entry_price": p["price_usd"], "liquidity_usd": p["liquidity_usd"], "fdv": p["fdv"],
                "symbol": p["symbol"], "pair_created_at": p["pair_created_at"], "url": p["url"],
                "safety": level, "safety_reasons": reasons, "results": {},
            }
            alerts.append(a)
            state["last_alert"][s.mint] = now
            if level == "red" and not scfg.get("alert_on_red"):
                blocked += 1
                print(f"[blokkert] {p['symbol']} ({ch}): {'; '.join(reasons)}")
                continue
            telegram.send(alert_text(a))
            sent += 1

    scored = evaluate(cfg, alerts, now)
    save_json(STATE_F, state)
    save_json(ALERTS_F, alerts)
    summary = {"wallets": len(wmap), "errors": se + ee, "new_buys": len(sb) + len(eb),
               "alerts_sent": sent, "blocked": blocked, "results_scored": scored}
    print(json.dumps(summary))
    return summary


def evaluate(cfg: dict, alerts: list[dict], now: int) -> int:
    hs = [int(h) for h in cfg["measure"]["horizons_hours"]]
    due = [(a, due_horizons(a, now, hs)) for a in alerts]
    due = [(a, h) for a, h in due if h]
    if not due:
        return 0
    c = cfg["costs"]
    n = 0
    by_chain: dict[str, list] = defaultdict(list)
    for a, h in due:
        by_chain[a.get("chain", "solana")].append((a, h))
    for ch, items in by_chain.items():
        dex = ((cfg.get("chains") or {}).get(ch) or {}).get("dexscreener", ch)
        try:
            info = prices.best_pairs(dex, sorted({a.get("token", a.get("mint")) for a, _ in items}))
        except Exception as e:
            print(f"[dexscreener] {e} – prøver igjen neste runde")
            continue
        for a, hours in items:
            tok = a.get("token", a.get("mint"))
            p = info.get(tok.lower() if tok.startswith("0x") else tok)
            exit_price = p["price_usd"] if p else 0.0   # no pair left = treat as rug (-100 %)
            for h in hours:
                a["results"][str(h)] = {
                    "price": exit_price, "ts": now, "missing": p is None,
                    "net": net_return(a["entry_price"], exit_price, c["fee_pct"], c["slippage_pct"]),
                    "raw": exit_price / a["entry_price"] - 1,
                }
                n += 1
    return n


def report(cfg: dict, now: int | None = None) -> str:
    now = now or int(time.time())
    alerts = load_json(ALERTS_F, [])
    hs = [int(h) for h in cfg["measure"]["horizons_hours"]]
    min_n = int(cfg["measure"]["min_alerts_before_verdict"])
    c = cfg["costs"]
    sent = [a for a in alerts if a.get("safety") != "red"]
    red = [a for a in alerts if a.get("safety") == "red"]
    last24 = [a for a in alerts if a["detected_ts"] >= now - 86400]

    lines = ["📊 KLAN-RADAR – daglig rapport",
             f"Signaler siste døgn: {len(last24)} · totalt: {len(alerts)} ({len(red)} stoppet av scam-filteret)",
             f"(Etter {c['fee_pct']} % gebyr + {c['slippage_pct']} % slippage hver vei)", ""]
    for h in hs:
        card = scorecard(sent, h)
        label = f"{h} t" if h < 24 else f"{h // 24} d"
        if not card:
            lines.append(f"⏱ {label}: ingen målinger ennå")
            continue
        lines.append(
            f"⏱ {label} (n={card['n']}): treff {card['win_rate'] * 100:.0f} % · "
            f"median {pct(card['median'])} · snitt {pct(card['mean'])}\n"
            f"    beste {pct(card['best'])} · verste {pct(card['worst'])} · rugs {card['rugs']}")

    # Judge on 24 h once there is data; until then on the longest horizon measured so far.
    measured = [h for h in hs if scorecard(alerts, h)]
    main_h = 24 if 24 in measured else (max(measured) if measured else (24 if 24 in hs else hs[0]))
    rc = scorecard(red, main_h)
    if rc:
        lines.append(f"🔴 Stoppede ({main_h} t, n={rc['n']}): median {pct(rc['median'])}, rugs {rc['rugs']} "
                     f"– {'filteret ser ut til å treffe' if rc['median'] < 0 else 'filteret stoppet vinnere – vurder å justere'}")

    def breakdown(title, keyf):
        groups: dict[str, list] = defaultdict(list)
        for a in sent:
            for k in keyf(a):
                groups[k].append(a)
        rows = []
        for k, al in groups.items():
            card = scorecard(al, main_h)
            if card:
                rows.append((card["median"], f"  • {k}: n={card['n']}, median {pct(card['median'])}, "
                                             f"treff {card['win_rate'] * 100:.0f} %"))
        return (["", f"{title} ({main_h} t):"] + [r for _, r in sorted(rows, reverse=True)]) if rows else []

    lines += breakdown("Per kjede", lambda a: [a.get("chain", "solana")])
    lines += breakdown("Per gruppe", lambda a: list(a["clans"]))
    lines += ["", "Konklusjon: " + verdict(scorecard(sent, main_h), min_n)]
    text = "\n".join(lines)
    telegram.send(text)
    return text


# ---------- discover ----------
def run_discover(cfg: dict, clients: dict | None = None, now: int | None = None) -> dict:
    now = now or int(time.time())
    d = cfg.get("discover") or {}
    key = os.environ.get("HELIUS_API_KEY")
    seeds: dict[str, set[str]] = defaultdict(set)
    for s in d.get("seed_tokens") or []:
        ch, tok = split_key(s)
        seeds[ch].add(tok)
    for name, c in chains(cfg).items():
        if d.get("auto_seeds") and c.get("geckoterminal"):
            try:
                seeds[name] |= set(disc.trending_seeds(c["geckoterminal"], float(d.get("min_gain_pct", 100)),
                                                       float(d.get("min_liquidity_usd", 50000))))
            except Exception as e:
                print(f"[discover] trending {name}: {e}")

    out_groups, smart, log = [], {}, []
    for name, toks in seeds.items():
        c = (cfg.get("chains") or {}).get(name) or {}
        if not c.get("enabled") or not toks:
            continue
        early: dict[str, list[str]] = {}
        for tok in sorted(toks):
            try:
                if c.get("kind") == "solana":
                    if not key:
                        print("[discover] mangler HELIUS_API_KEY for Solana")
                        break
                    buyers = solana.early_buyers(key, tok, max_pages=int(d.get("solana_max_pages", 5)))
                else:
                    client = (clients or {}).get(name) or evm.EvmClient(rpc_url(c), int(c.get("max_log_range", 2000)))
                    info = prices.best_pairs(c.get("dexscreener", name), [tok]).get(tok.lower())
                    if not info or not (info.get("first_pair_created_at") or info.get("pair_created_at")):
                        log.append(f"{name}:{tok[:8]} ingen par-info")
                        continue
                    tr = evm.early_transfers(client, tok, int((info.get("first_pair_created_at") or info["pair_created_at"]) / 1000),
                                             int(d.get("evm_window_blocks", 20000)))
                    buyers = solana.receivers_excluding_distributors(tr)
                if buyers is None:
                    log.append(f"{name}:{tok[:8]} for mange transaksjoner – hoppet over")
                    continue
                early[tok] = buyers
            except Exception as e:
                log.append(f"{name}:{tok[:8]} feil: {e}")
        res = disc.cluster(early, int(d.get("min_hits", 2)), int(d.get("min_common", 2)),
                           int(d.get("min_group", 3)), first_n=int(d.get("first_n_buyers", 50)))
        for i, g in enumerate(res["groups"], 1):
            out_groups.append({"name": f"gruppe-{name}-{i}", "chain": name, **g})
        smart[name] = res["smart_wallets"][:50]
        log.append(f"{name}: {len(early)} vinnere skannet, {res['candidates']} kandidater, "
                   f"{len(res['groups'])} grupper")
    result = {"created": now, "groups": out_groups, "smart_wallets": smart, "log": log}
    save_json(GROUPS_F, result)
    txt = ["🧭 KLAN-RADAR – gruppe-finner", *log, ""]
    for g in out_groups[:10]:
        txt.append(f"• {g['name']}: {len(g['wallets'])} lommebøker, tidlig i {len(g['seeds'])} vinnere "
                   f"(samhold {g['strength']})")
    telegram.send("\n".join(txt))
    print("\n".join(txt))
    return result


def run_research(cfg: dict, solana_chain: bool = False) -> dict:
    from radar import research, research_sol
    r = dict(cfg["research_solana"], chain="solana") if solana_chain else cfg["research"]
    url = os.environ.get("RESEARCH_RPC_URL") or r.get("rpc_default")
    lines: list[str] = []

    def log(msg):
        print(msg, flush=True)
        lines.append(msg)

    if solana_chain:
        key = os.environ.get("HELIUS_API_KEY")
        if not key:
            sys.exit("Mangler HELIUS_API_KEY (GitHub-secret i dette repoet).")
        res = research_sol.run(cfg, key, log)
    else:
        res = research.run(cfg, url, log)
    res["log"] = lines
    save_json(DATA / f"research-{r['chain']}.json", res)
    fmt = lambda s: (f"n={s['n']} median {pct(s['median'])} treff {s['win'] * 100:.0f} % "
                     f"2x {s['2x'] * 100:.0f} % rug {s['rug'] * 100:.0f} %") if s.get("n") else "n=0"
    txt = ["🔬 KLAN-RADAR research (" + r["chain"] + ")", *lines[:4], ""]
    for k, v in res["by_k"].items():
        txt.append(f"k={k} smarte kjøpere: {v['signals']} signaler · 24 t: {fmt(v['24h'])}")
    txt.append(f"Tilfeldige lanseringer · 24 t: {fmt(res['baseline_random_launch']['24h'])}")
    telegram.send("\n".join(txt))
    if res["smart"]:   # make the smart wallets a group the radar follows
        g = load_json(GROUPS_F, {"groups": []})
        g["groups"] = [x for x in g.get("groups", []) if x.get("name") != f"smart-{r['chain']}"]
        g["groups"].append({"name": f"smart-{r['chain']}", "chain": r["chain"], "wallets": res["smart"],
                            "seeds": [], "strength": None})
        save_json(GROUPS_F, g)
    return res


def run_collect(cfg: dict, analyze_only: bool = False) -> dict:
    from radar import collector, research_sol, sol_raw
    f = DATA / "universe-solana.json"
    u = load_json(f, {"pools": {}})
    if not analyze_only:
        key = os.environ.get("HELIUS_API_KEY")
        if not key:
            sys.exit("Mangler HELIUS_API_KEY (GitHub-secret i dette repoet).")
        collector.collect(u, research_sol.Gecko(), sol_raw.Helius(key), cfg)
        save_json(f, u)
    res = collector.analyze(u, cfg)
    save_json(DATA / "collect-analysis.json", res)
    if not res["ready"]:
        print(f"Samler fortsatt: {res['coins']}/{res['need']} coins med kjøpere og prisforløp.")
    if analyze_only or res["ready"]:
        fmt = lambda v: (f"{v['signals']} signaler, vinner-andel {v['hit_peak'] * 100:.0f} %, median 24 t "
                         f"{v['median_24h'] * 100:+.0f} %") if v.get("signals") else "0 signaler"
        lines = ["🧪 KLAN-RADAR fremtidstest (Solana)"]
        if res["ready"]:
            b = res["baseline_test"]
            lines += [f"Coins: {res['coins']} (trening {res['train']}, test {res['test']}), "
                      f"smarte lommebøker: {len(res['smart'])}",
                      *[f"k={k}: {fmt(v)}" for k, v in res["by_k"].items()],
                      f"Alle test-coins: vinner-andel {b['hit_peak'] * 100:.0f} %, median 24 t "
                      f"{(b['median_24h'] or 0) * 100:+.0f} %"]
        else:
            lines.append(f"Samler fortsatt: {res['coins']}/{res['need']} coins.")
        telegram.send("\n".join(lines))
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["poll", "loop", "report", "discover", "research", "research-solana", "collect", "collect-analyze", "test-telegram", "probe-sol", "copytrade", "coinfeat", "coinfeat-prices", "surge-collect", "surge-cg", "revival", "dipbot", "dipbot5", "callouts", "majors", "winwallets"])
    ap.add_argument("--every", type=int, default=60, help="sekunder mellom runder (loop)")
    args = ap.parse_args()
    cfg = load_cfg()
    if args.cmd == "poll":
        poll(cfg)
    elif args.cmd == "loop":
        while True:
            try:
                poll(load_cfg())
            except Exception as e:
                print(f"[loop] runde feilet: {e}")
            time.sleep(args.every)
    elif args.cmd == "report":
        report(cfg)
    elif args.cmd == "discover":
        run_discover(cfg)
    elif args.cmd == "research":
        run_research(cfg)
    elif args.cmd == "winwallets":
        from radar import winwallets
        winwallets.run(os.environ["HELIUS_API_KEY"])
    elif args.cmd == "majors":
        from radar import majors
        majors.run()
    elif args.cmd == "callouts":
        from radar import callouts
        callouts.run(20 if os.environ.get("DRY_RUN") else 300)
    elif args.cmd in ("dipbot", "dipbot5"):
        from radar import dipbot
        if args.cmd == "dipbot5":
            cfg["dipbot"] = cfg["dipbot5"]
        if os.environ.get("DRY_RUN"):
            cfg["dipbot"]["budget_min"] = 6
            cfg["dipbot"]["sample"] = 60
            cfg["dipbot"]["path"] = "data/dipbot-dry2.json.gz"
        dipbot.run(cfg, os.environ["HELIUS_API_KEY"])
    elif args.cmd == "revival":
        from radar import revival
        revival.run(cfg, os.environ["HELIUS_API_KEY"])
    elif args.cmd == "surge-cg":
        from radar import surge_cg
        surge_cg.run(cfg)
    elif args.cmd == "surge-collect":
        from radar import surge
        surge.run(cfg)
    elif args.cmd == "coinfeat-prices":
        from radar import coinfeat_prices
        coinfeat_prices.run()
    elif args.cmd == "coinfeat":
        from radar import coinfeat_sol
        lines = []
        def log(m):
            print(m, flush=True); lines.append(m)
        res = coinfeat_sol.run(cfg, os.environ["HELIUS_API_KEY"], log)
        res["log"] = lines
        Path("data").mkdir(exist_ok=True)
        Path("data/coinfeat-solana.json").write_text(json.dumps(res))
    elif args.cmd == "copytrade":
        from radar import copytrade_sol
        lines = []
        def log(m):
            print(m, flush=True); lines.append(m)
        res = copytrade_sol.run(cfg, os.environ["HELIUS_API_KEY"], log)
        res["log"] = lines
        Path("data").mkdir(exist_ok=True)
        Path("data/copytrade-solana.json").write_text(json.dumps(res, indent=1))
    elif args.cmd == "probe-sol":
        from radar import probe_sol
        probe_sol.run(os.environ["HELIUS_API_KEY"])
    elif args.cmd == "research-solana":
        run_research(cfg, solana_chain=True)
    elif args.cmd in ("collect", "collect-analyze"):
        run_collect(cfg, analyze_only=args.cmd == "collect-analyze")
    else:
        ok = telegram.send("✅ KLAN-RADAR er koblet til Telegram.")
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
