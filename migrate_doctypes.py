"""Додати нові значення «Тип документа» в живу таблицю і перекласифікувати картки.

Навіщо: 712 карток стояли як «Інше» не тому, що тип неясний, а тому, що
значення не існувало. Найбільша група — 203 deed-и про неконкуренцію,
конфіденційність і передачу ІВ; частина таких карток осіла ще й у NDA (12) та
ESOP / опціони (10), бо кожен вибирав найменш неправильне. Тепер у kb_schema
є 10 нових значень, і треба:

  1) переписати колонку «Тип документа» на вкладці _Taxonomy (джерело дропдауна);
  2) перебудувати дропдаун-валідацію на полицях, де це поле є;
  3) перекласифікувати картки за назвою — правила нижче мої.

Правила застосовуються ЛИШЕ до карток із типом «Інше», NDA або «ESOP / опціони»,
і лише коли назва прямо каже, що це за документ. Інші значення не чіпаємо:
точне значення, поставлене раніше, не має програвати новому загальному.

Читаємо FORMULA / пишемо RAW, торкаємось однієї колонки — гіперлінки цілі.

Запуск: PYTHONPATH=. python3 migrate_doctypes.py            # сухий прогін
        PYTHONPATH=. python3 migrate_doctypes.py --apply
"""
import argparse
import collections
import re
import time
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import TABLES, TAXONOMY, TAXONOMY_VALUES

FIELD = "Тип документа"
# кого можна перетипувати: «Інше» плюс два значення, куди клали за браком кращого
RETYPE_FROM = {"Інше", "NDA", "ESOP / опціони", ""}

# правила: перший збіг виграє
RULES = [
    (r"неконкуренц|non-?compet|передачу (ІВ|IP)|передача (ІВ|IP)", "Non-compete / IP deed"),
    (r"^(Акт|Специфікація)\b", "Акт / специфікація"),
    (r"^(Реєстр|Реєстри|Корпоративні книги)\b|company books", "Реєстр / корпоративні книги"),
    (r"^(Інвойс|Рахунок-фактура|Платіжне доручення|Платіжна квитанція)\b",
     "Інвойс / платіжний документ"),
    (r"відшкодування|індемніт|^Deed поруки|гарантія платежу", "Індемніті / гарантія"),
    (r"^(Застереження|Клауза|Клаузула)\b|^Шаблон клаузули", "Застереження / клауза"),
    (r"^(Чекліст|Чек-лист|Опитувальник)\b|KYC / Due|questionnaire", "Чекліст / опитувальник"),
    (r"^(Виписка|Опис документів|Довідка)\b", "Виписка / довідка"),
    (r"^(Повідомлення|Лист)\b", "Повідомлення / лист"),
    (r"^(Презентація|Схема|Таблиця)\b", "Презентація / схема"),
]


def classify(name):
    for pat, val in RULES:
        if re.search(pat, name, re.I):
            return val
    return None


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
    want = TAXONOMY_VALUES[FIELD]

    # --- 1) _Taxonomy ------------------------------------------------------- #
    tax = kb.ws(TAXONOMY)
    thdr = tax.row_values(1)
    ci = thdr.index(FIELD) + 1
    have = [v for v in tax.col_values(ci)[1:] if v.strip()]
    print(f"_Taxonomy.{FIELD}: було {len(have)} значень, буде {len(want)}")
    new_vals = [v for v in want if v not in have]
    print(f"  нових: {new_vals}")

    # --- 3) перекласифікація ------------------------------------------------ #
    plan = {}
    for shelf in TABLES:
        ws = kb.ws(shelf)
        hdr = ws.row_values(1)
        if FIELD not in hdr:
            continue
        fi, ii, ni = hdr.index(FIELD), hdr.index("ID"), hdr.index("Назва")
        vals = ws.get(f"A1:Z{ws.row_count}", value_render_option="FORMULA")
        ups, stat = [], collections.Counter()
        for r_i, row in enumerate(vals[1:], start=2):
            if len(row) <= max(fi, ii, ni) or not str(row[ii]).strip():
                continue
            cur = str(row[fi]).strip()
            if cur not in RETYPE_FROM:
                continue
            new = classify(str(row[ni]).strip())
            if not new or new == cur:
                continue
            ups.append({"range": f"'{shelf}'!{a1(r_i, fi + 1)}", "values": [[new]]})
            stat[f"{cur or '(порожньо)'} → {new}"] += 1
        if ups:
            plan[shelf] = ups
            print(f"\n{shelf}: перетипувати {len(ups)} карток")
            for k, v in stat.most_common(8):
                print(f"   {v:>4}  {k}")

    total = sum(len(v) for v in plan.values())
    print(f"\nусього перетипувань: {total}")
    if not args.apply:
        print("СУХИЙ ПРОГІН — нічого не записано. Додай --apply.")
        return

    # запис словника
    end = 1 + max(len(have), len(want))
    col = chr(64 + ci) if ci <= 26 else "A"
    padded = [[v] for v in want] + [[""]] * (end - 1 - len(want))
    tax.update(f"{col}2:{col}{end}", padded, value_input_option="RAW")
    print(f"_Taxonomy: записано {len(want)} значень")

    # --- 2) дропдауни ------------------------------------------------------- #
    reqs = []
    for shelf in TABLES:
        ws = kb.ws(shelf)
        hdr = ws.row_values(1)
        if FIELD not in hdr:
            continue
        idx = hdr.index(FIELD)
        reqs.append({"setDataValidation": {
            "range": {"sheetId": ws.id, "startRowIndex": 1,
                      "endRowIndex": ws.row_count,
                      "startColumnIndex": idx, "endColumnIndex": idx + 1},
            "rule": {"condition": {"type": "ONE_OF_LIST",
                                   "values": [{"userEnteredValue": v} for v in want]},
                     "showCustomUi": True, "strict": False}}})
    kb.ss.batch_update({"requests": reqs})
    print(f"дропдаун «{FIELD}» перебудовано на {len(reqs)} полицях")

    for shelf, ups in plan.items():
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
