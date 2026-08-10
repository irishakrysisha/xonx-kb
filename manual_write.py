"""ПИСАР: записати РУЧНІ рішення Бази у каталог через kb_api.

Вхід: scratchpad/decisions.json = [
  {"id": <drive-file-id>, "name": ..., "table": "Прецеденти"|...,
   "fields": {"Назва":..., "Опис":..., "Категорія":..., "Тип документа":...,
              "Право":..., "Сфера":..., "Форма":..., "Напрям":..., "Формат":...,
              "Питання / тригер":..., "Джерело":..., "Ключові слова":...},
   "link": <webViewLink>, "note": <optional>}
]

Для кожного: propose(...) -> promote(..., relocate=False). Усі полиці лягають
active. Чекпойнт manual_ckpt.json (+ inbox_ckpt.json done) щоб
повторний запуск не дублював. Ретрай з бекофом на 429.
"""
import warnings; warnings.filterwarnings("ignore")
import os, sys, json, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(os.path.dirname(os.path.abspath(__file__)))

from kb_api import KB, KBError

SCRATCH = "/private/tmp/claude-501/-Users-user-Claude/47452469-acfd-4b93-a1dc-1565066e03dc/scratchpad"
DECISIONS = os.path.join(SCRATCH, "decisions.json")
HERE = os.path.dirname(os.path.abspath(__file__))
MANUAL_CKPT = os.path.join(HERE, "manual_ckpt.json")
INBOX_CKPT = os.path.join(HERE, "inbox_ckpt.json")


def load(path, default):
    return json.load(open(path)) if os.path.exists(path) else default


def retry(fn, *a, **k):
    for attempt in range(10):
        try:
            return fn(*a, **k)
        except Exception as e:
            msg = str(e)
            if any(t in msg for t in ("429","Quota","RATE_LIMIT","500","502","503","504","unavailable","Unavailable","Internal error","internal error")):
                wait = min(90, 8 * (attempt + 1))
                print(f"    (API {msg[:40]}, чекаю {wait}s)"); time.sleep(wait); continue
            raise
    raise RuntimeError("retry exhausted")


def main():
    decisions = json.load(open(DECISIONS))
    kb = KB()
    mck = load(MANUAL_CKPT, {"done": {}})
    ick = load(INBOX_CKPT, {"done": {}})

    ok = err = skip = 0
    for d in decisions:
        fid = d["id"]
        if fid in mck["done"]:
            skip += 1; continue
        table = d["table"]
        fields = dict(d["fields"])
        fields.setdefault("Файл", d.get("link", ""))
        note = d.get("note", "класифіковано вручну (Base)")
        try:
            tmp = retry(kb.propose, table, fields, drive_link=d.get("link", ""),
                        proposed_by="manual:base", note=note)
            rid = retry(kb.promote, tmp, reviewer="Base (manual)", relocate=False)
            mck["done"][fid] = {"name": d.get("name", ""), "result_id": rid, "table": table}
            ick.setdefault("done", {})[fid] = {"name": d.get("name", ""), "tid": rid,
                                               "table": table, "status": "manual"}
            ok += 1
            print(f"  [OK] {rid}  {d.get('name','')[:55]}  ({table})")
        except (KBError, Exception) as e:
            err += 1
            print(f"  [ERR] {d.get('name','')[:55]}: {e}")
        # частий флаш чекпойнту — марафон резюмиться навіть після обриву
        json.dump(mck, open(MANUAL_CKPT, "w"), ensure_ascii=False, indent=1)
        json.dump(ick, open(INBOX_CKPT, "w"), ensure_ascii=False, indent=1)

    print(f"\n--- записано {ok} | помилок {err} | пропущено(вже) {skip} ---")
    print(f"всього в manual_ckpt: {len(mck['done'])}")


if __name__ == "__main__":
    main()
