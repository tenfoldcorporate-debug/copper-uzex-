#!/usr/bin/env python3
"""Daily update of cathode copper prices from UZEX (Uzbek Commodity Exchange).

Sources (public pages):
  - Deals register:  https://uzex.uz/Trade/List          (product "Медь катодная")
  - Weekly quotes:   https://uzex.uz/WeeklyQuotes        (row "Мis katodi")
  - USD/CNY rates:   https://cbu.uz/ru/arkhiv-kursov-valyut/json/

Appends new rows to data/deals.json, data/weekly.json, data/rates.json.
Existing rows are never changed. Run: python scripts/update.py
"""
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "ru,uz;q=0.9,en;q=0.8",
}
TIMEOUT = 60

# Cathode copper only: not wire rod (катанка), anodes, sulphate (купорос).
CATHODE = re.compile(r"(м[еe]дь\s+катодн|катодн\w*\s+м[еe]дь|m[iи]s\s+katod|м[iи]s\s+katod|copper\s+cathode)", re.I)
EXCLUDE = re.compile(r"(катанк|katank|анод|anod|купорос|kuporos|проволок|sim\b)", re.I)


def log(*a):
    print(*a, file=sys.stderr)


def load(name):
    p = DATA / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def save(name, rows, key):
    rows = sorted(rows, key=lambda r: str(r[key]))
    (DATA / name).write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def num(text):
    """'157 465 708,98' / '777971623.3000' / '-1 516 919,38' -> float."""
    t = str(text).replace("\xa0", " ").strip()
    t = re.sub(r"[^\d,.\-]", "", t)
    if not t or t in "-.,":
        return None
    if "," in t and "." in t:
        t = t.replace(",", "") if t.rfind(".") > t.rfind(",") else t.replace(".", "").replace(",", ".")
    elif "," in t:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def iso(text):
    m = re.search(r"(\d{2})[./](\d{2})[./](\d{4})", str(text))
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", str(text))
    return m.group(0) if m else None


def get(url):
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.text


def tables(html):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for tb in soup.find_all("table"):
        head = [th.get_text(" ", strip=True) for th in tb.find_all("th")]
        rows = []
        for tr in tb.find_all("tr"):
            tds = tr.find_all("td")
            if tds:
                rows.append([td.get_text(" ", strip=True) for td in tds])
        if rows:
            out.append((head, rows))
    return out


def col(head, *keys, default=None):
    for i, h in enumerate(head):
        hl = h.lower()
        if any(k in hl for k in keys):
            return i
    return default


# ---------------------------------------------------------------- deals
def parse_deals(html):
    found = []
    for head, rows in tables(html):
        # Register columns: date, deal no., price (so'm), contract no., product, quantity, unit, type, status
        i_date = col(head, "sana", "дата", "date", default=0)
        i_sum = col(head, "narx", "цена", "стоим", "price", default=2)
        i_con = col(head, "shartnoma №", "shartnoma no", "договор", "контракт", "contract no", default=3)
        i_prod = col(head, "markasi", "товар", "наимен", "product", default=4)
        i_qty = col(head, "miqdor", "колич", "quantity", default=5)
        i_unit = col(head, "birlig", "единиц", "unit", default=6)
        for r in rows:
            if len(r) <= max(i_date, i_sum, i_con, i_prod, i_qty, i_unit):
                continue
            prod = r[i_prod]
            if not CATHODE.search(prod) or EXCLUDE.search(prod):
                continue
            d, total, qty = iso(r[i_date]), num(r[i_sum]), num(r[i_qty])
            if not d or not total or not qty:
                continue
            unit = r[i_unit].lower()
            qty_t = qty / 1000 if ("кг" in unit or "килограмм" in unit or "kg" in unit or "kilogramm" in unit) else qty
            contract = re.sub(r"\s+", "", r[i_con]) or "0"
            found.append({
                "id": f"{d}-{contract}-{int(total)}",
                "date": d, "contract": contract, "qty_t": round(qty_t, 6),
                "total_uzs": round(total, 2), "product": prod,
            })
    return found


def update_deals():
    rows = load("deals.json")
    have = {r["id"] for r in rows}
    added = 0
    oldest_needed = (date.today() - timedelta(days=3)).isoformat()
    for page in (1, 2, 3):
        url = f"https://uzex.uz/Trade/List?page={page}&status=1&length=1000"
        try:
            html = get(url)
        except Exception as e:  # noqa: BLE001
            log("deals: cannot read", url, e)
            break
        for d in parse_deals(html):
            if d["id"] not in have:
                rows.append(d); have.add(d["id"]); added += 1
        dates = [iso(x) for x in re.findall(r"\d{2}/\d{2}/\d{4}", html)]
        dates = [x for x in dates if x]
        if not dates or min(dates) < oldest_needed:
            break
    save("deals.json", rows, "id")
    log(f"deals: +{added}")
    return added


# ---------------------------------------------------------------- weekly
def update_weekly():
    rows = load("weekly.json")
    have = {r["week_start"] for r in rows}
    try:
        html = get("https://uzex.uz/WeeklyQuotes?page=1&length=1000")
    except Exception as e:  # noqa: BLE001
        log("weekly: cannot read", e)
        return 0
    added = 0
    for head, trs in tables(html):
        for r in trs:
            name = next((c for c in r if re.search(r"[mм]is\s+katodi", c, re.I)), None)
            if not name or EXCLUDE.search(name):
                continue
            nums = [num(c) for c in r]
            dates = [iso(c) for c in r if iso(c)]
            # columns: №, name, current price, change, change %, start, end
            i = r.index(name)
            price = num(r[i + 1]) if len(r) > i + 1 else None
            change = num(r[i + 2]) if len(r) > i + 2 else None
            if not price or len(dates) < 2:
                continue
            start, end = dates[-2], dates[-1]
            if start not in have:
                rows.append({"week_start": start, "week_end": end, "price_uzs_t": price, "change_uzs_t": change})
                have.add(start); added += 1
    save("weekly.json", rows, "week_start")
    log(f"weekly: +{added}")
    return added


# ---------------------------------------------------------------- CBU rates
def update_rates():
    """Official CBU rates of USD and CNY to UZS (the rate's own effective date)."""
    rows = load("rates.json")
    by_date = {r["date"]: r for r in rows}
    try:
        r = requests.get("https://cbu.uz/ru/arkhiv-kursov-valyut/json/", headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
    except Exception as e:  # noqa: BLE001
        log("rates: cannot read", e)
        return 0
    added = 0
    for x in data if isinstance(data, list) else [data]:
        ccy = str(x.get("Ccy"))
        if ccy not in ("USD", "CNY"):
            continue
        d, rate = iso(x.get("Date")), num(x.get("Rate"))
        nominal = num(x.get("Nominal")) or 1
        if not d or not rate:
            continue
        key = "usd_uzs" if ccy == "USD" else "cny_uzs"
        row = by_date.setdefault(d, {"date": d})
        if key not in row:
            row[key] = round(rate / nominal, 4); added += 1
    save("rates.json", list(by_date.values()), "date")
    log(f"rates: +{added}")
    return added


if __name__ == "__main__":
    update_deals()
    update_weekly()
    update_rates()
    (DATA / "updated.json").write_text(
        json.dumps({"checked_at": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n", encoding="utf-8")
