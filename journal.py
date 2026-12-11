"""Portable personal health ledger for Codex. Python 3.9+, standard library."""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timezone
from urllib.parse import quote, urlencode, urlsplit
from nutrition import clock, next_meal, validate_plan
from personalization import memory, personalize_plan, validate_preference


HOME = Path(__file__).resolve().parent / ".benediktych"
REMOTE_FILE = "personal/diary.json"
ID = re.compile(r"[A-Za-z0-9_-]{6,90}\Z")
KINDS = {"meal", "nutrition", "lab", "measure", "course", "intake", "symptom", "evidence", "profile", "preference"}
TRUSTED = ("cr.minzdrav.gov.ru", "grls.rosminzdrav.ru", "grls.minzdrav.gov.ru",
           "nice.org.uk", "who.int", "dailymed.nlm.nih.gov", "medlineplus.gov",
           "fda.gov", "ema.europa.eu", "cochranelibrary.com", "fdc.nal.usda.gov",
           "canada.ca","cdc.gov","nal.usda.gov")


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Lock:
    def __enter__(self):
        HOME.mkdir(parents=True, exist_ok=True)
        self.file = (HOME / "lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX)
        except BaseException:
            self.file.close()
            raise

    def __exit__(self, *_):
        self.file.close()


def empty():
    return {"format": "benediktych-1", "entries": {}}


def required_text(data, *keys):
    for key in keys:
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f"Заполните поле {key}.")


def day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Нужна дата в формате ГГГГ-ММ-ДД.")
    return date.fromisoformat(value)


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def validate(entry):
    if not isinstance(entry, dict) or not ID.fullmatch(str(entry.get("id", ""))):
        raise ValueError("Укажите постоянный строковый id записи.")
    if not isinstance(entry["id"],str) or entry.get("kind") not in KINDS:
        raise ValueError("Проверьте id и тип записи.")
    kind, data = entry["kind"], entry.get("data")
    day(entry.get("date"))
    if not isinstance(data, dict):
        raise ValueError("Для записи нужны структурированные данные.")
    required_text(data,"name")
    if entry.get("replaces") is not None and (not isinstance(entry["replaces"],str) or not ID.fullmatch(entry["replaces"])):
        raise ValueError("Проверьте id исправляемой записи.")
    if kind == "meal":
        if data.get("status") not in ("планирую","съедено"):
            raise ValueError("Уточните, съедено блюдо или только рассматривается.")
        if data.get("time"):
            clock(data["time"])
        if "food_tags" in data and (not isinstance(data["food_tags"],list) or
                not all(isinstance(v,str) and v.strip() for v in data["food_tags"])):
            raise ValueError("Укажите названия съеденных продуктов списком.")
        if "routine" in data and type(data["routine"]) is not bool:
            raise ValueError("Укажите true или false для признака обычного дня.")
        lo, hi = data.get("kcal_min"), data.get("kcal_max")
        if not number(lo) or not number(hi) or not 0 <= lo <= hi:
            raise ValueError("Нужен диапазон килокалорий для съеденной порции.")
    elif kind=="preference":
        validate_preference(data)
        if data.get("until") and day(data["until"])<day(entry["date"]):
            raise ValueError("Дата окончания пожелания раньше его начала.")
    elif kind=="nutrition":
        validate_plan(data)
    elif kind in ("lab","measure"):
        required_text(data,"value","unit","source")
    elif kind == "course":
        if data.get("status") not in ("предложен","назначен","принимаю","завершён","приостановлен"):
            raise ValueError("Уточните статус курса.")
        for key in ("start","end","planned_end"):
            if data.get(key):
                day(data[key])
        if data.get("end") and data.get("start") and data["end"] < data["start"]:
            raise ValueError("Окончание курса раньше начала.")
    elif kind == "intake":
        if data.get("status") not in ("принято","пропущено"):
            raise ValueError("Уточните, был ли фактический приём.")
    elif kind == "evidence":
        required_text(data,"claim","source","url","applicability","published","checked")
        if (day(data["checked"])-datetime.now(timezone.utc).date()).days > 1:
            raise ValueError("Дата проверки источника находится в будущем.")
        url = urlsplit(data["url"])
        host = (url.hostname or "").lower()
        if url.scheme != "https" or url.username or url.password or not any(host == a or host.endswith("."+a) for a in TRUSTED):
            raise ValueError("Для базы знаний нужна прямая HTTPS-ссылка на поддерживаемое медицинское ведомство или справочник.")
        if url.path in ("","/") and not url.query:
            raise ValueError("Укажите конкретную инструкцию, рекомендацию или статью.")


