"""Формат слепого входа и журнала прогонов."""

import hashlib
import json
import re
from pathlib import Path

LEGACY = "semantic-v1"
PREVIOUS = "semantic-v2"
PROTOCOL = "semantic-v4"
CHECKLIST = "semantic-v5"
OBSERVED = (PROTOCOL, CHECKLIST)
SCOPED = ("semantic-v3", *OBSERVED)
SOURCES = ("application", "specification")
ROLES = (*SOURCES, "budget", "report")
REFERENCE = re.compile(r"\b(?:application|specification|budget|report):\d+\b")


def digest(value):
    data = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def code_hash(*modules):
    root = Path(__file__).parent
    return digest(
        {
            m: hashlib.sha256((root / (m + ".py")).read_bytes()).hexdigest()
            for m in modules
        }
    )


def is_rule(item):
    if not isinstance(item, dict):
        raise TypeError("Ожидается объект сравнения")
    if "code" not in item:
        return False
    code = item["code"]
    if (
        not isinstance(code, str)
        or not code.strip()
        or code != code.strip()
        or item.keys()
        & {"source_quote", "evidence_quotes", "evidence_quote", "assessment"}
    ):
        raise ValueError("Некорректный признак сравнения правила code")
    return True


def unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Повтор ключа JSON")
    return obj


def read_rows(path, hashes=None):
    rows = {}
    raw = hashlib.sha256()
    with path.open("rb") as file:
        for number, line in enumerate(file, 1):
            raw.update(line)
            try:
                row = json.loads(line.decode("utf-8"), object_pairs_hook=unique_keys)
                # В JSON допустима запись одиночного суррогата через escape.
                json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8")
                key = row.get("id") if isinstance(row, dict) else None
                if not isinstance(key, str) or not key.strip() or key != key.strip():
                    raise ValueError("Требуется непустой строковый id")
                if key in rows:
                    raise ValueError(f"Повтор id {key!r}")
                rows[key] = row
            except ValueError as exc:
                raise ValueError(f"{path}, строка {number}: {exc}") from exc
    if not rows:
        raise ValueError(f"Пустой файл {path}")
    if hashes is not None:
        hashes[path] = raw.hexdigest()
    return rows


def read_inputs(path, hashes=None):
    rows = read_rows(path, hashes)
    for key, row in rows.items():
        if row.keys() != {"id", *ROLES}:
            raise ValueError(f"{key}: ожидаются только id и четыре документа")
        for role in ROLES:
            paragraphs = row[role]
            if not isinstance(paragraphs, list) or not paragraphs:
                raise ValueError(f"{key}: нужен непустой список {role}")
            for n, text in enumerate(paragraphs, 1):
                if (
                    not isinstance(text, str)
                    or not text.strip()
                    or text.splitlines() != [text]
                    or REFERENCE.search(text)
                ):
                    raise ValueError(
                        f"{key}, {role}:{n}: нужен абзац без меток и переносов"
                    )
    return rows
