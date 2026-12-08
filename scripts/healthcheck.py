"""Hlídání statistik: běží web, jsou data čerstvá a vrací ČTÚ pořád CSV v očekávaném tvaru?

    python3 scripts/healthcheck.py [--push URL]

Bez závislostí (jen standardní knihovna), pouští se z cronu na serveru, např. každou hodinu:

    17 * * * * python3 /root/ctu-ham-stats/scripts/healthcheck.py --push "$(cat /root/ctu-ham-stats/.healthcheck-push)"

S --push pošle výsledek do Uptime Kuma (monitor typu Push): status=up, nebo status=down se zprávou, co
selhalo. Když skript neodešle nic vůbec (server stojí, cron neběží), Kuma ohlásí výpadek sama po uplynutí
intervalu monitoru. Návratový kód: 0 vše v pořádku, 1 něco selhalo.

Kontroly:
1. web: /api/summary veřejné adresy odpovídá JSONem;
2. čerstvost: poslední stažení dat (fetched_at) není starší než MAX_AGE_HOURS (stahuje se v 6:00 a 14:00,
   jedno vynechané stažení se ještě toleruje);
3. zdroj: adresa ČTÚ (CTU_CSV_URL, stejná jako v aplikaci) vrací CSV s očekávanou hlavičkou a rozumným
   počtem řádků – zachytí přesun exportu (HTML přesměrování místo CSV) i změnu sloupců dřív, než ingest
   selže.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request

SITE = os.getenv("HEALTHCHECK_SITE", "https://stats.ok1sim.cz")
CSV_URL = os.getenv(
    "CTU_CSV_URL",
    "https://ctu.gov.cz/vyhledavaci-databaze/"
    "databaze-pridelenych-radiovych-kmitoctu-podle-vydanych-pridelu-a-individualnich-opravneni/"
    "amateri/export/csv?db_sluzby=1&use_pager=0",
)
HEADER = 'ID,"Volací značka","Číslo reference","Platnost do"'
MIN_ROWS = 4000
MAX_AGE_HOURS = 26
TIMEOUT = 60
AGENT = "ctu-ham-stats healthcheck"


def get(url: str) -> tuple[int, str, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 - pevné https adresy
        return resp.status, resp.headers.get("Content-Type", ""), resp.read()


def check_site(now: dt.datetime) -> list[str]:
    try:
        status, _ctype, body = get(f"{SITE}/api/summary")
        data = json.loads(body)
    except Exception as err:  # noqa: BLE001
        return [f"web nedostupný ({err})"]
    if status != 200 or not isinstance(data, dict):
        return [f"web vrací {status}"]
    fetched = data.get("fetched_at")
    try:
        when = dt.datetime.fromisoformat(str(fetched))
    except ValueError:
        return [f"neznámé datum stažení ({fetched!r})"]
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    hours = (now - when).total_seconds() / 3600
    if hours > MAX_AGE_HOURS:
        return [f"data stará {hours:.0f} h (stažena {when:%d. %m. %H:%M} UTC)"]
    return []


def check_source() -> list[str]:
    try:
        status, ctype, body = get(CSV_URL)
    except Exception as err:  # noqa: BLE001
        return [f"ČTÚ nedostupné ({err})"]
    text = body.decode("utf-8-sig", "replace")
    first = text.split("\n", 1)[0].strip()
    problems = []
    if status != 200:
        problems.append(f"ČTÚ vrací {status}")
    if "csv" not in ctype.lower() or first.lower().startswith("<!doctype") or first.startswith("<"):
        problems.append(f"ČTÚ nevrací CSV ({ctype or 'bez typu'}) – změnila se adresa exportu?")
    elif first != HEADER:
        problems.append(f"ČTÚ změnilo sloupce CSV: {first[:120]}")
    else:
        rows = text.count("\n")
        if rows < MIN_ROWS:
            problems.append(f"ČTÚ CSV má jen {rows} řádků")
    return problems


def push(url: str, problems: list[str]) -> None:
    msg = "; ".join(problems) if problems else "OK"
    query = urllib.parse.urlencode({"status": "down" if problems else "up", "msg": msg[:250], "ping": ""})
    get(f"{url.split('?', 1)[0]}?{query}")  # Kuma's own ?status=up&msg=OK&ping= replaced


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--push", help="push URL monitoru v Uptime Kuma (bez parametrů)")
    args = parser.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)
    problems = check_site(now) + check_source()
    print("OK" if not problems else "\n".join(problems))
    if args.push:
        try:
            push(args.push, problems)
        except Exception as err:  # noqa: BLE001
            print(f"push selhal: {err}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
