"""Записати назви, які вирішила Base, у каталог. БЕЗ жодного виклику LLM.

Пара до `rename_digest.py`. Читає `scratchpad/rename_decisions.json`:

    [{"id": "PRE-0123",
      "name": "Ліцензійний договір на ТМ — про-ліцензіара",
      "opys": "<опційно: новий Опис, напр. з реченням «Сторони: …»>"}]

Пише «Назва» (+ «Опис», якщо дано) через values_batch_update з
valueInputOption=RAW: читаємо FORMULA, пишемо RAW, тому гіперлінки в «Файл» не
сплющуються (баг 17.06). Чекпойнт спільний із rename_cards — `rename_ckpt.json`,
тому повторний прогін і дайджест не беруть уже зроблене.

Перед записом кожна назва проходить `diagnose()`: якщо я сама написала обрізок,
капс або задовге — рядок відхиляється, а не псує каталог.

Запуск:
    cd knowledge_base
    PYTHONPATH=. python3 rename_write.py            # сухий прогін, показує що буде
    PYTHONPATH=. python3 rename_write.py --apply
"""
import argparse
import json
import os
import time
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import NAME_COL, SUMMARY_COL, TABLES
from rename_cards import CKPT, a1, clean_name, diagnose, squash

DEC = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "scratchpad", "rename_decisions.json")


def load_ckpt():
    if os.path.exists(CKPT):
        with open(CKPT, encoding="utf-8") as f:
            return json.load(f)
    return {"done": {}, "skipped": {}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--file", default=DEC)
    args = ap.parse_args()

    with open(args.file, encoding="utf-8") as f:
        decisions = json.load(f)
    if isinstance(decisions, dict):          # терпимо і {"cards": [...]}
        decisions = decisions.get("cards", [])
    by_id = {}
    for d in decisions:
        rid = squash(d.get("id"))
        if rid:
            by_id[rid] = d
    print(f"рішень у файлі: {len(by_id)}")

    kb = KB()
    ckpt = load_ckpt()
    updates_by_shelf, rejected, wrote = {}, [], 0

    for shelf in TABLES:
        ws = kb.ws(shelf)
        hdr = ws.row_values(1)
        if "ID" not in hdr or NAME_COL not in hdr:
            continue
        ii, ni = hdr.index("ID"), hdr.index(NAME_COL)
        oi = hdr.index(SUMMARY_COL) if SUMMARY_COL in hdr else None
        ids = ws.col_values(ii + 1)
        ups = []
        for r, rid in enumerate(ids[1:], start=2):
            d = by_id.get(rid.strip())
            if not d:
                continue
            new_name = clean_name(d.get("name", ""))
            problems = diagnose(new_name)
            if problems:
                rejected.append((rid, new_name, problems))
                continue
            ups.append({"range": f"'{shelf}'!{a1(r, ni + 1)}",
                        "values": [[new_name]]})
            new_opys = squash(d.get("opys"))
            if new_opys and oi is not None:
                ups.append({"range": f"'{shelf}'!{a1(r, oi + 1)}",
                            "values": [[new_opys[:900]]]})
            ckpt["done"][rid] = {"old": d.get("old", ""), "new": new_name,
                                 "shelf": shelf, "by": "base-manual"}
            wrote += 1
            del by_id[rid.strip()]
        if ups:
            updates_by_shelf[shelf] = ups
            print(f"{shelf}: {len(ups)} cell-updates")

    for rid, name, why in rejected:
        print(f"  [ВІДХИЛЕНО] {rid}: {name!r} — {', '.join(why)}")
    if by_id:
        print(f"  не знайдено в каталозі: {', '.join(sorted(by_id))}")

    if not args.apply:
        print(f"\nСУХИЙ ПРОГІН — записалося б {wrote} назв. Додай --apply.")
        return

    for shelf, ups in updates_by_shelf.items():
        for i in range(0, len(ups), 400):
            chunk = ups[i:i + 400]
            for attempt in range(6):
                try:
                    kb.ss.values_batch_update({"valueInputOption": "RAW",
                                               "data": chunk})
                    break
                except Exception as e:
                    if attempt == 5:
                        raise
                    print(f"    retry write ({e})")
                    time.sleep(10 * (attempt + 1))
            time.sleep(1)
    with open(CKPT, "w", encoding="utf-8") as f:
        json.dump(ckpt, f, ensure_ascii=False, indent=1)
    print(f"\nзаписано назв: {wrote}; відхилено: {len(rejected)}")


if __name__ == "__main__":
    main()
