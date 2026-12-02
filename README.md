# KLAN-RADAR v2 📡

Målebot for samordnede tidlige kjøp på **Solana, Elysium, Robinhood Chain, Base og BNB**. Den **handler aldri**. Den gjør tre ting:

1. **Finner grupper.** Gruppe-finneren ser på coins som allerede har gått mye opp, og finner lommebøkene som kjøpte dem *tidlig*. Lommebøker som gang på gang var tidlig i de samme vinnerne, blir en gruppe, altså din egen «clan». Den kjører hver morgen.
2. **Varsler** på Telegram når flere i samme gruppe, eller flere grupper, kjøper samme coin innen 60 min. Varselet viser hvilken kjede det gjelder, hvor langt bak du er og hva scam-filteret fant.
3. **Måler** hvert varsel etter 1 t, 24 t og 7 d, *etter* gebyr og slippage. Hver morgen kl. 08 får du en rapport per kjede og per gruppe, og en konklusjon.

Alt bygger på offentlige on-chain-data. Den bruker ikke Fomo, så kontoen din er ikke i fare.

## Scam-filter

Hver coin får grønt, gult eller rødt før den gir varsel.

**Rødt (ingen varsel, men den måles likevel):**
- likviditet under $20k
- mange kjøp og null salg (mulig honeypot)
- utvikleren kan fryse tokens (Solana)
- GoPlus finner honeypot, skatt over 10 % eller at eieren kan endre saldoer

**Gult (varsel med advarsel):**
- tynn likviditet sammenlignet med verdien
- under 15 min gammel
- allerede over +300 % siste time
- utvikleren kan lage flere tokens
- kontrakten er ikke sikkerhetssjekket

GoPlus dekker trolig ikke Elysium og Robinhood ennå. Coins der blir derfor alltid minst **gule**, med merknaden «ikke sikkerhetssjekket». Grønt betyr bare at boten ikke fant røde flagg. Det er ingen garanti.

Rapporten viser også hvordan de **stoppede** coinene gikk. Slik ser du om filteret stopper scams eller vinnere.

## Oppsett (ca. 20 min)

**1. Nøkler** (alle gratis):
- **Helius** (helius.dev) for Solana.
- **Alchemy** (alchemy.com): opprett én app og kopier RPC-URL-ene for *Elysium Mainnet* og *Robinhood Chain Mainnet*. Robinhood har også en offentlig RPC som brukes hvis du lar den stå tom.
- **Telegram:** `TELEGRAM_BOT_TOKEN` og `TELEGRAM_CHAT_ID`.

**2. GitHub-secrets** (*Settings → Secrets and variables → Actions*):
`HELIUS_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ELYSIUM_RPC_URL`, eventuelt `ROBINHOOD_RPC_URL`, `BASE_RPC_URL` og `BSC_RPC_URL`.

> **Offentlig eller privat repo?** Boten kjører hvert 5. minutt. Det bruker opp gratiskvoten for private repoer. I offentlige repoer er det gratis, og secrets er fortsatt skjult. Vil du ha det privat, kjør `python main.py loop --every 60` på en VPS (50–70 kr/mnd). Det er også raskere.

**3. Start:**
- Gå til *Actions → klan-radar → Run workflow*, skriv `discover` og kjør. Da lages de første gruppene.
- Deretter går alt automatisk.
- Den første runden på hver kjede er oppvarming. Boten varsler ikke om gamle kjøp.

## Backtest: finnes det et treffsikkert mønster?

To kommandoer tester strategien på historiske data *før* du stoler på den. Du kjører dem fra *Actions → Run workflow*:

- `research` er for **Elysium**. Den trenger ingen nøkler og leser alt direkte fra kjeden, også coins som døde.
- `research-solana` er for **Solana**. Den trenger `HELIUS_API_KEY` som secret i *dette* repoet. Prisene hentes fra GeckoTerminal.

Begge gjør det samme:
1. **Trening:** De finner lommebøker som var tidlig ute i flere vinnere i treningsperioden.
2. **Scoring:** De scorer *alle* kjøpene til disse lommebøkene, også tapene, og fjerner boter.
3. **Test:** De tester signalet «k smarte lommebøker kjøper samme coin» på en senere periode modellen ikke har sett, og sammenligner med tilfeldige lanseringer.