def active(book):
    expired = {e.get("replaces") for e in book["entries"].values()}
    return [e for key,e in book["entries"].items() if key not in expired]


def append(book, entries):
    changed = 0
    for e in entries:
        validate(e)
        key = e["id"]
        old = book["entries"].get(key)
        if old == e:
            continue
        if old is not None:
            raise ValueError("Этот id уже существует. Для исправления задайте новый id и поле replaces.")
        previous = e.get("replaces")
        if previous:
            anchor = book["entries"].get(previous)
            if not anchor or anchor["kind"] != e["kind"] or any(item.get("replaces")==previous for item in book["entries"].values()):
                raise ValueError("Исправляемая запись отсутствует, уже исправлена или имеет другой тип.")
        book["entries"][key] = e
        changed += 1
    return changed


def verify(book):
    if not isinstance(book,dict) or book.get("format") != "benediktych-1" or not isinstance(book.get("entries"),dict):
        raise ValueError("Формат дневника не распознан.")
    pending = dict(book["entries"])
    checked = empty()
    for key,e in pending.items():
        validate(e)
        if key != e["id"]:
            raise ValueError("Ключ записи расходится с её id.")
    while pending:
        ready = [k for k,e in pending.items() if not e.get("replaces") or e["replaces"] in checked["entries"]]
        if not ready:
            raise ValueError("Нарушены связи исправлений.")
        append(checked, [pending.pop(k) for k in ready])
    return checked


class ApiError(ValueError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"GitHub API недоступен или недостаточно прав (HTTP {status or 'неизвестен'}).")


def api(path, method="GET", payload=None):
    command = ["gh","api","--hostname","github.com","--method",method,path]
    if payload is not None:
        command += ["--input","-"]
    try:
        result = subprocess.run(command, input=encode(payload) if payload is not None else None,
                                capture_output=True, timeout=45)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Для этого подключения нужен авторизованный GitHub CLI. Доступны перенос файла и работа через подключение GitHub в Codex.") from exc
    if result.returncode:
        match = re.search(rb"HTTP\s+(\d{3})",result.stderr)
        raise ApiError(int(match.group(1)) if match else None)
    return json.loads(result.stdout)


class PersonalRepo:
    def __init__(self, name):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+",name,re.ASCII):
            raise ValueError("Укажите репозиторий в виде владелец/название.")
        owner = api("user")["login"]
        self.path = "repos/" + name
        repo = api(self.path)
        if (repo["owner"]["login"].lower() != owner.lower() or repo["owner"]["type"] != "User"
                or repo["private"] is not True or repo.get("visibility","private") != "private"
                or repo.get("fork") or repo.get("is_template") or repo.get("archived")):
            raise ValueError("Выберите свой отдельный закрытый репозиторий для дневника.")
        self.branch = repo["default_branch"]
        self.contents = self.path + "/contents/" + REMOTE_FILE

    def read(self):
        try:
            result = api(self.contents+"?"+urlencode({"ref":self.branch}))
        except ApiError as exc:
            if exc.status == 404:
                # Confirm access to the branch before treating a missing file as a new diary.
                api(self.path+"/branches/"+quote(self.branch,safe=""))
                return empty(), None
            raise
        blob = result if result.get("encoding") == "base64" else api(self.path+"/git/blobs/"+result["sha"])
        if blob.get("encoding") != "base64":
            raise ValueError("Не удалось прочитать облачный дневник.")
        return verify(json.loads(base64.b64decode(blob["content"]))), result["sha"]

    def write(self, book, sha):
        request = {"branch":self.branch,"message":"Обновить личный дневник",
                   "content":base64.b64encode(encode(book)).decode("ascii")}
        if sha:
            request["sha"] = sha
        api(self.contents,"PUT",request)


def load_local():
    path = HOME/"diary.json"
    if not path.exists():
        path = HOME.parent/REMOTE_FILE
    return verify(json.loads(path.read_bytes())) if path.exists() else empty()


