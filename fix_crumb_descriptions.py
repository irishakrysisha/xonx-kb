"""Прибрати крихти папки з поля «Опис».

Залишок масового інжесту: описи 126 карток починаються з «[Папка: VK / … ]» або
«Папка (контекст, впорядковано вручну командою): …». У липні чистили лише назви,
до описів не дійшли, і за зламаними назвами цього не було видно. Тепер це перше,
що бачить юрист у результатах пошуку.

Крихту не викидаємо: якщо «Джерело» порожнє, переносимо її туди — це справжній
контекст (де файл лежав у папці команди), просто не місце для нього в описі.

Читаємо FORMULA / пишемо RAW: у рядку є колонка «Файл» з =HYPERLINK, і читання
через get_all_values її б сплющило (баг 17.06). Пишемо лише «Опис» і «Джерело».

Запуск: PYTHONPATH=. python3 fix_crumb_descriptions.py            # сухий прогін
        PYTHONPATH=. python3 fix_crumb_descriptions.py --apply
"""
import argparse
import re
import time
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import SUMMARY_COL, TABLES

CRUMB = re.compile(
    r"^\s*(?:\[\s*Папка\s*:\s*(?P<a>[^\]]*)\]"
    r"|Папка\s*\(контекст[^)]*\)\s*:\s*(?P<b>[^.]*?)(?=\s+[А-ЯA-Z]|$))\s*")


def a1(row, col):
    s = ""
    while col:
        col, r = divmod(col - 1, 26)
        s = chr(65 + r) + s
    return f"{s}{row}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    kb = KB()
    total, updates_all = 0, {}
    for shelf in TABLES:
        ws = kb.ws(shelf)
        hdr = ws.row_values(1)
        if SUMMARY_COL not in hdr:
            continue
        oi = hdr.index(SUMMARY_COL)
        di = hdr.index("Джерело") if "Джерело" in hdr else None
        ii = hdr.index("ID")
        vals = ws.get(f"A1:Z{ws.row_count}", value_render_option="FORMULA")

        ups = []
        for r_i, row in enumerate(vals[1:], start=2):
            if len(row) <= max(oi, ii) or not str(row[ii]).strip():
                continue
            desc = str(row[oi])
            m = CRUMB.match(desc)
            if not m:
                continue
            crumb = (m.group("a") or m.group("b") or "").strip(" /")
            clean = CRUMB.sub("", desc, count=1).strip()
            if not clean:                       # опис був ЛИШЕ крихтою — не чистимо
                continue
            ups.append({"range": f"'{shelf}'!{a1(r_i, oi + 1)}", "values": [[clean]]})
            src = str(row[di]).strip() if di is not None and len(row) > di else ""
            if di is not None and not src and crumb:
                ups.append({"range": f"'{shelf}'!{a1(r_i, di + 1)}",
                            "values": [[f"Папка: {crumb}"[:250]]]})
            if len(ups) <= 6:
                print(f"  [{str(row[ii]).strip()}] {desc[:56]}…\n"
                      f"        -> {clean[:66]}")
        if ups:
            updates_all[shelf] = ups
            cards = len([u for u in ups if u["range"].split("!")[1][0]
                         == a1(1, oi + 1)[0]])
            print(f"{shelf}: карток {cards}, cell-updates {len(ups)}")
            total += cards

    print(f"\nусього карток до чистки: {total}")
    if not args.apply:
        print("СУХИЙ ПРОГІН — нічого не записано. Додай --apply.")
        return

    for shelf, ups in updates_all.items():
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
        print(f"{shelf}: записано {len(ups)} клітинок")


if __name__ == "__main__":
    main()
