"""Дайджест карток, у яких поля суперечать назві або порожні. БЕЗ виклику LLM.

Поля каталогу («Тип документа», «Право», «Сфера», «Форма») масово розʼїхались із
дійсністю: їх ставив автосортувальник за уривком тексту, коли назви ще були
сміттям. Тепер назви приведені до конвенції, тому назва — надійний сигнал, а
поле — ні. Скрипт знаходить розбіжності й готує дані; вирішують Base і субагенти.

Для «Право» окрема механіка: вирішальна ознака — застереження про застосовне
право («governed by the laws of…», «за правом України»), а воно лежить не на
початку документа. Тому замість першого абзацу витягаємо САМЕ ці фрагменти —
інакше агент вирішує на око, а не за доказом.

Вихід: scratchpad/fields_slices/slice_NN.json
Запуск: PYTHONPATH=. python3 fields_digest.py --slices 8
"""
import argparse
import collections
import json
import math
import os
import re
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import COLUMN_VALIDATION, TAXONOMY_VALUES
from rename_cards import file_id_of, file_text, squash

HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.join(HERE, "scratchpad", "fields_slices")
SHELVES = ("Прецеденти", "Шаблони", "Рісьорчі")
FIELDS = ("Тип документа", "Право", "Сфера", "Форма", "Категорія")

# сигнали з назви: що поле МАЄ бути, якщо назва каже прямо
TYPE_HINT = [
    (r"^NDA\b|взаємний NDA|конфіденційн", "NDA"),
    (r"^Статут|установч|articles of association", "Статут / установчі"),
    (r"^Довіреність|power of attorney", "Довіреність"),
    (r"^(Рішення|Протокол|Письмов|Наказ)", "Рішення засновника / протокол"),
    (r"ESOP|опціон|vesting|вестинг", "ESOP / опціони"),
    (r"^SHA\b|акціонерна угода", "SHA"),
    (r"^Ліцензійний", "Ліцензійний договір"),
    (r"^Трудовий договір", "Трудовий договір"),
    (r"^Дод\. угода", "Amendment / дод. угода"),
    (r"^Term sheet", "Term sheet"),
    (r"^Політика приватності|privacy policy", "Privacy policy"),
    (r"\bDPA\b|GDPR", "DPA / GDPR"),
]
LAW_HINT = [
    (r"Companies Act|HMRC|англійськ|Британі|UK GDPR|\bEMI\b|Companies House|"
     r"LexisPSL|Practical Law|PAYE|IR35", "UK"),
    (r"\bТОВ\b|ЄДРПОУ|ЄДР\b|гіг-контракт|Дія Сіті|українськ|НБУ", "UA"),
    (r"EU AI Act|DORA|регламент ЄС|SCC|Акт ЄС", "EU"),
]

# фрагменти з застереженням про застосовне право
GOV = re.compile(
    r"[^.]{0,140}(?:governed by|governing law|applicable law|construed in "
    r"accordance with|за правом|регулюється правом|застосовним правом|"
    r"право, що застосовується)[^.]{0,160}\.", re.I)


def hint(rules, name):
    for pat, val in rules:
        if re.search(pat, name, re.I):
            return val
    return None


def gov_snippets(text, limit=3):
    out, seen = [], set()
    for m in GOV.finditer(text or ""):
        s = re.sub(r"\s+", " ", m.group(0)).strip()
        k = s[:60].lower()
        if k not in seen:
            seen.add(k)
            out.append(s[:260])
        if len(out) >= limit:
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slices", type=int, default=8)
    ap.add_argument("--workers", type=int, default=10)
    args = ap.parse_args()

    kb = KB()
    cands = []
    for shelf in SHELVES:
        ws = kb.ws(shelf)
        hdr = ws.row_values(1)
        vals = ws.get(f"A1:Z{ws.row_count}", value_render_option="FORMULA")

        def col(c):
            return hdr.index(c) if c in hdr else None

        ii, ni = col("ID"), col("Назва")
        oi, ki = col("Опис"), col("Ключові слова")
        fi = col("Файл") if "Файл" in hdr else col("Папка на Drive")
        present = [f for f in FIELDS if f in hdr]

        for row in vals[1:]:
            def g(i, _row=row):
                return "" if i is None or i >= len(_row) else squash(_row[i])
            rid, name = g(ii), g(ni)
            if not rid or not name:
                continue
            cur = {f: g(col(f)) for f in present}
            problems = []
            for f in present:
                if not cur[f]:
                    problems.append(f"порожнє: {f}")
            th = hint(TYPE_HINT, name)
            if th and cur.get("Тип документа") and cur["Тип документа"] != th:
                problems.append(f"Тип документа={cur['Тип документа']}, "
                                f"а назва каже {th}")
            lh = hint(LAW_HINT, name)
            if lh and cur.get("Право") and cur["Право"] != lh:
                problems.append(f"Право={cur['Право']}, а назва каже {lh}")
            if not problems:
                continue
            cands.append({"id": rid, "shelf": shelf, "name": name,
                          "desc": g(oi)[:300], "keywords": g(ki)[:160],
                          "current": cur, "problems": problems,
                          "fid": file_id_of(row[fi] if fi is not None
                                            and len(row) > fi else "")})
        print(f"{shelf}: кандидатів {sum(1 for c in cands if c['shelf'] == shelf)}")

    print(f"усього кандидатів: {len(cands)}")

    # застереження про право — лише там, де питання саме в Праві
    need_gov = [c for c in cands
                if any("Право" in p for p in c["problems"]) and c["fid"]]
    print(f"витягаю застереження про право для {len(need_gov)} карток…")
    from concurrent.futures import ThreadPoolExecutor

    def grab(c):
        c["governing"] = gov_snippets(file_text(c["fid"])[0])
        return c

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for i, _ in enumerate(ex.map(grab, need_gov), start=1):
            if i % 100 == 0:
                print(f"  {i}/{len(need_gov)}")
    found = sum(1 for c in need_gov if c.get("governing"))
    print(f"  знайдено застереження у {found} з {len(need_gov)}")

    vocab = {f: TAXONOMY_VALUES[COLUMN_VALIDATION[f]]
             for f in FIELDS if f in COLUMN_VALIDATION}
    os.makedirs(OUTDIR, exist_ok=True)
    per = math.ceil(len(cands) / args.slices)
    for i in range(args.slices):
        part = cands[i * per:(i + 1) * per]
        if not part:
            continue
        p = os.path.join(OUTDIR, f"slice_{i + 1:02d}.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"vocab": vocab, "cards": part}, f,
                      ensure_ascii=False, indent=1)
        print(f"{os.path.basename(p)}: {len(part)} карток")


if __name__ == "__main__":
    main()
