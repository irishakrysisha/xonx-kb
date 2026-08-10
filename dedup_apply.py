"""Видалити надлишкові картки-дублі за планом dedup_report.py.

Критерій дубля — байтова тожність файлу (той самий file_id або той самий
md5Checksum), а не збіг назв: карток з однаковою назвою на Прецедентах 795, але
це РІЗНІ файли, і їх видаляти нельзя.

Що саме видаляється: РЯДОК КАРТКИ в каталозі. Файл на Drive НЕ видаляється —
каталог лише посилається на нього, а в групі завжди лишається одна картка, яка
на цей файл вказує.

Перед видаленням повні рядки зберігаються у scratchpad/dedup_backup.json, тому
операція зворотна: картку можна відновити з бекапу.

Видаляємо одним batchUpdate у порядку СПАДАННЯ номерів рядків — інакше кожне
видалення зсуває індекси нижчих рядків.

Запуск: PYTHONPATH=. python3 dedup_apply.py            # сухий прогін
        PYTHONPATH=. python3 dedup_apply.py --apply
"""
import argparse
import json
import os
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import RELATED_COL

HERE = os.path.dirname(os.path.abspath(__file__))
PLAN = os.path.join(HERE, "scratchpad", "dedup_plan.json")
BACKUP = os.path.join(HERE, "scratchpad", "dedup_backup.json")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    with open(PLAN, encoding="utf-8") as f:
        plan = json.load(f)
    shelf = plan["shelf"]
    drop = {d for p in plan["plan"] for d in p["drop"]}
    keep = {p["keep"] for p in plan["plan"]}
    print(f"{shelf}: до видалення {len(drop)} карток із {len(plan['plan'])} груп")

    kb = KB()
    ws = kb.ws(shelf)
    hdr = ws.row_values(1)
    ii = hdr.index("ID")
    vals = ws.get(f"A1:Z{ws.row_count}", value_render_option="FORMULA")

    rows, backup = [], []
    for r_i, row in enumerate(vals[1:], start=2):
        if len(row) <= ii:
            continue
        rid = row[ii].strip()
        if rid in drop:
            rows.append(r_i)
            backup.append({"id": rid, "row": r_i, "shelf": shelf,
                           "values": row, "header": hdr})

    missing = drop - {b["id"] for b in backup}
    if missing:
        print(f"  УВАГА: не знайдено в каталозі {len(missing)}: {sorted(missing)[:8]}")

    # запобіжник: жодна картка, яку лишаємо, не має потрапити під видалення
    assert not (drop & keep), "перетин keep і drop — план зіпсований"

    # картки зі звʼязками не рухаємо: видалення зітре зворотні посилання сусідів
    ri = hdr.index(RELATED_COL) if RELATED_COL in hdr else None
    linked = [b["id"] for b in backup
              if ri is not None and len(b["values"]) > ri and b["values"][ri].strip()]
    if linked:
        print(f"  зі звʼязками (пропускаю, треба вручну): {len(linked)}")
        keepset = set(linked)
        backup = [b for b in backup if b["id"] not in keepset]
        rows = [b["row"] for b in backup]

    print(f"  фактично видаляю: {len(rows)}")
    if not args.apply:
        print("\nСУХИЙ ПРОГІН. Бекап не писався, нічого не видалено. Додай --apply.")
        for b in backup[:8]:
            print(f"   рядок {b['row']}: {b['id']} — {b['values'][hdr.index('Назва')][:60]}")
        return

    with open(BACKUP, "w", encoding="utf-8") as f:
        json.dump(backup, f, ensure_ascii=False, indent=1)
    print(f"  бекап: {BACKUP} ({len(backup)} рядків)")

    reqs = [{"deleteDimension": {"range": {
        "sheetId": ws.id, "dimension": "ROWS",
        "startIndex": r - 1, "endIndex": r}}}
        for r in sorted(rows, reverse=True)]
    for i in range(0, len(reqs), 200):
        kb.ss.batch_update({"requests": reqs[i:i + 200]})
    print(f"  видалено рядків: {len(reqs)}")


if __name__ == "__main__":
    main()
