"""Знайти справжні дублікати карток на полиці за контрольною сумою файлу.

Навіщо саме md5, а не назва: після перейменування 1014 карток на Прецедентах
мають однакові назви, але однакова назва ще не робить картки дублем — це може
бути той самий документ у docx і в pdf (різні файли, обидва потрібні) або
взагалі різні документи одного типу. Остаточна ознака — `md5Checksum` файлу на
Drive: однаковий md5 = байт у байт той самий файл.

Нічого не видаляє. Тільки рахує і складає план: яку картку в групі лишити
(найменший ID = найраніша) і які є надлишковими. Видаляє окремий крок за
рішенням Ірини.

Запуск: PYTHONPATH=. python3 dedup_report.py --shelf Прецеденти
"""
import argparse
import collections
import json
import os
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import TABLES
from rename_cards import file_id_of, squash, thread_drive

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "scratchpad", "dedup_plan.json")
META = os.path.join(HERE, "scratchpad", "dedup_meta.json")


def meta(fid):
    """Метадані файлу: імʼя, розмір, md5, mime. md5 у Google-native файлів немає."""
    if not fid:
        return None
    try:
        return thread_drive().files().get(
            fileId=fid, fields="id,name,size,md5Checksum,mimeType",
            supportsAllDrives=True).execute()
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shelf", default="Прецеденти")
    ap.add_argument("--workers", type=int, default=10)
    args = ap.parse_args()

    kb = KB()
    ws = kb.ws(args.shelf)
    hdr = ws.row_values(1)
    ii, ni = hdr.index("ID"), hdr.index("Назва")
    fi = hdr.index("Файл") if "Файл" in hdr else hdr.index("Папка на Drive")
    vals = ws.get(f"A1:Z{ws.row_count}", value_render_option="FORMULA")

    cards = []
    for r in vals[1:]:
        if len(r) <= max(ii, ni) or not r[ii].strip():
            continue
        cards.append({"id": r[ii].strip(), "name": squash(r[ni]),
                      "fid": file_id_of(r[fi] if len(r) > fi else "")})
    print(f"{args.shelf}: карток {len(cards)}")

    cache = {}
    if os.path.exists(META):
        with open(META, encoding="utf-8") as f:
            cache = json.load(f)
    todo = [c for c in cards if c["fid"] and c["fid"] not in cache]
    if todo:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            for c, m in zip(todo, ex.map(lambda x: meta(x["fid"]), todo)):
                cache[c["fid"]] = m or {}
        os.makedirs(os.path.dirname(META), exist_ok=True)
        with open(META, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        print(f"метадані довантажено для {len(todo)} файлів")
    metas = [cache.get(c["fid"], {}) for c in cards]
    for c, m in zip(cards, metas):
        c["md5"] = (m or {}).get("md5Checksum", "")
        c["size"] = (m or {}).get("size", "")
        c["mime"] = (m or {}).get("mimeType", "")
        c["fname"] = (m or {}).get("name", "")

    nofile = [c for c in cards if not c["fid"]]
    unread = [c for c in cards if c["fid"] and not c["md5"]]
    print(f"без файлу: {len(nofile)} | без md5 (Google-native або недоступні): {len(unread)}")

    # ОДНЕ групування, один ключ на картку: md5 якщо є, інакше file_id.
    # Двома проходами (спершу file_id, потім md5) картка могла опинитися
    # одночасно в «лишити» однієї групи і в «видалити» іншої — план ставав
    # суперечливим. Тепер кожна картка належить рівно одній групі.
    groups = collections.defaultdict(list)
    for c in cards:
        key = c["md5"] or (f"fid:{c['fid']}" if c["fid"] else "")
        if key:
            groups[key].append(c)
    dupes = {k: v for k, v in groups.items() if len(v) > 1}
    print(f"\nгруп однакових файлів: {len(dupes)} "
          f"→ надлишкових карток {sum(len(v) - 1 for v in dupes.values())}")

    plan = []
    for key, grp in dupes.items():
        grp = sorted(grp, key=lambda c: c["id"])
        keep, drop = grp[0], grp[1:]
        same_file = len({c["fid"] for c in grp}) == 1
        plan.append({"reason": "той самий файл" if same_file else "однаковий вміст",
                     "key": key, "keep": keep["id"], "keep_name": keep["name"],
                     "drop": [c["id"] for c in drop]})
    total_drop = sum(len(p["drop"]) for p in plan)
    print(f"\nПЛАН: лишити {len(plan)} карток, видалити {total_drop} надлишкових")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"shelf": args.shelf, "plan": plan,
                   "no_file": [c["id"] for c in nofile]}, f,
                  ensure_ascii=False, indent=1)
    print(f"{OUT}")

    for p in plan[:12]:
        print(f"  [{p['reason']}] лишаємо {p['keep']} «{p['keep_name'][:52]}» "
              f"— видалити {', '.join(p['drop'][:6])}"
              f"{' …' if len(p['drop']) > 6 else ''}")

    # скільки карток з однаковою НАЗВОЮ насправді різні файли
    by_name = collections.defaultdict(list)
    for c in cards:
        if c["name"]:
            by_name[c["name"]].append(c)
    same_name_diff = 0
    for n, grp in by_name.items():
        if len(grp) > 1 and len({c["md5"] or c["fid"] for c in grp}) > 1:
            same_name_diff += len(grp)
    print(f"\nкарток з однаковою назвою, але РІЗНИМ файлом: {same_name_diff} "
          f"(їх видаляти не можна — це різні документи)")


if __name__ == "__main__":
    main()