Resultatet kommer på Telegram og i `data/research-<kjede>.json`. Lommebøkene som består, følges automatisk av radaren som gruppen `smart-<kjede>`.
En kjøring kan ta 1–4 timer, fordi API-ene har hastighetsgrenser.

## Fremtidstest på Solana (kjører automatisk hver 6. time)

`collect` registrerer nye Solana-coins fra GeckoTerminal, både vinnere og tapere. Den gjør tre ting:
- lagrer de første kjøperne mens coinen er fersk
- fører prisforløpet de første 24 timene
- tar med coins som dør, så resultatet ikke bare bygger på de som overlevde

Når det finnes minst 600 coins med data (om rundt 1–2 uker), kjører du `collect-analyze`. Den finner lommebøker i den eldste delen av dataene og tester dem på den nyeste. Kostnad: rundt 8 GitHub-minutter og noen tusen Helius-kreditter per kjøring.

## Gi gruppe-finneren gode vinnere

Gruppe-finneren blir bare så god som vinnerne den får:
- **Solana, Base og BNB:** Den henter vinnere selv fra GeckoTerminal trending (+100 % siste døgn, minst $50k likviditet).
- **Elysium og Robinhood:** Legg inn vinnere selv under `discover.seed_tokens`, for eksempel `"elysium:0xABC…"`. Ta coins du *vet* gikk mye opp, gjerne 5–20 stykker. Flere vinnere gir sikrere grupper.

## Justere

Alt styres i `config.yaml`:

| Innstilling | Standard | Betyr |
|---|---|---|
| `chains.*.enabled` | Solana, Elysium, Robinhood på | Hvilke kjeder som følges |
| `min_wallets_same_clan` | 3 | Antall i samme gruppe som må kjøpe |
| `min_clans` | 2 | Eller så mange ulike grupper |
| `window_minutes` | 60 | Innenfor hvor lang tid |
| `safety.min_liquidity_usd` | 20 000 | Under dette = rødt |
| `discover.min_hits` / `min_common` | 2 / 2 | Hvor streng gruppe-finneren er |
| `fee_pct` / `slippage_pct` | 0,5 / 2,0 | Kostnad hver vei |

## Slik leser du rapporten

- **Median** er det et *typisk* varsel ga. Snittet dras opp av noen få store vinnere.
- **Rugs** er coins der handelsparet har forsvunnet. De regnes som −100 %.
- **«Første kjøp: for X min siden»** viser hvor langt bak gruppen du er. Er det ofte over 15–20 min, er du for sent ute med GitHub Actions. Da bør du flytte til en VPS.

## Begrensninger (ærlig)

- **Ikke testet mot ekte data:** Logikken er testet med simulerte kjeder (33 tester), men ikke mot ekte Elysium- eller Robinhood-data. Den første ekte kjøringen er den reelle sjekken. Se loggen i Actions.
- **DexScreener-ID for Robinhood:** `robinhood` er ikke bekreftet. Får du «ingen handelspar», sjekk riktig ID på dexscreener.com.
- **Smarte lommebøker:** Kjøp med native coin via smarte lommebøker (ERC-4337) fanges opp. Andre helt spesielle lommebok-typer kan bli oversett.
- **Ingen kopiering:** Gruppene er lommebøker som *har* vært tidlige. Det er ingen garanti for at de fortsetter, og noen kan være innsidere som selger til følgerne sine. Det er derfor boten måler før du bruker ekte penger.

## Filer

```
config.yaml            innstillinger, kjeder, clans
main.py                poll / loop / discover / report / test-telegram
radar/solana.py        Solana-kjøp, tidlige kjøpere, mint/freeze-sjekk (Helius)
radar/evm.py           EVM-kjøp og tidlige kjøpere via vanlig RPC (Elysium, Robinhood, Base, BNB)
radar/discover.py      gruppe-finneren
radar/safety.py        scam-filteret
radar/detector.py      finner felles kjøp
radar/prices.py        pris, likviditet og handelsaktivitet (DexScreener)
radar/measure.py       avkastning etter kostnader og konklusjon
data/                  tilstand, grupper og varsel-logg (oppdateres automatisk)
tests/                 33 tester: python -m pytest
```