def remote_update(repo, entries):
    for attempt in range(3):
        book,sha = repo.read()
        changed = append(book,entries)
        if sha is not None and not changed:
            return book
        try:
            repo.write(book,sha)
        except ApiError as exc:
            if exc.status not in (409,422) or attempt == 2:
                raise
            time.sleep(.3*(attempt+1))
            continue
        confirmed,_ = repo.read()
        if not all(confirmed["entries"].get(e["id"]) == e for e in entries):
            raise ValueError("Облачную запись не удалось подтвердить. Повторите с прежними id.")
        return confirmed


def overview(book, chosen):
    today = day(chosen)
    rows = active(book)
    meals = [e["data"] for e in rows if e["kind"] == "meal" and e["date"] == chosen and e["data"]["status"]=="съедено"]
    courses = []
    for e in rows:
        d = e["data"]
        if e["kind"] != "course" or not d.get("start") or d["status"] == "предложен" or d["start"] > chosen:
            continue
        end = min(today,day(d["end"])) if d.get("end") else today
        days = (end-day(d["start"])).days+1 if d.get("end") or d["status"]=="принимаю" else None
        courses.append({"name":d["name"],"status":d["status"],"calendar_days":days,"start":d["start"],"end":d.get("end")})
    return {"date":chosen,"meal_count":len(meals),"kcal_min":sum(d["kcal_min"] for d in meals) if meals else None,
            "kcal_max":sum(d["kcal_max"] for d in meals) if meals else None,"courses":courses}


def main():
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action",required=True)
    actions.add_parser("add",help="JSON-запись или массив из stdin")
    actions.add_parser("status")
    actions.add_parser("review").add_argument("date")
    actions.add_parser("memory",help="Пожелания владельца и наблюдения по дневнику").add_argument("date")
    actions.add_parser("list").add_argument("--kind",choices=sorted(KINDS))
    actions.add_parser("day").add_argument("date")
    nxt = actions.add_parser("next")
    nxt.add_argument("date")
    nxt.add_argument("time")
    nxt.add_argument("--complete",action="store_true",help="Человек подтвердил весь рацион до текущего момента")
    actions.add_parser("connect").add_argument("repository")
    for name in ("export","import"):
        actions.add_parser(name).add_argument("file",type=Path)
    args = parser.parse_args()
    with Lock():
        cfg = HOME/"cloud.json"
        saved_name = json.loads(cfg.read_bytes())["repository"] if cfg.exists() else None
        name = args.repository if args.action=="connect" else saved_name
        if saved_name and saved_name != name:
            raise ValueError("Эта копия уже привязана к другому дневнику.")
        repo = PersonalRepo(name) if name else None
        entries = []
        if args.action=="connect":
            entries = list(load_local()["entries"].values())
        if args.action=="add":
            data = json.load(sys.stdin)
            entries = data if isinstance(data,list) else [data]
            if not entries:
                raise ValueError("Нет записей для добавления.")
        if args.action=="import":
            loaded = verify(json.loads(args.file.read_bytes()))
            entries = list(loaded["entries"].values())
        if repo and saved_name and repo.read()[1] is None:
            raise ValueError("Ранее подключённый файл пропал из закрытой копии. Проверьте репозиторий и восстановите последнюю копию дневника.")
        if repo:
            book = remote_update(repo,entries) if args.action in ("connect","import","add") else repo.read()[0]
        else:
            book = load_local()
            append(book,entries)
        atomic(HOME/"diary.json",encode(book))
        if args.action=="connect":
            atomic(cfg,encode({"repository":name}))
        result = {"storage":name or "local","entries":len(book["entries"])}
        if args.action=="list":
            result = sorted((e for e in active(book) if not args.kind or e["kind"]==args.kind),key=lambda e:e["date"])
        elif args.action=="day":
            result = overview(book,args.date)
        elif args.action=="next":
            day(args.date)
            rows = active(book)
            result = personalize_plan(next_meal(rows,args.date,args.time,args.complete),memory(rows,args.date,args.time))
        elif args.action=="memory":
            day(args.date)
            result = memory(active(book),args.date)
        elif args.action=="review":
            as_of = day(args.date)
            result = [e for e in active(book) if e["kind"]=="evidence"
                      and (as_of-day(e["data"]["checked"])).days >= 90]
        elif args.action=="export":
            raw = encode(book)
            if args.file.exists() and args.file.read_bytes() != raw:
                raise ValueError("Укажите новое имя файла для экспорта.")
            atomic(args.file,raw)
            result.update(file=str(args.file),sha256=hashlib.sha256(raw).hexdigest())
        print(json.dumps(result,ensure_ascii=False,allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as exc:
        sys.exit(str(exc))
