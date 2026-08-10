"""Скласти дайджест карток, яким треба нова назва. БЕЗ жодного виклику LLM.

Навіщо саме так: назви вигадує Base (модель) у сесії, а не скрипт по API-ключу
Ірини — див. [feedback_no_anthropic_api_batch_jobs]. Скрипт робить тільки дешеву
частину: витягає текст файлу з Drive і складає компактний дайджест, який Base
читає й вирішує сама. Записує рішення `rename_write.py`.

Пара до `rename_write.py`. Той самий патерн, що `manual_digest.py` →
`manual_write.py`, якими розбирали 1756 файлів VK.

Кандидат = картка зі зламаною назвою (обрізане «…», сирий абзац документа,
ALL CAPS, крихти папки, дата-префікс) АБО назвою, що повторюється на полиці.
Порядок: різнорідні спершу, однотипні масиви (ESOP тощо) в кінець — щоб Base
бачила різне поки має свіжий контекст, а однакове добивала патерном.

Запуск:
    cd knowledge_base
    PYTHONPATH=. python3 rename_digest.py --shelf Прецеденти --n 60
    # -> scratchpad/rename_digest.json  + компактний список у stdout

Прапорці: --shelf ПОЛИЦЯ · --n N (скільки карток) · --chars N (скільки тексту
          на картку) · --only-dups (лише двійники) · --workers N
"""
import argparse
import collections
import json
import os
import re
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import NAME_COL, SUMMARY_COL, TABLES
from rename_cards import CKPT, diagnose, file_id_of, file_text, squash

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scratchpad")
OUT = os.path.join(OUT_DIR, "rename_digest.json")
# картки, які свідомо відкладені (копії порожніх бланків — чекають рішення
# Ірини про дедуплікацію/перенос). У партії не беремо, щоб не забивали чергу.
HOLD = os.path.join(OUT_DIR, "rename_hold.json")

# однотипні масиви — в кінець черги. Ознака не лише в назві: у прецедентів
# ESOP-ність часто видно тільки в полі «Тип документа».
_BULK = re.compile(r"esop|option agreement|share option|staff|vesting", re.I)


def is_bulk(c):
    return bool(_BULK.search(c["old"] + " " + " ".join(c["fields"].values())))


def load_done():
    out = set()
    if os.path.exists(CKPT):
        with open(CKPT, encoding="utf-8") as f:
            out |= set(json.load(f).get("done", {}))
    if os.path.exists(HOLD):
        with open(HOLD, encoding="utf-8") as f:
            out |= set(json.load(f))
    return out


def snippet(text, limit):
    """Стиснути текст документа до читабельного уривка."""
    t = re.sub(r"[ \t\xa0]+", " ", text or "")
    t = re.sub(r"\n{2,}", "\n", t)
    lines = [ln.strip() for ln in t.split("\n") if ln.strip()]
    # прибрати рядки-сміття: сторінкові колонтитули, самотні номери
    lines = [ln for ln in lines if not re.fullmatch(r"[\d\s.,/–—-]{1,12}", ln)]
    out = " · ".join(lines)
    return out[:limit].strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shelf", required=True)
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--chars", type=int, default=700)
    ap.add_argument("--only-dups", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--offset", type=int, default=0, help="зсув у черзі кандидатів")
    ap.add_argument("--out", default=OUT, help="куди писати дайджест")
    ap.add_argument("--quiet", action="store_true", help="не друкувати картки")
    args = ap.parse_args()
    if args.shelf not in TABLES:
        raise SystemExit(f"невідома полиця {args.shelf!r}")

    kb = KB()
    done = load_done()
    ws = kb.ws(args.shelf)
    vals = ws.get(f"A1:Z{ws.row_count}", value_render_option="FORMULA")
    hdr = vals[0]

    def col(c):
        return hdr.index(c) if c in hdr else None

    ii, ni, oi = col("ID"), col(NAME_COL), col(SUMMARY_COL)
    fi = col("Файл") if "Файл" in hdr else col("Папка на Drive")
    facets = [c for c in ("Категорія", "Тип документа", "Право", "Сфера",
                          "Форма", "Напрям", "Формат") if c in hdr]

    rows = []
    for r, row in enumerate(vals[1:], start=2):
        def cell(i, _row=row):
            return "" if i is None or i >= len(_row) else _row[i]
        rid = squash(cell(ii))
        if rid:
            rows.append((r, rid, squash(cell(ni)), row))

    names = collections.Counter(n for _, _, n, _ in rows if n)
    cands = []
    for r, rid, name, row in rows:
        if rid in done:
            continue
        bad = diagnose(name)
        if names[name] > 1:
            bad = bad + ["двійник"]
        if not bad or (args.only_dups and "двійник" not in bad):
            continue

        def cell(i, _row=row):
            return "" if i is None or i >= len(_row) else _row[i]
        cands.append({
            "row": r, "id": rid, "old": name, "bad": bad,
            "fid": file_id_of(cell(fi)),
            "opys": squash(cell(oi)) if oi is not None else "",
            "fields": {c: squash(cell(col(c))) for c in facets if squash(cell(col(c)))},
            "dup_of": names[name] if names[name] > 1 else 1,
        })

    # різнорідні спершу: спочатку унікальні назви, найбільші однотипні масиви
    # в самий кінець (їх дешевше добити патерном, коли решта вже зроблена)
    cands.sort(key=lambda c: (is_bulk(c), c["dup_of"], c["id"]))
    total = len(cands)
    tail = cands[args.offset:]
    batch = tail if args.n <= 0 else tail[:args.n]
    print(f"{args.shelf}: до роботи {total}, беру {len(batch)}")

    from concurrent.futures import ThreadPoolExecutor

    def grab(c):
        text, dname = file_text(c["fid"]) if c["fid"] else ("", "")
        c["drive_name"] = dname
        c["text"] = snippet(text, args.chars)
        return c

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        batch = list(ex.map(grab, batch))

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"shelf": args.shelf, "remaining": total, "cards": batch},
                  f, ensure_ascii=False, indent=1)

    for c in ([] if args.quiet else batch):
        f = ", ".join(f"{k}={v}" for k, v in c["fields"].items())
        print(f"\n[{c['id']}] {'/'.join(c['bad'])}"
              f"{' ×' + str(c['dup_of']) if c['dup_of'] > 1 else ''}")
        print(f"  було: {c['old'][:95]}")
        if c["drive_name"]:
            print(f"  файл: {c['drive_name'][:95]}")
        if f:
            print(f"  поля: {f}")
        if c["opys"]:
            print(f"  опис: {c['opys'][:150]}")
        print(f"  текст: {c['text'] or '(не прочитано)'}")

    unread = sum(1 for c in batch if not c["text"])
    print(f"\n{args.out}\nу партії {len(batch)}, без тексту {unread}, "
          f"лишиться після партії {total - len(batch)}")


if __name__ == "__main__":
    main()
