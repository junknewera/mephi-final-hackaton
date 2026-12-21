"""Офлайн-оценка извлечения документов и локальных правил."""

import argparse
import csv
import hashlib
import io
import json
import platform
import re
import sys
from pathlib import Path
from time import perf_counter

from .corpus import FILENAMES, REQUIRED

# Подтверждённые типы в findings от auditor.rules.run_rules. Любой код также
# может появиться с типом manual при нехватке данных для проверки.
REFERENCE_TYPES = {
    "budget_product": "amount",
    "budget_total": "amount",
    "contract_total": "amount",
    "report_total": "amount",
    "act_total": "amount",
    "invoice_total": "amount",
    "upd_total": "amount",
    "payment_total": "amount",
    "photo_date": "conflict",
    "contract_ref": "conflict",
    "payment_ref": "conflict",
    "missing_act": "missing",
    "missing_invoice": "missing",
    "missing_upd": "missing",
    "missing_payment": "missing",
}
CODES = set(REFERENCE_TYPES)
# Разметка 14 комплектов остаётся фиксированной. Дополнительные срабатывания
# правил попадают в FP или manual_extra по тем же критериям.
CONFIRMED_TYPES = {
    **REFERENCE_TYPES,
    "budget_report_total": "amount",
    "budget_duplicate": "conflict",
    "task_rate": "conflict",
    "application_ref": "conflict",
    "task_number": "conflict",
    "task_category": "conflict",
    "task_hours": "conflict",
    "task_deadline": "conflict",
    "task_duplicate": "conflict",
    "task_scope": "conflict",
    "task_extra": "conflict",
    "task_missing": "missing",
    "task_attachment": "missing",
}
HERE = Path(__file__).resolve().parent


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"В эталоне повторяется ключ: {key}")
        result[key] = value
    return result


def read_expected(path):
    expected = json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys
    )
    if not isinstance(expected, dict) or not expected:
        raise ValueError("Эталон должен содержать комплекты.")
    for name, pack in expected.items():
        if not re.fullmatch(r"[0-9]{2}", name) or not isinstance(pack, dict):
            raise ValueError(f"Некорректный комплект в эталоне: {name}")
        if set(pack) != {"description", "errors", "manual"}:
            raise ValueError(f"{name}: ожидаются описание, errors и manual.")
        if not isinstance(pack["description"], str) or not pack["description"].strip():
            raise ValueError(f"{name}: требуется описание.")
        for field in ("errors", "manual"):
            codes = pack[field]
            if (
                not isinstance(codes, list)
                or any(not isinstance(code, str) or code not in CODES for code in codes)
                or len(codes) != len(set(codes))
            ):
                raise ValueError(f"{name}: некорректные коды в поле {field}.")
        if set(pack["errors"]) & set(pack["manual"]):
            raise ValueError(
                f"{name}: код одновременно задан как ошибка и ручная проверка."
            )
    return expected


def classify_findings(result):
    if result.get("execution", {}).get("source") != "rules":
        raise ValueError("Ожидается результат execution.source=rules.")
    if not isinstance(result.get("findings"), list):
        raise TypeError("Ожидается список findings.")
    errors, manual = set(), set()
    for finding in result["findings"]:
        code, kind = finding.get("code"), finding.get("type")
        if not isinstance(code, str) or code not in CONFIRMED_TYPES:
            raise ValueError(f"Недопустимый code замечания: {code!r}.")
        if kind not in ("manual", CONFIRMED_TYPES[code]):
            raise ValueError(
                f"Недопустимый type замечания для code={code!r}: {kind!r}."
            )
        (manual if kind == "manual" else errors).add(code)
    return errors, manual


def compare_codes(expected, expected_manual, actual, actual_manual):
    return {
        "expected": sorted(expected),
        "actual": sorted(actual),
        "tp": sorted(expected & actual),
        "fp": sorted(actual - expected),
        "fn": sorted(expected - actual),
        "manual_expected": sorted(expected_manual),
        "manual_actual": sorted(actual_manual),
        "manual_extra": sorted(actual_manual - expected_manual),
        "manual_missing": sorted(expected_manual - actual_manual),
    }


def score(rows):
    tp, fp, fn = (sum(len(row[key]) for row in rows) for key in ("tp", "fp", "fn"))
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
    }


def pack_paths(packs, expected):
    directories = {path.name for path in packs.iterdir() if path.is_dir()}
    if directories != expected.keys():
        raise ValueError(
            f"Каталоги расходятся с эталоном. Отсутствуют: {sorted(expected.keys() - directories)}. "
            f"Лишние: {sorted(directories - expected.keys())}."
        )
    for name in sorted(expected):
        paths = {
            role: packs / name / filename
            for role, filename in FILENAMES.items()
            if (packs / name / filename).is_file()
        }
        missing = set(REQUIRED) - paths.keys()
        if missing:
            raise ValueError(
                f"{name}: отсутствуют основные документы {sorted(missing)}."
            )
        yield name, paths


