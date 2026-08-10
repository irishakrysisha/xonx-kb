"""Перейменувати картки каталогу за конвенцією «Тип → предмет, сторони в описі».

Конвенція (Ірина, 2026-08-10): назва картки описує ТИП документа і його ПРЕДМЕТ,
а не сторони. Хто сторони — видно в «Опис». Причина: назва має відповідати на
питання «чи згодиться це мені для нового документа», а не «чий це кейс».

    Договір послуг на розробку ПЗ — про-виконавця
    Ліцензійний договір на ТМ — про-ліцензіара
    Дод. угода до MSA — зміна обсягу послуг

Що робить:
  1) знаходить картки зі ЗЛАМАНОЮ назвою (обрізане «…», сирий абзац документа,
     ALL CAPS, назва файлу з датою-префіксом, крихти папки, контрольні символи);
  2) читає сам файл з Drive (Google Docs / PDF / DOCX / PPTX / XLSX / старий .doc);
  3) Claude Sonnet пише назву за конвенцією + дописує сторони в «Опис»;
  4) пише «Назва» (+ «Опис») в шит: читаємо FORMULA, пишемо RAW, тому
     гіперлінки в «Файл» не сплющуються (баг 17.06);
  5) чекпойнт rename_ckpt.json — повторний запуск не переробляє зроблене.

Запуск:
    cd knowledge_base
    ANTHROPIC_API_KEY=<з ../anonymizer-bot/.env> PYTHONPATH=. python3 rename_cards.py \
        --limit 20 --dry-run          # пілот: показати before/after, нічого не писати
    ... python3 rename_cards.py --shelf Прецеденти --apply
    ... python3 rename_cards.py --apply            # весь каталог

Прапорці: --shelf NAME (одна полиця) · --limit N · --apply (без нього dry-run)
          · --only-ids PRE-0001,PRE-0002 · --model
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import warnings

warnings.filterwarnings("ignore")

from kb_api import KB
from kb_schema import NAME_COL, SUMMARY_COL, TABLES

CKPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rename_ckpt.json")
MAX_NAME = 70          # цільова довжина нової назви
LONG_NAME = 90         # понад це — вже не назва, а абзац документа
TEXT_CHARS = 12000        # скільки тексту документа даємо моделі
BATCH = 250               # порція: після кожної пишемо в шит і чекпойнт
CRUMB_RE = re.compile(r"^\s*(Папка\s*\(контекст[^)]*\)\s*:|\[Папка[^\]]*\])\s*", re.I)


# --- детектор зламаної назви -------------------------------------------------

def diagnose(name):
    """Список проблем назви. Порожній список = назва вважається доброю."""
    n = (name or "").strip()
    bad = []
    if not n:
        return ["порожня"]
    if CRUMB_RE.match(n):
        bad.append("крихти папки")
    if "…" in n or n.endswith("..."):
        bad.append("обрізане")
    # Сама лише довжина — слабкий сигнал: «Fintech Farm — плани реструктуризації
    # (IP + кіпрська структура, 02.2025)» це 72 знаки і цілком добра назва.
    # Зламане — це сирий абзац документа, а він майже завжди довший за 90.
    if len(n) > LONG_NAME:
        bad.append("задовге")
    if re.search(r"[\x00-\x1f]", n):
        bad.append("контрольні символи")
    if re.match(r"^\d{6}[\s\-_.]", n):
        bad.append("дата-префікс")
    if re.search(r"\.(docx?|pdf|pptx?|xlsx?|rtf)$", n, re.I):
        bad.append("розширення файлу")
    letters = [c for c in n if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.7:
        bad.append("ALL CAPS")
    if re.search(r"-{4,}|_{4,}", n):
        bad.append("сміттєві розділювачі")
    return bad


# --- видобування тексту ------------------------------------------------------

def local_convert(data, suffix, to="txt"):
    """Старий .doc/.rtf через macOS textutil (у shared _extract немає — не крос-платформно)."""
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
        f.write(data)
        src = f.name
    dst = src + "." + to
    try:
        subprocess.run(["textutil", "-convert", to, src, "-output", dst],
                       check=True, capture_output=True, timeout=60)
        with open(dst, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read()
    except Exception:
        return ""
    finally:
        for p in (src, dst):
            try:
                os.unlink(p)
            except OSError:
                pass


# googleapiclient service НЕ потокобезпечний (спільний http-обʼєкт) — під
# кількома воркерами частина відповідей приходить битою і файл «не читається».
# Тому кожен потік отримує власний drive-сервіс на тих самих credentials.
_local = threading.local()


def thread_drive():
    if getattr(_local, "drive", None) is None:
        from googleapiclient.discovery import build

        from kb_client import _creds
        _local.drive = build("drive", "v3", credentials=_creds(),
                             cache_discovery=False)
    return _local.drive


def file_text(file_id):
    """Текст файлу + його назва на Drive. ('', '') якщо не прочитався."""
    drive = thread_drive()
    try:
        meta = drive.files().get(fileId=file_id, fields="id,name,mimeType",
                                 supportsAllDrives=True).execute()
    except Exception:
        return "", ""
    name, mt = meta.get("name", ""), meta.get("mimeType", "")
    try:
        if mt == "application/vnd.google-apps.document":
            data = drive.files().export(fileId=file_id, mimeType="text/plain").execute()
            return data.decode("utf-8", "ignore"), name
        if mt.startswith("application/vnd.google-apps"):
            return "", name          # таблиці/слайди Google — не критично
        data = drive.files().get_media(fileId=file_id, supportsAllDrives=True).execute()
        if mt == "application/pdf":
            import io
            import pypdf
            rd = pypdf.PdfReader(io.BytesIO(data))
            return "\n".join((p.extract_text() or "") for p in rd.pages[:20]), name
        if mt.endswith("wordprocessingml.document"):
            import io
            import docx
            return "\n".join(p.text for p in docx.Document(io.BytesIO(data)).paragraphs), name
        if mt.endswith("presentationml.presentation"):
            import io
            import pptx
            out = []
            for sl in pptx.Presentation(io.BytesIO(data)).slides:
                out += [sh.text_frame.text for sh in sl.shapes if sh.has_text_frame]
            return "\n".join(out), name
        if mt.endswith("spreadsheetml.sheet"):
            import io
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            out = []
            for ws in wb.worksheets[:5]:
                for row in ws.iter_rows(max_row=60, values_only=True):
                    out.append(" ".join(str(c) for c in row if c is not None))
            return "\n".join(out), name
        if mt.startswith("text/") or mt.endswith("/xml"):
            return data.decode("utf-8", "ignore"), name
        if mt == "application/msword" or name.lower().endswith(".doc"):
            return local_convert(data, ".doc"), name
        if mt == "application/rtf" or name.lower().endswith(".rtf"):
            return local_convert(data, ".rtf"), name
    except Exception:
        return "", name
    return "", name


# --- LLM ---------------------------------------------------------------------

SYS = """Ти перейменовуєш картки юридичної бази знань X-ON-X. Тобі дають текст
документа і поточну (зламану) назву картки. Поверни СТРОГО один JSON-обʼєкт:
{"name": "...", "parties": "...", "subject": "...", "kind": "..."}

