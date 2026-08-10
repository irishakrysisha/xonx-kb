"""Перенести чужу довідкову бібліотеку з Прецедентів на правильні полиці.

Чому це потрібно: у Прецедентах (реальні документи клієнтів) осіла бібліотека
LexisPSL / Practical Law / Lexology — практичні ноти, огляди, чеклісти і порожні
англійські бланки. За правилом Ірини аналіз права це Рісьорчі, порожні
багаторазові форми це Шаблони. Полиця — головний навігаційний рівень каталогу,
тому чуже в Прецедентах робить пошук юриста марним.

БЕЗ жодного виклику LLM. Рішення — правила нижче, вони мої; сигналом служать
назви, які я сама привела до конвенції на попередньому кроці, тому вони надійні.

Механіка переносу свідомо НЕ через propose()/promote(): той шлях створив би 300+
рядків в Inbox і 600+ round-trip до API. Тут — прямий пакетний перенос: дописати
рядки на цільову полицю з новим ID, видалити вихідні рядки у порядку спадання
(інакше індекси зсуваються). Повні вихідні рядки спершу в бекап, тому операція
зворотна.

Запуск: PYTHONPATH=. python3 move_library.py              # план + сухий прогін
        PYTHONPATH=. python3 move_library.py --apply
"""
import argparse
import collections
import json
import os
import re
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB, _now
from kb_schema import (CREATED_AT, CREATED_BY, NAME_COL, RELATED_COL,
                       STATUS_COL, SUMMARY_COL, TABLES, UPDATED_AT)

HERE = os.path.dirname(os.path.abspath(__file__))
PLAN = os.path.join(HERE, "move_library_plan.json")
BACKUP = os.path.join(HERE, "move_library_backup.json")

SRC = "Прецеденти"

# --- кого рухаємо ---------------------------------------------------------- #
# Аналіз права → Рісьорчі. Порожні багаторазові форми → Шаблони.
TO_RESEARCH = re.compile(r"^(Практична нота|Меморандум|Огляд|Q&A|Гайд)\b")
TO_TEMPLATE = re.compile(r"^(Застереження|Чекліст)\b|—\s*бланк\b|\(бланк\)|—\s*шаблон\b")

# Свідомі винятки: назва підходить під шаблон, але це НЕ бібліотека.
KEEP_HERE = [
    # реальні політики конкретних продуктів/компаній — це прецеденти
    re.compile(r"^Політика приватності\b(?!.*бланк)", re.I),
    re.compile(r"\b(Азербайджан|Нігерія|Вʼєтнам|Leobank|драфт \(RUS\))", re.I),
]
# інструменти для власної команди — це не аналіз права
TO_TRAINING = re.compile(r"гарячі клавіші|шпаргалка|інструкція для команди", re.I)

# --- поля цільових полиць -------------------------------------------------- #
SPHERE = [
    (r"трудов|працівник|звільнен|посттермінальн|пенсі|payroll|paye|зайнятост|"
     r"автозарахуванн|бонусн|відпустк|garden leave|конкуренц.{0,12}працівник", "Трудове / HR"),
    (r"податк|пдв|vat|beps|резидентств|трансфертн|ir35|r&d|дроблення прибутку|"
     r"амортизац|холдингова юрисдикц", "Податкове"),
    (r"директор|статут|корпоратив|акціонер|управител|трасти|траст|company books|"
     r"бенефіціарн|реєстр", "Корпоративне"),
    (r"опціон|esop|vesting|інвест|spa|sha|due diligence|фандінг|раунд", "Інвестиційне"),
    (r"ip\b|інтелектуальн|торговельн марк|ліценз|авторськ", "IP / IT"),
    (r"gdpr|персональн дан|приватност|dora|ai act|комплаєнс|регулятор|"
     r"платіжн установ|санкці", "Регуляторне / комплаєнс"),
    (r"арбітраж|суд|позов|заборон|litigation|injunction|ордер", "Судова практика"),
    (r"договір|контракт|індемніт|гарант|nda|конфіденційн", "Договірне"),
]
FORM = [
    (r"^Практична нота|^Огляд", "Огляд практики"),
    (r"^Q&A", "Q&A"),
    (r"^Меморандум", "Меморандум"),
    (r"^Гайд", "Lifehack"),
]
CATEGORY = [
    (r"трудов|працівник|неконкуренц|посттермінальн|найм|звільнен", "Трудові / HR"),
    (r"політика|policy|комплаєнс|хабарництв|корупц|персональн дан|приватност",
     "Внутрішні політики"),
    (r"статут|директор|акціонер|корпоратив|управител|траст|реєстр", "Корпоративні"),
    (r"опціон|esop|vesting|інвест|підписк|sha|spa", "Інвестиційні"),
    (r"податк|пдв|vat", "Податкові"),
    (r"держорган|регулятор|суд|позов", "Регулятори / Суди"),
]
DOCTYPE = [
    (r"\bnda\b|конфіденційн", "NDA"),
    (r"^Політика приватності|privacy", "Privacy policy"),
    (r"^Політика", "IP policy"),
    (r"трудов(ий)? договір|employment contract", "Трудовий договір"),
    (r"сервісн(ий)? контракт|договір послуг|консультуванн", "Договір (сервісний)"),
    (r"довіреність|power of attorney", "Довіреність"),
    (r"статут|установч", "Статут / установчі"),
    (r"опціон|esop|vesting", "ESOP / опціони"),
    (r"рішенн|протокол", "Рішення засновника / протокол"),
    (r"чекліст|застереженн|акт |специфікац", "Інше"),
]


