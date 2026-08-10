"""Скасувати критерій анонімізації в живому каталозі KB (2026-08-10).

1) Прецеденти: Статус 'pending-PII' -> 'active' (пишемо RAW, лише колонку Статус,
   тому гіперлінки в «Файл» не чіпаються — див. баг 17.06 з flatten-ом).
2) _Taxonomy: колонка «Статус» -> active / needs-review / archived (без pending-PII).
3) Дропдаун-валідація «Статус» на кожній полиці — перебудувати з kb_schema.

Запуск: PYTHONPATH=. python3 drop_pii_status.py [--dry-run]
"""
import sys
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import STATUS_COL, TABLES, TAXONOMY, TAXONOMY_VALUES

OLD = "pending-PII"
NEW = "active"
DRY = "--dry-run" in sys.argv


def col_letter(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def blocks(rows):
    """Суміжні номери рядків -> [(start, end), ...] щоб писати мінімумом запитів."""
    out = []
    for r in sorted(rows):
        if out and r == out[-1][1] + 1:
            out[-1][1] = r
        else:
            out.append([r, r])
    return [tuple(b) for b in out]


def main():
    kb = KB()
    print(f"book: {kb.ss.title}{'  [DRY RUN]' if DRY else ''}\n")

    # --- 1) статуси на полицях ---------------------------------------------
    total = 0
    for table in TABLES:
        ws = kb.ws(table)
        header = ws.row_values(1)
        if STATUS_COL not in header:
            continue
        ci = header.index(STATUS_COL) + 1
        col = ws.col_values(ci)
        hits = [i for i, v in enumerate(col[1:], start=2) if v.strip() == OLD]
        if not hits:
            print(f"{table}: нема {OLD}")
            continue
        letter = col_letter(ci)
        bl = blocks(hits)
        print(f"{table}: {len(hits)} рядків {OLD} -> {NEW} "
              f"({len(bl)} блок(ів), колонка {letter})")
        if not DRY:
            ws.batch_update(
                [{"range": f"{letter}{a}:{letter}{b}",
                  "values": [[NEW]] * (b - a + 1)} for a, b in bl],
                value_input_option="RAW")
        total += len(hits)
    print(f"\nусього перестановлено статусів: {total}")

    # --- 2) _Taxonomy: колонка Статус ---------------------------------------
    tax = kb.ws(TAXONOMY)
    tvals = tax.get_all_values()
    ti = tvals[0].index(STATUS_COL) + 1
    letter = col_letter(ti)
    want = TAXONOMY_VALUES[STATUS_COL]
    have = [r[ti - 1] for r in tvals[1:] if len(r) >= ti and r[ti - 1].strip()]
    print(f"\n_Taxonomy.{STATUS_COL}: {have} -> {want}")
    if not DRY and have != want:
        end = 1 + max(len(have), len(want))
        padded = [[v] for v in want] + [[""]] * (end - 1 - len(want))
        tax.update(f"{letter}2:{letter}{end}", padded, value_input_option="RAW")

    # --- 3) дропдаун Статус на кожній полиці ---------------------------------
    reqs = []
    for table in TABLES:
        ws = kb.ws(table)
        header = ws.row_values(1)
        if STATUS_COL not in header:
            continue
        idx = header.index(STATUS_COL)
        reqs.append({"setDataValidation": {
            "range": {"sheetId": ws.id, "startRowIndex": 1,
                      "endRowIndex": ws.row_count,
                      "startColumnIndex": idx, "endColumnIndex": idx + 1},
            "rule": {"condition": {"type": "ONE_OF_LIST",
                                   "values": [{"userEnteredValue": v} for v in want]},
                     "showCustomUi": True, "strict": False}}})
    print(f"дропдаун «{STATUS_COL}» перебудовано на {len(reqs)} полицях")
    if not DRY:
        kb.ss.batch_update({"requests": reqs})

    print("\nготово." if not DRY else "\nDRY RUN — нічого не записано.")


if __name__ == "__main__":
    main()