КОНВЕНЦІЯ НАЗВИ — «тип → предмет», БЕЗ сторін:
• Починай з ТИПУ документа: «Договір послуг», «Ліцензійний договір», «NDA»,
  «Статут», «Дод. угода до MSA», «Протокол загальних зборів», «Довіреність»,
  «Меморандум», «Позовна заява».
• Далі ПРЕДМЕТ через прийменник або тире: «на розробку ПЗ», «на торговельну
  марку», «— зміна обсягу послуг».
• Якщо документ явно односторонній, додай орієнтацію: «— про-виконавця»,
  «— про-ліцензіара», «— про-замовника», «— взаємний».
• НЕ вставляй у назву: імена сторін і клієнтів, суми, назви файлів, ALL CAPS,
  лапки, розширення файлів, шлях до папки. Це строго: «ESOP — план опціонів
  для менеджменту Fintech Farm Ltd» НЕ підходить (є сторона), треба «ESOP —
  правила плану опціонів для менеджменту». Назви компаній і людей ідуть у
  "parties", навіть якщо вони в назві файлу.
• ВИНЯТОК про номер/період: якщо документ серійний (акт, специфікація, інвойс,
  дод. угода, протокол, опціонна угода) і без номера чи періоду його не
  відрізнити від сусідніх — додай номер або період: «Акт №14 до SOW2 —
  послуги з підтримки ПЗ», «Специфікація №03/2022 — розробка боту доставки».
