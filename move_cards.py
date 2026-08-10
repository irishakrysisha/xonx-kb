"""Перенести картки на правильну полицю (та, де вони мають лежати за суттю).

Навіщо: під час масового інжесту частина документів осіла не там. Найбільший
випадок (виявлено 2026-08-10) — 128 карток на «Внутрішні тренінги», які насправді
є ESOP-угодами, статутами й протоколами рішень директорів, тобто Прецеденти або
Шаблони. Тренінг — це «як МИ це робимо», а не сам корпоративний документ.

Як переносимо: картка МІНЯЄ ID (префікс належить полиці), тому це не update, а
створення нової картки + видалення старої. Ідемо штатним контрактом
`propose()` → `promote(relocate=False)`, щоб ID, валідація й слід в Inbox були
такі самі, як у решти системи, а файл на Drive лишився на місці.

Гіперлінк: `propose` пише «Файл» як RAW, тому формула `=HYPERLINK(...)`
перетворилась би на текст. Тому після promote перезаписуємо клітинку «Файл»
вихідною формулою через USER_ENTERED (баг сплющування, 17.06).

Полиці різняться полями: у тренінгів Напрям/Формат і НЕМА «Право», у
прецедентів/шаблонів — Категорія/Тип документа/Право. Тому цільові поля
переписує Claude, читаючи сам файл.

Запуск:
    ANTHROPIC_API_KEY=<з ../anonymizer-bot/.env> PYTHONPATH=. python3 move_cards.py \
        --from "Внутрішні тренінги" --dry-run            # що саме поїде і куди
    ... python3 move_cards.py --from "Внутрішні тренінги" --apply

Прапорці: --from ПОЛИЦЯ · --only-ids · --limit N · --apply / --dry-run · --workers
"""
import argparse
import collections
import json
import os
import re
import sys
import time
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import (COLUMN_VALIDATION, NAME_COL, RELATED_COL, SUMMARY_COL,
                       TABLES, TAXONOMY_VALUES)
from rename_cards import (a1, file_text, make_llm, squash)

CKPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "move_ckpt.json")
KEEP = [NAME_COL, SUMMARY_COL, "Ключові слова", "Джерело", RELATED_COL]

SYS = """Ти розкладаєш картки юридичної бази знань X-ON-X по правильних полицях.
Тобі дають назву картки й текст документа. Поверни СТРОГО один JSON-обʼєкт:
{"shelf": "...", "fields": {...}, "confidence": 0..1, "why": "..."}

ПОЛИЦІ:
• «Внутрішні тренінги» — «як МИ це робимо»: методологія, онбординг, регламент,
  навчальні матеріали, запис воркшопу, чеклист процесу команди.
• «Прецеденти» — РЕАЛЬНИЙ заповнений документ: конкретні сторони, суми, дати,
  підписи. Сюди ж підписані екземпляри, протоколи рішень, статути компаній.
• «Шаблони» — бланк із плейсхолдерами ([_], <ІМʼЯ>, {{дата}}) або чиста
  стандартна форма для повторного використання.
• «Рісьорчі» — аналіз ПРАВА: питання + висновок (меморандум, Q&A, огляд).

Якщо картка вже на правильній полиці — так і скажи, поверни ту саму назву полиці.

ПОЛЯ для цільової полиці (українські ключі точно так):
• Прецеденти/Шаблони: «Категорія», «Тип документа», «Право» (governing law —
  право, а не місце сторін).
• Рісьорчі: «Сфера», «Форма», «Право».
• Внутрішні тренінги: «Напрям», «Формат». БЕЗ «Право».

Значення бери ДОСЛІВНО зі списків нижче, інші відкидаються:
@VOCAB@

Якщо в якомусь полі не впевнений — НЕ вигадуй, пропусти його."""


def _vocab():
    keys = ("Категорія", "Тип документа", "Право", "Сфера", "Форма", "Напрям", "Формат")
    return "\n".join(f"• {k}: {' | '.join(TAXONOMY_VALUES[k])}"
                     for k in keys if k in TAXONOMY_VALUES)


SYS = SYS.replace("@VOCAB@", _vocab())


def load_ckpt():
    if os.path.exists(CKPT):
        with open(CKPT, encoding="utf-8") as f:
            return json.load(f)
    return {"moved": {}, "skipped": {}}


def save_ckpt(c):
    with open(CKPT, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=1)


def allowed(col):
    key = COLUMN_VALIDATION.get(col)
    return TAXONOMY_VALUES.get(key, []) if key else None