def combined_sha256(files):
    digest = hashlib.sha256()
    for name, data in files:
        digest.update(name.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def evaluate(packs, base_sha, image, extract_only):
    from auditor.documents import DocumentError, load_document

    if not extract_only:
        from auditor.rules import run_rules

    root = HERE.parents[1]
    code_files = sorted((root / "auditor").rglob("*.py")) + sorted(HERE.glob("*.py"))
    expected_path = HERE / "expected.json"
    expected = read_expected(expected_path)
    rows, inputs = [], []
    started = perf_counter()
    for name, paths in pack_paths(packs, expected):
        truth = expected[name]
        row = {
            "id": name,
            "description": truth["description"],
            "expected": sorted(truth["errors"]),
            "manual_expected": sorted(truth["manual"]),
            "extraction_errors": [],
            "ocr": {},
        }
        documents = {}
        extraction_start = perf_counter()
        for role, path in paths.items():
            data = path.read_bytes()
            inputs.append((f"{name}/{path.name}", data))
            try:
                # Тот же декодер, что использует веб, с локальным OCR по умолчанию.
                document = load_document(role, path.name, data)
            except (DocumentError, KeyError) as error:
                row["extraction_errors"].append(f"{role}: {error}")
                continue
            documents[role] = document
            if document.scans:
                row["ocr"][role] = {
                    "pages": sorted(document.scans),
                    "ocr_fragments": sum(part.ocr for part in document.fragments),
                    "native_fragments": sum(
                        not part.ocr for part in document.fragments
                    ),
                }
        row["extraction_s"] = perf_counter() - extraction_start
        if not extract_only and not row["extraction_errors"]:
            rules_start = perf_counter()
            result = run_rules(documents)
            row["rules_s"] = perf_counter() - rules_start
            errors, manual = classify_findings(result)
            row.update(
                compare_codes(
                    set(truth["errors"]), set(truth["manual"]), errors, manual
                )
            )
            row["manual_details"] = [
                finding for finding in result["findings"] if finding["type"] == "manual"
            ]
        rows.append(row)
    elapsed = perf_counter() - started
    complete = not extract_only and all("actual" in row for row in rows)
    return {
        "base_sha": base_sha,
        "image": image,
        "runtime": f"Python {platform.python_version()}, {platform.machine()}",
        "expected_sha256": hashlib.sha256(expected_path.read_bytes()).hexdigest(),
        "code_sha256": combined_sha256(
            (path.relative_to(root).as_posix(), path.read_bytes())
            for path in code_files
        ),
        "packs_sha256": combined_sha256(inputs),
        "elapsed_s": elapsed,
        "extract_only": extract_only,
        "metrics": score(rows) if complete else None,
        "rows": rows,
    }


COLUMNS = (
    "Комплект",
    "Сценарий",
    "Ожидаемые ошибки",
    "Фактические ошибки",
    "FP",
    "FN",
    "Ожидаемые ручные",
    "Фактические ручные",
    "Сверх эталона (ручные)",
    "Пропуски (ручные)",
    "Извлечение, с",
    "Правила, с",
    "OCR",
    "Ошибки извлечения",
)


def numeric(value):
    return "н/д" if value is None else f"{value:.3f}"


def format_codes(codes):
    if codes is None:
        return "н/д"
    return ", ".join(codes) or "—"


def table_values(row):
    counts = [
        f"{role} стр. {', '.join(map(str, info['pages']))}"
        f" ({info['ocr_fragments']} OCR + {info['native_fragments']} текст)"
        for role, info in row["ocr"].items()
    ]
    return [
        row["id"],
        row["description"],
        *(
            format_codes(row.get(key))
            for key in (
                "expected",
                "actual",
                "fp",
                "fn",
                "manual_expected",
                "manual_actual",
                "manual_extra",
                "manual_missing",
            )
        ),
        numeric(row["extraction_s"]),
        numeric(row.get("rules_s")),
        format_codes(counts),
        format_codes(row["extraction_errors"]),
    ]


def markdown(report):
    def line(values):
        return (
            "| "
            + " | ".join(
                value.replace("|", r"\|").replace("\n", " ") for value in values
            )
            + " |"
        )

    metrics = report["metrics"]
    if metrics is not None:
        summary = (
            f"**Precision {numeric(metrics['precision'])}, recall {numeric(metrics['recall'])}, "
            f"F1 {numeric(metrics['f1'])}.** TP {metrics['tp']}, FP {metrics['fp']}, FN {metrics['fn']}."
        )
    elif report["extract_only"]:
        summary = "Проверено извлечение. Оценка правил для этого запуска отсутствует."
    else:
        summary = "Оценка неполная из-за ошибок извлечения. Общие метрики отсутствуют."
    lines = [
        "# Оценка на синтетических комплектах",
        "",
        summary,
        "",
        f"- Базовый SHA, переданный при запуске — `{report['base_sha']}`.",
        f"- SHA256 снимка Python-кода — `{report['code_sha256']}`.",
        f"- SHA256 эталона — `{report['expected_sha256']}`.",
        f"- SHA256 комплекта входных файлов — `{report['packs_sha256']}`.",
        f"- Образ — `{report['image']}`. {report['runtime']}.",
        f"- Время всей обработки — {numeric(report['elapsed_s'])} с.",
        "",
        line(COLUMNS),
        line(["---"] * len(COLUMNS)),
        *(line(table_values(row)) for row in report["rows"]),
        "",
        "Методика и ограничения описаны в `examples/benchmark/README.md`.",
    ]
    return "\n".join(lines) + "\n"


def render(report, out):
    out.mkdir(parents=True, exist_ok=True)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(COLUMNS)
    writer.writerows(table_values(row) for row in report["rows"])
    (out / "results.csv").write_text(stream.getvalue(), encoding="utf-8")
    (out / "results.md").write_text(markdown(report), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Обработать пакеты и вывести JSON")
    run.add_argument("--packs", type=Path, required=True)
    run.add_argument("--base-sha", required=True)
    run.add_argument("--image", required=True)
    run.add_argument("--extract-only", action="store_true")
    export = commands.add_parser("export", help="Сохранить CSV и Markdown по JSON")
    export.add_argument("--input", type=Path, required=True)
    export.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "export":
        render(json.loads(args.input.read_text(encoding="utf-8")), args.out)
    else:
        report = evaluate(args.packs, args.base_sha, args.image, args.extract_only)
        json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
        print()
        if any(row["extraction_errors"] for row in report["rows"]):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