• ВИНЯТОК про сторону: якщо це ПІДПИСАНИЙ одноразовий екземпляр із масової
  серії (наприклад одна з сотень опціонних угод із конкретним працівником) і
  сторона — ЄДИНА ознака, якою він відрізняється від сусідніх, додай прізвище
  або назву сторони в хвіст через тире: «ESOP — опціонна угода
  (non-qualifying) — Мандрик». Для версій того самого документа замість
  сторони став редакцію: «ESOP — правила плану опціонів (ред. 15.04.2022)».
  Це НЕ стосується шаблонів і типових документів — там сторін бути не має.

Також поверни "kind": "instance" якщо це підписаний одноразовий екземпляр із
серії, "version" якщо це редакція документа, інакше "generic".
• Довжина до 70 знаків. Не обрізай на пів-слова і не став «…».
• Мова: українська. Терміни-абревіатури лишай як є (NDA, SPA, SHA, DPA, MSA,
  SOW, ESOP, SAFE, EULA, KYC, POA). Якщо документ — англомовна стандартна
  форма, чия назва і є терміном («Agile software development agreement»),
  можна лишити англійською.

ІНШІ ПОЛЯ:
• "parties" — хто сторони, коротко («ТОВ «Авеллум Партнерс» — АО «Авеллум»»).
  Порожньо, якщо це бланк/шаблон без сторін або сторони не названі.
• "subject" — одне речення суті документа (для «Опис»). Без ключових слів.

