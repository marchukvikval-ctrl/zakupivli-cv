#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Автономний щоденний збір публічних закупівель Prozorro (Чернівецька область)
для PWA «Радар-CV» (https://marchukvikval-ctrl.github.io/zakupivli-cv/).

Особливості:
- Використовує лише стандартну бібліотеку Python 3.12 (нуль зовнішніх залежностей).
- Працює з офіційним відкритим API: https://public-api.prozorro.gov.ua/api/2.5/tenders
- Строгий OPSEC: особисті телефони та email-адреси учасників НЕ записуються у публічні файли
  (зберігається лише числовий індикатор sharedCount).
- Веде архів data/history/YYYY-MM-DD.json та індекс data/dates.json (до 90 днів).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

API_BASE = "https://public-api.prozorro.gov.ua/api/2.5"
KYIV_TZ = ZoneInfo("Europe/Kyiv")
USER_AGENT = "RadarCV-ProzorroMonitor/2.0 (+public-open-data)"

REGION_TOKENS = (
    "чернівецька", "чернівецької", "чернівецькій", "чернівці", "м. чернівці",
    "сторожинець", "сокирян", "хотин", "кельмен", "новоселиц", "кіцман",
    "заставн", "вижниц", "путил", "глибок", "герца", "новодністровськ",
    "дністровський район", "вижницький район", "чернівецький район",
    "красноїльськ", "берегомет", "кострижівка", "вашківці", "неполоківці",
    "великий кучурів", "горішні шерівці", "мамаївці", "банилів", "бояни",
)

SECTOR_RULES = [
    ("Медична сфера", ("33",), ("медич", "лікарн", "лікарськ", "препарат", "фарм", "нсзу", "шмд", "діагност", "імплант")),
    ("ПКД / Будівництво", ("45", "71"), ("капітальний ремонт", "реконструкц", "нове будівництво", "пкд", "проєкт", "проектн", "кошторис", "технічний нагляд", "експертиз")),
    ("Лісова сфера", ("03", "77"), ("ліс", "дерев", "дрова", "лісоруб", "пиломатер")),
    ("Паливно-енергетична / Дороги", ("09", "44113"), ("бензин", "дизель", "палив", "газ природ", "електрична енерг", "асфальт", "дорог", "вулиц")),
    ("Харчування / Соціальна", ("15", "55"), ("харчуван", "продукт", "сніданок", "обід", "хліб", "м'яс", "м’яс", "молоч", "сир", "картопл")),
]

STATUS_UA = {
    "active.enquiries": "Період уточнень",
    "active.tendering": "Приймання пропозицій",
    "active.pre-qualification": "Прекваліфікація",
    "active.pre-qualification.stand-still": "Оскарження прекваліфікації",
    "active.auction": "Аукціон",
    "active.qualification": "Кваліфікація переможця",
    "active.qualification.stand-still": "Оскарження кваліфікації",
    "active.awarded": "Визначено переможця / очікує договір",
    "complete": "Завершена (договір укладено)",
    "cancelled": "Скасована",
    "unsuccessful": "Не відбулася",
}

METHOD_UA = {
    "reporting": "Звіт про договір (без аукціону)",
    "belowThreshold": "Спрощена / допорогова",
    "aboveThreshold": "Відкриті торги з особливостями",
    "aboveThresholdUA": "Відкриті торги (UA)",
    "aboveThresholdEU": "Відкриті торги (EU)",
    "negotiation": "Переговорна процедура",
    "negotiation.quick": "Скорочена переговорна",
    "priceQuotation": "Запит пропозицій постачальників",
    "closeFrameworkAgreementSelectionUA": "Відбір за рамковою угодою",
}

BID_STATUS_UA = {
    "active": "Активна",
    "pending": "На розгляді",
    "unsuccessful": "Відхилено",
    "invalid": "Недійсна",
    "deleted": "Видалена",
}


def fetch_json(url: str, retries: int = 3, timeout: int = 25) -> Optional[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * (attempt + 1))
                continue
            return None
        except Exception:
            time.sleep(1.0 * (attempt + 1))
    return None


def is_chernivtsi(buyer: dict) -> bool:
    addr = buyer.get("address") or {}
    parts = [
        str(addr.get("region") or ""),
        str(addr.get("locality") or ""),
        str(addr.get("streetAddress") or ""),
        str(buyer.get("name") or ""),
    ]
    txt = " ".join(parts).lower()
    if "чернівецьк" in txt or "чернівц" in txt:
        return True
    # Avoid false positives like "вул. Хотинська" in Kyiv: require region token or oblast match
    if any(k in str(addr.get("region") or "").lower() for k in ("чернів", "bukov", "буков")):
        return True
    return False


def norm_phone(p: str) -> str:
    d = "".join(ch for ch in str(p or "") if ch.isdigit())
    if len(d) == 10 and d.startswith("0"):
        d = "38" + d
    elif len(d) == 9:
        d = "380" + d
    if len(d) >= 10 and d not in ("380000000000", "380999999999", "380111111111", "2222222222"):
        return d
    return ""


def norm_email(e: str) -> str:
    s = str(e or "").strip().lower()
    if "@" in s and "." in s:
        return s
    return ""


def detect_sectors(cpv: str, title: str) -> List[str]:
    tl = (title or "").lower()
    out = []
    for label, prefixes, kws in SECTOR_RULES:
        if any(cpv.startswith(p) for p in prefixes) or any(k in tl for k in kws):
            out.append(label)
    return out


def compute_summary(detail: dict, buyer_counts: Counter, pair_counts: Counter) -> dict:
    tid = detail.get("tenderID") or detail.get("id") or ""
    status = detail.get("status") or ""
    method = detail.get("procurementMethodType") or ""
    title = (detail.get("title") or "").strip()
    pe = detail.get("procuringEntity") or {}
    buyer = (pe.get("name") or "").strip()
    edrpou = str((pe.get("identifier") or {}).get("id") or "").strip()
    loc = str((pe.get("address") or {}).get("locality") or (pe.get("address") or {}).get("region") or "").strip()

    items = detail.get("items") or []
    cpv = ""
    if items:
        cpv = str((items[0].get("classification") or {}).get("id") or "")
    cpv4 = cpv[:4]

    val = detail.get("value") or {}
    exp = float(val.get("amount") or 0.0)
    cur = str(val.get("currency") or "UAH")

    # Awards / winner
    awards = [a for a in (detail.get("awards") or []) if isinstance(a, dict)]
    active_awards = [a for a in awards if a.get("status") == "active"]
    top_award = active_awards[0] if active_awards else (awards[0] if awards else {})
    award_val = float((top_award.get("value") or {}).get("amount") or 0.0)
    sup0 = ((top_award.get("suppliers") or [{}])[0]) if top_award.get("suppliers") else {}
    winner = str(sup0.get("name") or "").strip()
    winner_id = str((sup0.get("identifier") or {}).get("id") or "").strip()

    # Contracts
    contracts = [c for c in (detail.get("contracts") or []) if isinstance(c, dict)]
    act_ctr = [c for c in contracts if c.get("status") in ("active", "pending")]
    top_ctr = act_ctr[0] if act_ctr else (contracts[0] if contracts else {})
    ctr_val = float((top_ctr.get("value") or {}).get("amount") or 0.0)

    # Contract changes & complaints
    changes_cnt = sum(len(c.get("changes") or []) for c in contracts)
    complaints_cnt = len(detail.get("complaints") or []) + sum(len(a.get("complaints") or []) for a in awards)

    # Participants (OPSEC: strip phones/emails, only count shared contacts!)
    bids = [b for b in (detail.get("bids") or []) if isinstance(b, dict)]
    phone_map: Dict[str, set] = defaultdict(set)
    email_map: Dict[str, set] = defaultdict(set)
    participants = []
    uniq_codes = set()
    award_by_bid = {a.get("bid_id"): a for a in awards if a.get("bid_id")}

    for b in bids:
        t0 = ((b.get("tenderers") or [{}])[0]) if b.get("tenderers") else {}
        sname = str(t0.get("name") or "").strip()
        scode = str((t0.get("identifier") or {}).get("id") or "").strip()
        if scode:
            uniq_codes.add(scode)
        cp = t0.get("contactPoint") or {}
        ph = norm_phone(cp.get("telephone") or "")
        em = norm_email(cp.get("email") or "")
        if ph and scode:
            phone_map[ph].add(scode)
        if em and scode:
            email_map[em].add(scode)

        bv = b.get("value") or {}
        price = float(bv.get("amount") or 0.0)
        disc_amt = round(exp - price, 2) if (exp > 0 and price > 0) else None
        disc_pct = round((exp - price) / exp * 100, 2) if (exp > 0 and price > 0) else None

        aw = award_by_bid.get(b.get("id"))
        if aw and aw.get("status") == "active":
            st_ua = "Переможець"
        elif aw and aw.get("status") == "unsuccessful":
            st_ua = "Відхилено (кваліфікація)"
        else:
            st_ua = BID_STATUS_UA.get(b.get("status") or "", b.get("status") or "")

        participants.append({
            "name": sname,
            "code": scode,
            "locality": str((t0.get("address") or {}).get("locality") or "").strip(),
            "price": price if price > 0 else None,
            "expected_base": exp if exp > 0 else None,
            "discount_amount": disc_amt,
            "discount_pct": disc_pct,
            "vat_included": bool(bv.get("valueAddedTaxIncluded")),
            "status_ua": st_ua,
        })

    if not participants and winner:
        eff_p = ctr_val or award_val
        disc_amt = round(exp - eff_p, 2) if (exp > 0 and eff_p > 0) else None
        disc_pct = round((exp - eff_p) / exp * 100, 2) if (exp > 0 and eff_p > 0) else None
        participants.append({
            "name": winner,
            "code": winner_id,
            "locality": str((sup0.get("address") or {}).get("locality") or "").strip(),
            "price": eff_p if eff_p > 0 else None,
            "expected_base": exp if exp > 0 else None,
            "discount_amount": disc_amt,
            "discount_pct": disc_pct,
            "vat_included": bool((top_ctr.get("value") or top_award.get("value") or {}).get("valueAddedTaxIncluded")),
            "status_ua": "Переможець",
        })
        if winner_id:
            uniq_codes.add(winner_id)

    shared_count = sum(1 for s in phone_map.values() if len(s) >= 2) + sum(1 for s in email_map.values() if len(s) >= 2)

    eff_amount = ctr_val or award_val or exp
    disc_amt_top = round(exp - (ctr_val or award_val), 2) if (exp > 0 and (ctr_val or award_val) > 0) else 0.0
    disc_pct_top = round(disc_amt_top / exp * 100, 2) if (exp > 0 and (ctr_val or award_val) > 0) else None

    sectors = detect_sectors(cpv, title)

    # Risk scoring (transparent, deterministic)
    score = 0
    reasons: List[str] = []
    if method == "reporting" and eff_amount >= 100_000:
        score += 3 if eff_amount >= 500_000 else 2
        reasons.append(f"Прямий договір без аукціону на {eff_amount:,.2f} {cur}.".replace(",", " "))
    if eff_amount >= 5_000_000:
        score += 3
        reasons.append(f"Дуже велика вартість закупівлі: {eff_amount:,.2f} {cur}.".replace(",", " "))
    elif eff_amount >= 1_000_000:
        score += 2
        reasons.append(f"Значна вартість закупівлі: {eff_amount:,.2f} {cur}.".replace(",", " "))
    elif eff_amount >= 200_000:
        score += 1
    if method != "reporting" and len(bids) == 1:
        score += 2
        reasons.append("Конкурентна процедура лише з 1 учасником.")
    if disc_pct_top is not None and method != "reporting":
        if disc_pct_top < 2.0 and eff_amount >= 200_000:
            score += 2
            reasons.append(f"Мінімальна знижка від очікуваної вартості: {disc_pct_top:.2f}%.")
        elif disc_pct_top >= 40.0 and eff_amount >= 200_000:
            score += 2
            reasons.append(f"Аномальне падіння ціни ({disc_pct_top:.2f}%) — ознака можливо завищеної очікуваної вартості.")
    if shared_count > 0:
        score += 4
        reasons.append(f"Спільні контакти (телефон/email) між різними учасниками: {shared_count} збіг(ів).")
    if changes_cnt > 0:
        score += 1
        reasons.append(f"Зміни до договору (додаткові угоди): {changes_cnt}.")
    if complaints_cnt > 0:
        score += 2
        reasons.append(f"Наявні скарги/звернення: {complaints_cnt}.")
    if edrpou and cpv4 and buyer_counts[(edrpou, cpv4)] >= 2 and method == "reporting":
        score += 2
        reasons.append(f"Можливе дроблення: {buyer_counts[(edrpou, cpv4)]} прямих закупівель одного замовника за кодом {cpv4}*.")
    if edrpou and winner_id and pair_counts[(edrpou, winner_id)] >= 2:
        score += 2
        reasons.append(f"Концентрація постачальника: {pair_counts[(edrpou, winner_id)]} договорів у одного замовника в поточному вікні.")
    if sectors:
        score += 1
        reasons.append("Галузь підвищеного ризику: " + ", ".join(sectors) + ".")

    score = min(10, score)
    if score >= 8:
        prio = "КРИТИЧНИЙ"
    elif score >= 5:
        prio = "ВИСОКИЙ"
    elif score >= 3:
        prio = "СЕРЕДНІЙ"
    else:
        prio = "БАЗОВИЙ"

    return {
        "id": tid,
        "prio": prio,
        "score": score,
        "flag": "НОВИЙ",
        "stage": STATUS_UA.get(status, status),
        "method": METHOD_UA.get(method, method),
        "buyer": buyer,
        "edrpou": edrpou,
        "loc": loc,
        "title": title,
        "cpv": cpv,
        "exp": round(exp, 2),
        "award": round(award_val, 2),
        "contract": round(ctr_val, 2),
        "cur": cur,
        "bids": len(bids) if bids else (1 if winner else 0),
        "uniqueParts": len(uniq_codes),
        "discAmt": disc_amt_top,
        "discPct": disc_pct_top,
        "sharedCount": shared_count,
        "winner": winner,
        "winnerId": winner_id,
        "changes": changes_cnt,
        "complaints": complaints_cnt,
        "sectors": sectors,
        "reasons": reasons,
        "participants": participants,
        "url": f"https://prozorro.gov.ua/tender/{tid}",
    }


def collect_tenders(hours: int, max_pages: int, max_details: int) -> Tuple[str, List[dict]]:
    now_kyiv = datetime.now(KYIV_TZ)
    cutoff_utc = datetime.now(timezone.utc) - timedelta(hours=hours)
    day_tag = now_kyiv.strftime("%Y-%m-%d")

    opt = "tenderID,status,procuringEntity,dateModified,value,items,procurementMethodType"
    url = f"{API_BASE}/tenders?descending=1&limit=100&opt_fields={urllib.parse.quote(opt)}"

    candidates: List[dict] = []
    seen_ids = set()

    for page in range(1, max_pages + 1):
        data = fetch_json(url)
        if not data or not data.get("data"):
            break
        batch = data["data"]
        stop = False
        for row in batch:
            dm = str(row.get("dateModified") or "")
            if dm:
                try:
                    dt = datetime.fromisoformat(dm.replace("Z", "+00:00"))
                    if dt < cutoff_utc:
                        stop = True
                        break
                except Exception:
                    pass
            pe = row.get("procuringEntity") or {}
            if not is_chernivtsi(pe):
                continue
            tid = row.get("id")
            if tid and tid not in seen_ids:
                seen_ids.add(tid)
                candidates.append(row)
        if stop:
            break
        nxt = (data.get("next_page") or {}).get("uri")
        if not nxt:
            break
        url = nxt
        time.sleep(0.08)

    # Sort candidates by value descending so the most significant tenders always get full detail fetch
    candidates.sort(key=lambda r: float((r.get("value") or {}).get("amount") or 0.0), reverse=True)
    selected = candidates[:max_details]

    details: List[dict] = []
    buyer_counts: Counter = Counter()
    pair_counts: Counter = Counter()

    for row in selected:
        uuid = row.get("id")
        det = fetch_json(f"{API_BASE}/tenders/{uuid}")
        if not det or not det.get("data"):
            continue
        d = det["data"]
        details.append(d)
        pe = d.get("procuringEntity") or {}
        bc = str((pe.get("identifier") or {}).get("id") or "")
        cpv4 = ""
        if d.get("items"):
            cpv4 = str(((d["items"][0].get("classification") or {}).get("id") or ""))[:4]
        if bc and cpv4 and d.get("procurementMethodType") == "reporting":
            buyer_counts[(bc, cpv4)] += 1
        aw = [a for a in (d.get("awards") or []) if isinstance(a, dict) and a.get("status") == "active"]
        if bc and aw and aw[0].get("suppliers"):
            wc = str(((aw[0]["suppliers"][0].get("identifier") or {}).get("id") or ""))
            if wc:
                pair_counts[(bc, wc)] += 1
        time.sleep(0.06)

    items = [compute_summary(d, buyer_counts, pair_counts) for d in details]
    prio_rank = {"КРИТИЧНИЙ": 0, "ВИСОКИЙ": 1, "СЕРЕДНІЙ": 2, "БАЗОВИЙ": 3}
    items.sort(key=lambda x: (prio_rank.get(x["prio"], 4), -x["score"], -max(x["contract"], x["award"], x["exp"])))
    for i, it in enumerate(items, 1):
        it["num"] = i

    return day_tag, items


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--hours", type=int, default=26)
    ap.add_argument("--max-pages", type=int, default=45)
    ap.add_argument("--max-details", type=int, default=140)
    ap.add_argument("--keep-days", type=int, default=90)
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    hist_dir = data_dir / "history"
    hist_dir.mkdir(parents=True, exist_ok=True)

    day_tag, items = collect_tenders(args.hours, args.max_pages, args.max_details)
    if not items:
        print("[WARN] Не отримано жодної закупівлі — попередній latest.json збережено.", file=sys.stderr)
        return 0

    payload = {
        "date": day_tag,
        "generated_at": datetime.now(KYIV_TZ).isoformat(timespec="seconds"),
        "region": "Чернівецька область",
        "note": "Автоматично оновлено з відкритого API Prozorro (телефони та email очищено для OPSEC).",
        "total": len(items),
        "items": items,
    }
    import re
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    encoded = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email приховано]", encoded)
    if '"phone":' in encoded or '"email":' in encoded:
        print("[ERR] OPSEC check failed — aborting write!", file=sys.stderr)
        return 2

    (data_dir / "latest.json").write_text(encoded, encoding="utf-8")
    (hist_dir / f"{day_tag}.json").write_text(encoded, encoding="utf-8")

    # Update rolling archive index (keep last N days)
    hist_files = sorted(hist_dir.glob("*.json"), reverse=True)[: args.keep_days]
    dates_list = []
    for hf in hist_files:
        d_str = hf.stem
        try:
            cnt = json.loads(hf.read_text(encoding="utf-8")).get("total", 0)
        except Exception:
            cnt = 0
        dates_list.append({"date": d_str, "total": cnt, "file": f"data/history/{hf.name}"})
    (data_dir / "dates.json").write_text(json.dumps({"updated_at": payload["generated_at"], "dates": dates_list}, ensure_ascii=False, indent=2), encoding="utf-8")

    crit_cnt = sum(1 for x in items if x["prio"] == "КРИТИЧНИЙ")
    high_cnt = sum(1 for x in items if x["prio"] == "ВИСОКИЙ")
    print(f"[OK] {day_tag}: {len(items)} закупівель (крит: {crit_cnt}, вис: {high_cnt}) -> data/latest.json + data/history/{day_tag}.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