def first(rules, text, default=""):
    # ВАЖЛИВО: шукаємо БЕЗ опускання регістру і з re.I — інакше патерни, писані
    # з великої («^Меморандум», «^Політика приватності»), ніколи не спрацюють
    # проти опущеного тексту, і поле лишається порожнім (баг, зловлений на
    # сухому прогоні: «Форма» не заповнилась ні в однієї з 195 карток).
    return next((v for pat, v in rules if re.search(pat, text, re.I)), default)


def classify(name):
    if any(rx.search(name) for rx in KEEP_HERE):
        return None
    if TO_TRAINING.search(name):
        return "Внутрішні тренінги"
    if TO_TEMPLATE.search(name):
        return "Шаблони"
    if TO_RESEARCH.search(name):
        return "Рісьорчі"
    return None


def target_fields(shelf, name, law):
    if shelf == "Рісьорчі":
        f = {"Сфера": first(SPHERE, name), "Форма": first(FORM, name)}
        if law:
            f["Право"] = law
        return {k: v for k, v in f.items() if v}
    if shelf == "Шаблони":
        f = {"Категорія": first(CATEGORY, name, "Договірні"),
             "Тип документа": first(DOCTYPE, name, "Інше")}
        if law:
            f["Право"] = law
        return f
    if shelf == "Внутрішні тренінги":
        return {"Напрям": "Інструменти", "Формат": "Інструкція"}
    return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    kb = KB()
    ws = kb.ws(SRC)
    hdr = ws.row_values(1)
    vals = ws.get(f"A1:Z{ws.row_count}", value_render_option="FORMULA")

    def col(c):
        return hdr.index(c) if c in hdr else None

    ii, ni, oi = col("ID"), col(NAME_COL), col(SUMMARY_COL)
    ki, ri, fi = col("Ключові слова"), col(RELATED_COL), col("Файл")
    li, di = col("Право"), col("Джерело")

    moves, skipped_linked = [], []
    for r_i, row in enumerate(vals[1:], start=2):
        def cell(i, _row=row):
            return "" if i is None or i >= len(_row) else str(_row[i]).strip()
        rid, name = cell(ii), cell(ni)
        if not rid or not name:
            continue
        shelf = classify(name)
        if not shelf:
            continue
        if cell(ri):                      # звʼязки — рухати вручну
            skipped_linked.append(rid)
            continue
        moves.append({"row": r_i, "id": rid, "to": shelf, "name": name,
                      "opys": cell(oi), "keywords": cell(ki), "file": cell(fi),
                      "law": cell(li), "source": cell(di),
                      "fields": target_fields(shelf, name, cell(li))})
    if args.limit:
        moves = moves[:args.limit]

    by = collections.Counter(m["to"] for m in moves)
    print(f"{SRC}: до переносу {len(moves)} карток → {dict(by)}")
    if skipped_linked:
        print(f"  пропущено через Звʼязки: {len(skipped_linked)}")
    for shelf in by:
        ex = [m for m in moves if m["to"] == shelf][:5]
        print(f"\n  → {shelf}:")
        for m in ex:
            print(f"     {m['id']} «{m['name'][:56]}»  {m['fields']}")

    with open(PLAN, "w", encoding="utf-8") as f:
        json.dump(moves, f, ensure_ascii=False, indent=1)
    print(f"\nплан: {PLAN}")

    if not args.apply:
        print("СУХИЙ ПРОГІН — нічого не перенесено. Додай --apply.")
        return

    with open(BACKUP, "w", encoding="utf-8") as f:
        json.dump([{"id": m["id"], "row": m["row"], "header": hdr,
                    "values": vals[m["row"] - 1]} for m in moves],
                  f, ensure_ascii=False, indent=1)
    print(f"бекап: {BACKUP}")

    # 1) дописати на цільові полиці
    for shelf in sorted(by):
        tws = kb.ws(shelf)
        thdr = tws.row_values(1)
        prefix = TABLES[shelf]["prefix"]
        existing = [x for x in tws.col_values(thdr.index("ID") + 1)[1:] if x.strip()]
        nxt = max([int(x.split("-")[1]) for x in existing if "-" in x] or [0]) + 1
        batch = []
        for m in [x for x in moves if x["to"] == shelf]:
            # дефіс обовʼязково: ID у каталозі мають вигляд RES-0645,
            # без нього ламається парсинг у скілі й портале
            new_id = f"{prefix}-{nxt:04d}"
            nxt += 1
            m["new_id"] = new_id
            rec = {"ID": new_id, NAME_COL: m["name"], SUMMARY_COL: m["opys"],
                   "Ключові слова": m["keywords"], "Файл": m["file"],
                   "Джерело": m["source"] or f"перенесено з {m['id']}",
                   STATUS_COL: "active", CREATED_BY: "base:move_library",
                   CREATED_AT: _now(), UPDATED_AT: _now()}
            rec.update(m["fields"])
            batch.append([rec.get(c, "") for c in thdr])
        if batch:
            # НІКОЛИ не append_rows(table_range="A1"): gspread розуміє це як
            # «таблиця починається з A1» і пише ПОВЕРХ перших рядків. Саме так
            # 10.08 затерло заголовок і 338 карток на Рісьорчі та Шаблонах.
            # Пишемо в явний діапазон після останнього непорожнього рядка й
            # звіряємо кількість до/після — інакше втрата проходить незамітно.
            col = tws.col_values(thdr.index("ID") + 1)
            before = len([x for x in col[1:] if x.strip()])
            start = len(col) + 1
            end = start + len(batch) - 1
            if end > tws.row_count:
                tws.resize(rows=end + 200)
            last = chr(64 + len(thdr)) if len(thdr) <= 26 else "AZ"
            tws.update(f"A{start}:{last}{end}", batch,
                       value_input_option="USER_ENTERED")
            after = len([x for x in tws.col_values(thdr.index("ID") + 1)[1:]
                         if x.strip()])
            assert after - before == len(batch), (
                f"{shelf}: карток було {before}, стало {after}, "
                f"а додавали {len(batch)} — щось затерто, СТОП")
            print(f"  {shelf}: додано {len(batch)} карток у A{start}:{last}{end} "
                  f"({before}→{after})")

    # 2) видалити вихідні рядки, спадним порядком
    reqs = [{"deleteDimension": {"range": {
        "sheetId": ws.id, "dimension": "ROWS",
        "startIndex": m["row"] - 1, "endIndex": m["row"]}}}
        for m in sorted(moves, key=lambda x: -x["row"])]
    for i in range(0, len(reqs), 200):
        kb.ss.batch_update({"requests": reqs[i:i + 200]})
    print(f"  {SRC}: видалено вихідних рядків {len(reqs)}")

    with open(PLAN, "w", encoding="utf-8") as f:
        json.dump(moves, f, ensure_ascii=False, indent=1)
    print("готово; відповідність старий→новий ID у плані")


if __name__ == "__main__":
    main()