def clean_fields(target, raw):
    """Лишити тільки колонки цільової полиці й тільки значення зі словника."""
    cols = TABLES[target]["columns"]
    out = {}
    for k, v in (raw or {}).items():
        if k not in cols:
            continue
        v = squash(v[0] if isinstance(v, list) and v else v)
        vals = allowed(k)
        if vals and v and v not in vals:
            continue                      # off-vocab — краще порожньо, ніж брехня
        if v:
            out[k] = v
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="src", required=True)
    ap.add_argument("--only-ids", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--min-conf", type=float, default=0.7)
    ap.add_argument("--model", default=os.environ.get("KB_LLM_MODEL", "claude-sonnet-4-6"))
    args = ap.parse_args()
    apply = args.apply and not args.dry_run
    src = args.src
    if src not in TABLES:
        sys.exit(f"невідома полиця {src!r}")

    kb = KB()
    llm = make_llm(args.model, system=SYS)
    ckpt = load_ckpt()
    only = {x.strip() for x in args.only_ids.split(",") if x.strip()}

    ws = kb.ws(src)
    vals = ws.get(f"A1:Z{ws.row_count}", value_render_option="FORMULA")
    hdr = vals[0]
    ii, ni = hdr.index("ID"), hdr.index(NAME_COL)
    fi = hdr.index("Файл") if "Файл" in hdr else None

    cands = []
    for r, row in enumerate(vals[1:], start=2):
        def cell(c, _row=row):
            i = hdr.index(c) if c in hdr else None
            return "" if i is None or i >= len(_row) else _row[i]

        rid = squash(cell("ID"))
        if not rid or (only and rid not in only) or (not only and rid in ckpt["moved"]):
            continue
        cands.append({
            "row": r, "id": rid, "name": squash(cell(NAME_COL)),
            "file_formula": cell("Файл") if fi is not None else "",
            "keep": {c: squash(cell(c)) for c in KEEP if c in hdr and squash(cell(c))},
        })
        if args.limit and len(cands) >= args.limit:
            break

    print(f"{src}: беру в розбір {len(cands)} карток")

    def work(c):
        fid = ""
        m = re.search(r"/d/([A-Za-z0-9_-]{20,})", str(c["file_formula"]))
        if m:
            fid = m.group(1)
        text, dname = file_text(fid) if fid else ("", "")
        out = llm(c["name"], dname, src, {}, text)
        return c, out

    results = []
    if cands:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            for i, res in enumerate(ex.map(work, cands), start=1):
                results.append(res)
                if i % 25 == 0:
                    print(f"    класифіковано {i}/{len(cands)}")

    plan = []
    for c, out in results:
        if not out:
            ckpt["skipped"][c["id"]] = "LLM без відповіді"
            continue
        target = squash(out.get("shelf"))
        conf = float(out.get("confidence") or 0)
        if target not in TABLES:
            ckpt["skipped"][c["id"]] = f"невідома полиця {target!r}"
            continue
        if target == src:
            ckpt["skipped"][c["id"]] = "уже на правильній полиці"
            continue
        if conf < args.min_conf:
            ckpt["skipped"][c["id"]] = f"низька впевненість {conf}"
            continue
        # kb.delete() зчищає зворотні посилання сусідів на СТАРИЙ id, а на новий
        # їх ніхто не поставить — тому картки зі звʼязками не рухаємо автоматично.
        if c["keep"].get(RELATED_COL):
            ckpt["skipped"][c["id"]] = "має Звʼязки — перенести вручну"
            continue
        plan.append((c, target, clean_fields(target, out.get("fields")), conf,
                     squash(out.get("why"))))

    by = collections.Counter(t for _, t, _, _, _ in plan)
    print(f"\nдо переносу {len(plan)} з {len(cands)}: {dict(by)}")
    for c, target, fields, conf, why in plan[:20]:
        print(f"  [{c['id']}] -> {target} (conf {conf})\n      {c['name'][:70]}"
              f"\n      поля: {fields}\n      бо: {why[:100]}")

    if not apply:
        print(f"\nDRY RUN — нічого не перенесено. Пропущено {len(ckpt['skipped'])}:")
        for reason, n in collections.Counter(ckpt["skipped"].values()).most_common():
            print(f"    {n}× {reason}")
        return

    # Створюємо нові картки, старі рядки видаляємо ПІСЛЯ всіх вставок і в
    # порядку спадання, бо delete_rows зсуває індекси нижчих рядків.
    done = []
    for c, target, fields, conf, why in plan:
        payload = dict(fields)
        payload.update(c["keep"])
        try:
            tmp = kb.propose(target, payload, drive_link="", proposed_by="move_cards",
                             note=f"перенесено з {src} ({c['id']}), conf {conf}: {why[:120]}")
            new_id = kb.promote(tmp, reviewer="move_cards", relocate=False)
        except Exception as e:
            print(f"  [ERROR] {c['id']}: {e}")
            ckpt["skipped"][c["id"]] = f"помилка створення: {e}"
            continue
        # «Файл» — вихідна формула, USER_ENTERED, щоб лишилась формулою
        if c["file_formula"]:
            tws = kb.ws(target)
            thdr = tws.row_values(1)
            if "Файл" in thdr:
                trow = next((i for i, v in enumerate(tws.col_values(thdr.index("ID") + 1), start=1)
                             if v == new_id), None)
                if trow:
                    kb.ss.values_batch_update({
                        "valueInputOption": "USER_ENTERED",
                        "data": [{"range": f"'{target}'!{a1(trow, thdr.index('Файл') + 1)}",
                                  "values": [[c["file_formula"]]]}]})
        ckpt["moved"][c["id"]] = {"new_id": new_id, "from": src, "to": target,
                                  "name": c["name"]}
        done.append(c)
        print(f"  {c['id']} -> {new_id} ({target})")
        save_ckpt(ckpt)
        time.sleep(0.4)

    for c in sorted(done, key=lambda x: -x["row"]):
        try:
            kb.delete(c["id"])
        except Exception as e:
            print(f"  [WARN] не видалив {c['id']} з {src}: {e}")
    save_ckpt(ckpt)
    print(f"\nперенесено {len(done)}; старі рядки видалено з «{src}».")


if __name__ == "__main__":
    main()
