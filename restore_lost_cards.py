"""Відновити картки, затерті помилковим append_rows(table_range="A1").

Що сталося: у move_library.py я передала table_range="A1", і gspread записав
383 нові картки ПОВЕРХ перших рядків цільових полиць. Затерло заголовок і
338 існуючих карток: усі 144 Шаблони і 194 Рісьорчі (RES-0001…RES-0194).
Файли на Drive цілі — втрачені лише рядки каталогу.

Джерела відновлення:
  * ~/.claude-kb/index.json (індекс скіла, 05.08) — ID, назва, опис, ключові
    слова, посилання на файл, поля полиці;
  * rename_ckpt.json — АКТУАЛЬНІ назви, бо частину цих карток я перейменувала
    сьогодні, вже після дати індексу. Без цього кроку відновилися б старі
    зламані назви.

Гіперлінк збираємо назад у формулу =HYPERLINK(url;"Файл ↗") — саме так каталог
тримає посилання, і саме тому пишемо USER_ENTERED.

Пишемо НЕ через append_rows: обчислюємо перший вільний рядок і оновлюємо явний
діапазон, а до і після — рахуємо картки й порівнюємо. Та сама помилка більше не
пройде незамітно.

Запуск: PYTHONPATH=. python3 restore_lost_cards.py            # сухий прогін
        PYTHONPATH=. python3 restore_lost_cards.py --apply
"""
import argparse
import json
import os
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB, _now
from kb_schema import (CREATED_AT, CREATED_BY, NAME_COL, STATUS_COL,
                       SUMMARY_COL, TABLES, UPDATED_AT)

HERE = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.expanduser("~/.claude-kb/index.json")
CKPT = os.path.join(HERE, "rename_ckpt.json")
SHELVES = ("Рісьорчі", "Шаблони")


def a1col(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    with open(INDEX, encoding="utf-8") as f:
        idx = json.load(f)
    with open(CKPT, encoding="utf-8") as f:
        names_now = {k: v["new"] for k, v in json.load(f)["done"].items()}

    by_shelf = {}
    for rec in idx["records"]:
        by_shelf.setdefault(rec["shelf"], {})[rec["id"]] = rec

    kb = KB()
    for shelf in SHELVES:
        ws = kb.ws(shelf)
        hdr = ws.row_values(1)
        assert hdr and hdr[0] == "ID", f"{shelf}: заголовок зіпсований, спершу відновити"
        ii = hdr.index("ID")
        col = ws.col_values(ii + 1)
        present = {x.strip() for x in col[1:] if x.strip()}
        lost = [r for rid, r in sorted(by_shelf.get(shelf, {}).items())
                if rid not in present]
        # перший вільний рядок = після останнього непорожнього
        next_row = len(col) + 1

        print(f"\n{shelf}: зараз карток {len(present)} | відновлюю {len(lost)} "
              f"| перший вільний рядок {next_row}")
        if not lost:
            continue

        rows = []
        for rec in lost:
            name = names_now.get(rec["id"], rec.get("name", ""))
            file_cell = ""
            if rec.get("file_url"):
                file_cell = f'=HYPERLINK("{rec["file_url"]}";"Файл ↗")'
            d = {"ID": rec["id"], NAME_COL: name,
                 SUMMARY_COL: rec.get("desc", ""),
                 "Ключові слова": rec.get("keywords", ""),
                 "Файл": file_cell,
                 STATUS_COL: rec.get("status", "active") or "active",
                 CREATED_BY: "base:restore", CREATED_AT: _now(),
                 UPDATED_AT: _now(),
                 "Джерело": "відновлено з індексу 05.08"}
            for k, v in (rec.get("fields") or {}).items():
                if k in hdr and v:
                    d[k] = v
            rows.append([d.get(c, "") for c in hdr])

        renamed = sum(1 for rec in lost if rec["id"] in names_now)
        print(f"  з них з актуальною назвою з чекпойнта: {renamed}")
        for r in rows[:4]:
            print(f"   {r[ii]}  {str(r[hdr.index(NAME_COL)])[:58]}")

        if not args.apply:
            continue

        rng = f"A{next_row}:{a1col(len(hdr))}{next_row + len(rows) - 1}"
        need = next_row + len(rows) - 1
        if need > ws.row_count:
            ws.resize(rows=need + 200)
        ws.update(rng, rows, value_input_option="USER_ENTERED")

        after = {x.strip() for x in ws.col_values(ii + 1)[1:] if x.strip()}
        print(f"  записано в {rng}; карток було {len(present)}, стало {len(after)}"
              f" (+{len(after) - len(present)}, очікувано +{len(rows)})")
        assert len(after) - len(present) == len(rows), "кількість не збіглася!"


if __name__ == "__main__":
    main()
