"""Transfer validated diary events between a private Space Page and the local helper."""
import argparse
import base64
import json
import re
import sys

from journal import ID, append, empty, encode, validate, verify


MARKER = "BENEDIKTYCH-SPACE-1"
RECORD = re.compile(r"BD1\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)")


def read_blocks(blocks):
    if not isinstance(blocks,list) or not any(
            isinstance(b,str) and b.strip()==MARKER for b in blocks):
        raise ValueError("Не найдена полная страница дневника Бенедиктыча.")
    book = empty()
    for block in blocks:
        if not isinstance(block,str):
            raise ValueError("Нужны полные Markdown-тексты всех блоков.")
        for line in block.splitlines():
            line=line.strip()
            if not line.startswith("BD1."):
                continue
            match = RECORD.fullmatch(line)
            if not match:
                raise ValueError("Повреждена запись страницы. Сохранение прервано.")
            key,token=match.groups()
            entry=json.loads(base64.b64decode(token+"="*(-len(token)%4),altchars=b"-_",validate=True))
            validate(entry)
            if key!=entry["id"] or not ID.fullmatch(key):
                raise ValueError("Запись страницы имеет другой идентификатор.")
            if key in book["entries"] and book["entries"][key]!=entry:
                raise ValueError("В дневнике два разных значения одной записи.")
            book["entries"][key]=entry
    return verify(book)


def prepare(blocks, entries):
    book=read_blocks(blocks)
    previous=set(book["entries"])
    append(book,entries)
    updates=[]
    for key,e in book["entries"].items():
        if key not in previous:
            token=base64.urlsafe_b64encode(encode(e)).decode("ascii").rstrip("=")
            updates.append(f"BD1.{key}.{token}")
    return updates


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["read","prepare"])
    args=parser.parse_args()
    try:
        payload=json.load(sys.stdin)
        result=read_blocks(payload["blocks"]) if args.action=="read" else prepare(payload["blocks"],payload["entries"])
        print(json.dumps(result,ensure_ascii=False))
    except (TypeError,KeyError,ValueError) as exc:
        sys.exit(str(exc))
