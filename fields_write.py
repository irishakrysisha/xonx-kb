"""Записати виправлення полів, які вирішили Base і субагенти. БЕЗ виклику LLM.

Читає scratchpad/fields_decisions/*.json — масиви обʼєктів:
    {"id": "PRE-0123", "fields": {"Тип документа": "NDA", "Право": "UK"}}

Записуємо ЛИШЕ ті поля, що є в заголовку полиці, і ЛИШЕ значення з
контрольованого словника (`TAXONOMY_VALUES`). Off-vocab відхиляємо: краще
лишити поле як було, ніж покласти в дропдаун значення, якого в ньому немає —
таке потім валить `_validate` при будь-якій наступній операції з карткою.

Читаємо FORMULA / пишемо RAW і торкаємось лише клітинок цих полів, тому
=HYPERLINK у «Файл» не сплющується.

Запуск: PYTHONPATH=. python3 fields_write.py            # сухий прогін
        PYTHONPATH=. python3 fields_write.py --apply
"""
import argparse
import collections
import glob
import json
import os
import time
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import COLUMN_VALIDATION, TABLES, TAXONOMY_VALUES

HERE = os.path.dirname(os.path.abspath(__file__))
DEC = os.path.join(HERE, "scratchpad", "fields_decisions")


def a1(row, col):
    s = ""
    while col:
        col, r = divmod(col - 1, 26)
        s = chr(65 + r) + s
    return f"{s}{row}"


def allowed(field):
    key = COLUMN_VALIDATION.get(field)
    return set(TAXONOMY_VALUES.get(key, [])) if key else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    decisions = {}
    for f in sorted(glob.glob(os.path.join(DEC, "*.json"))):
        for x in json.load(open(f, encoding="utf-8")):
            rid = str(x.get("id", "")).strip()
            if rid and x.get("fields"):
                decisions[rid] = x["fields"]
    print(f"рішень зібрано: {len(decisions)}")

    kb = KB()
    stats = collections.Counter()
    rejected = []
    per_shelf = {}

    for shelf in TABLES:
        ws = kb.ws(shelf)
        hdr = ws.row_values(1)
        if "ID" not in hdr:
            continue
        ii = hdr.index("ID")
        vals = ws.get(f"A1:Z{ws.row_count}", value_render_option="FORMULA")
        ups = []
        for r_i, row in enumerate(vals[1:], start=2):
            if len(row) <= ii:
                continue
            rid = str(row[ii]).strip()
            fields = decisions.get(rid)
            if not fields:
                continue
            for field, val in fields.items():
                val = str(val).strip()
                if field not in hdr:
                    rejected.append((rid, field, val, "поля немає на полиці"))
                    continue
                ok = allowed(field)
                if ok is not None and val and val not in ok:
                    rejected.append((rid, field, val, "поза словником"))
                    continue
                ci = hdr.index(field)
                cur = str(row[ci]).strip() if len(row) > ci else ""
                if cur == val:
                    stats["без змін"] += 1
                    continue
                ups.append({"range": f"'{shelf}'!{a1(r_i, ci + 1)}",
                            "values": [[val]]})
                stats[f"{shelf}:{field}"] += 1
            decisions.pop(rid, None)
        if ups:
            per_shelf[shelf] = ups
            print(f"{shelf}: {len(ups)} cell-updates")

    for r in rejected[:12]:
        print(f"  [ВІДХИЛЕНО] {r[0]} {r[1]}={r[2]!r} — {r[3]}")
    if len(rejected) > 12:
        print(f"  … ще {len(rejected) - 12} відхилених")
    if decisions:
        print(f"  не знайдено в каталозі: {len(decisions)}")
    print("\nзміни:", dict(stats))

    if not args.apply:
        print("СУХИЙ ПРОГІН — нічого не записано. Додай --apply.")
        return

    for shelf, ups in per_shelf.items():
        for i in range(0, len(ups), 400):
            chunk = ups[i:i + 400]
            for attempt in range(5):
                try:
                    kb.ss.values_batch_update({"valueInputOption": "RAW",
                                               "data": chunk})
                    break
                except Exception as e:
                    if attempt == 4:
                        raise
                    print(f"    retry ({e})")
                    time.sleep(8 * (attempt + 1))
            time.sleep(1)
        print(f"{shelf}: записано {len(ups)}")


if __name__ == "__main__":
    main()