Якщо тексту недостатньо, спирайся на назву файлу на Drive і поточну назву —
але все одно дай назву за конвенцією, не копію сміття."""


def make_llm(model, system=None):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        sys.exit("нема ANTHROPIC_API_KEY (візьми з ../anonymizer-bot/.env)")
    import anthropic
    client = anthropic.Anthropic(api_key=key)
    sys_prompt = system or SYS      # інші інструменти передають свій

    def run(cur_name, drive_name, shelf, fields, text, note=""):
        ctx = (f"Полиця: {shelf}\n"
               f"Поточна назва картки: {cur_name!r}\n"
               f"Назва файлу на Drive: {drive_name!r}\n"
               f"Поля картки: {json.dumps(fields, ensure_ascii=False)}\n"
               + (f"\n{note}\n" if note else "")
               + f"\n--- текст документа ---\n{text[:TEXT_CHARS]}")
        last = None
        for attempt in range(5):
            try:
                msg = client.messages.create(
                    model=model, max_tokens=400, system=sys_prompt,
                    messages=[{"role": "user", "content": ctx}])
                raw = msg.content[0].text.strip()
                m = re.search(r"\{.*\}", raw, re.S)
                return json.loads(m.group(0) if m else raw)
            except Exception as e:
                last = e
                time.sleep(4 * (attempt + 1))
        print(f"    LLM не відповів: {last}")
        return None

    return run


# --- допоміжне ---------------------------------------------------------------

def a1(row, col):
    s = ""
    while col:
        col, rem = divmod(col - 1, 26)
        s = chr(65 + rem) + s
    return f"{s}{row}"


def squash(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


HL = re.compile(r'=HYPERLINK\("([^"]+)"', re.I)


def link_of(cell):
    m = HL.search(str(cell or ""))
    return m.group(1) if m else str(cell or "").strip()


def file_id_of(cell):
    m = re.search(r"/d/([A-Za-z0-9_-]{20,})|[?&]id=([A-Za-z0-9_-]{20,})", link_of(cell))
    return (m.group(1) or m.group(2)) if m else ""


def clean_name(n):
    n = squash(unicodedata.normalize("NFC", n or ""))
    n = n.strip(" \"'«»—-–·.")
    if len(n) > MAX_NAME:                      # ріжемо по слову, не по літері
        cut = n[:MAX_NAME].rsplit(" ", 1)[0]
        n = cut or n[:MAX_NAME]
    return n


def load_ckpt():
    if os.path.exists(CKPT):
        with open(CKPT, encoding="utf-8") as f:
            return json.load(f)
    return {"done": {}, "skipped": {}}


def save_ckpt(c):
    with open(CKPT, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=1)


# --- основне -----------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shelf", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only-ids", default="")
    ap.add_argument("--fix-dups", action="store_true",
                    help="перейменувати картки, чиї назви повторюються на полиці")
    ap.add_argument("--workers", type=int, default=6,
                    help="паралельних воркерів (Drive + LLM); 6 — безпечно щодо лімітів")
    ap.add_argument("--model", default=os.environ.get("KB_LLM_MODEL", "claude-sonnet-4-6"))
    args = ap.parse_args()
    apply = args.apply and not args.dry_run

    kb = KB()
    llm = make_llm(args.model)
    ckpt = load_ckpt()
    only = {x.strip() for x in args.only_ids.split(",") if x.strip()}
    shelves = [args.shelf] if args.shelf else list(TABLES)

    grand = {"looked": 0, "broken": 0, "renamed": 0, "noread": 0, "failed": 0}
    for shelf in shelves:
        ws = kb.ws(shelf)
        vals = ws.get(f"A1:Z{ws.row_count}", value_render_option="FORMULA")
        if not vals:
            continue
        hdr = vals[0]

        def idx(c):
            return hdr.index(c) if c in hdr else None

        ni, oi = idx(NAME_COL), idx(SUMMARY_COL)
        ii = idx("ID")
        fi = idx("Файл") if "Файл" in hdr else idx("Папка на Drive")
        if ni is None or ii is None:
            print(f"{shelf}: нема «{NAME_COL}»/«ID», пропуск")
            continue

        facets = [c for c in ("Категорія", "Тип документа", "Право", "Сфера",
                              "Форма", "Напрям", "Формат") if c in hdr]

        # у режимі --fix-dups «зламане» = назва, що повторюється на полиці:
        # однакові назви на десятках карток роблять полицю нечитною
        dup_names = set()
        if args.fix_dups:
            counts = collections.Counter(
                squash(row[ni]) for row in vals[1:]
                if ni < len(row) and squash(row[ni]))
            dup_names = {n for n, k in counts.items() if k > 1}
            print(f"{shelf}: назв-двійників {len(dup_names)} на "
                  f"{sum(counts[n] for n in dup_names)} картках")

        # 1) зібрати кандидатів (дешево, без сітки)
        cands = []
        for r, row in enumerate(vals[1:], start=2):
            def cell(i, _row=row):
                return "" if i is None or i >= len(_row) else _row[i]

            rid, name = squash(cell(ii)), squash(cell(ni))
            if not rid:
                continue
            grand["looked"] += 1
            if only and rid not in only:
                continue
            if not only and not args.fix_dups and rid in ckpt["done"]:
                continue
            bad = diagnose(name)
            if args.fix_dups and name in dup_names:
                bad = bad + ["двійник"]
            if not bad:
                continue
            grand["broken"] += 1
            if args.limit and len(cands) >= args.limit:
                continue
            cands.append({
                "row": r, "id": rid, "name": name, "bad": bad,
                "fid": file_id_of(cell(fi)),
                "opys": squash(cell(oi)) if oi is not None else "",
                "fields": {c: squash(cell(idx(c))) for c in facets if squash(cell(idx(c)))},
            })

        # 2) читання файлу + LLM — паралельно, це вся вага роботи
        def work(c):
            if not c["fid"]:
                return c, None, "нема файлу"
            text, dname = file_text(c["fid"])
            if not text.strip() and not dname:
                return c, None, "файл не прочитано"
            note = ""
            if "двійник" in c["bad"]:
                note = (f"УВАГА: назва {c['name']!r} вже стоїть на кількох картках цієї "
                        "полиці. Дай НОВУ назву з розрізняльною ознакою за правилами "
                        "винятків (сторона в хвості для підписаного екземпляра, "
                        "редакція для версії, номер для серійного документа). "
                        "Не повертай ту саму назву.")
            out = llm(c["name"], dname, shelf, c["fields"], text, note=note)
            if not out or not squash(out.get("name")):
                return c, None, "LLM без назви"
            return c, out, None

        def flush(updates):
            """Записати порцію і зафіксувати чекпойнт.

            Пишемо ПОРЦІЯМИ, а не в кінці полиці: прогін по прецедентах іде
            близько години, і падіння на 55-й хвилині не має з'їдати всю роботу.
            """
            if not (apply and updates):
                return
            for i in range(0, len(updates), 400):
                chunk = updates[i:i + 400]
                for attempt in range(6):
                    try:
                        kb.ss.values_batch_update({"valueInputOption": "RAW",
                                                   "data": chunk})
                        break
                    except Exception as e:
                        if attempt == 5:
                            raise
                        print(f"    retry write ({e})")
                        time.sleep(10 * (attempt + 1))
                time.sleep(1)
            save_ckpt(ckpt)

        shown, written = 0, 0
        for start in range(0, len(cands), BATCH):
            slice_ = cands[start:start + BATCH]
            results = []
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=args.workers) as ex:
                for i, res in enumerate(ex.map(work, slice_), start=1):
                    results.append(res)
                    if i % 50 == 0:
                        print(f"    {shelf}: опрацьовано {start + i}/{len(cands)}")

            updates = []
            for c, out, err in results:
                if err:
                    grand["noread" if "файл" in err else "failed"] += 1
                    ckpt["skipped"][c["id"]] = err
                    continue
                new_name = clean_name(out["name"])
                if "двійник" in c["bad"] and new_name == c["name"]:
                    grand["failed"] += 1
                    ckpt["skipped"][c["id"]] = "LLM повернув ту саму назву"
                    continue
                if diagnose(new_name):
                    grand["failed"] += 1
                    ckpt["skipped"][c["id"]] = f"нова назва теж погана: {new_name!r}"
                    continue

                # «Опис»: сторони переїжджають сюди, бо з назви ми їх забрали
                new_opys = None
                if oi is not None:
                    base = c["opys"]
                    if not base or diagnose(base) or len(base) < 40:
                        base = squash(out.get("subject")) or base
                    parties = squash(out.get("parties"))
                    if parties and parties.lower() not in base.lower():
                        base = (base.rstrip(". ") + ". " if base else "") + f"Сторони: {parties}."
                    if base and base != c["opys"]:
                        new_opys = base[:900]

                updates.append({"range": f"'{shelf}'!{a1(c['row'], ni + 1)}",
                                "values": [[new_name]]})
                if new_opys:
                    updates.append({"range": f"'{shelf}'!{a1(c['row'], oi + 1)}",
                                    "values": [[new_opys]]})
                ckpt["done"][c["id"]] = {"old": c["name"], "new": new_name, "shelf": shelf}
                grand["renamed"] += 1
                if shown < 25:
                    print(f"  [{c['id']}] {', '.join(c['bad'])}\n      було: {c['name'][:78]}"
                          f"\n      стало: {new_name}")
                    if new_opys:
                        print(f"      опис: {new_opys[:110]}")
                    shown += 1

            flush(updates)
            written += len(updates)
            print(f"{shelf}: порція {start // BATCH + 1} — {len(updates)} cell-updates")

        print(f"{shelf}: {len(cands)} кандидатів, {written} cell-updates усього")
    print(f"\nпереглянуто {grand['looked']} · зламаних {grand['broken']} · "
          f"перейменовано {grand['renamed']} · файл не прочитано {grand['noread']} · "
          f"невдач {grand['failed']}")
    if not apply:
        print("DRY RUN — у таблицю нічого не записано (додай --apply).")


if __name__ == "__main__":
    main()
