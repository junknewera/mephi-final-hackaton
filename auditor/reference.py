from .agent import AuditError, AuditTools, compact

WORK = "Панель наблюдения за сбоями сервиса"
DATE = "14 апреля 2026 года"
JOURNAL = "Выгрузка журнала событий"
EVENT = "Тестовое событие"


def run_reference(documents, variant):
    """Run the checklist for the two bundled synthetic packs."""
    tools = AuditTools(documents)
    for role in documents:
        tools.call("read_document", {"document": role})
    search = tools.call(
        "search_document",
        {"document": "report", "queries": [WORK, DATE, JOURNAL, EVENT]},
    )

    def evidence(phrase):
        return [
            item["id"]
            for item in search["matches"]
            if compact(phrase) in compact(item["text"])
        ]

    work, date, journal, event = map(evidence, (WORK, DATE, JOURNAL, EVENT))
    expected_journal = variant == "corrected"
    if (
        not work
        or not date
        or bool(journal) != expected_journal
        or bool(event) != expected_journal
    ):
        raise AuditError(
            "OCR не подтвердил контрольные фрагменты синтетического примера."
        )

    journal_check = (
        {
            "verdict": "covered",
            "explanation": "Приложение с выгрузкой содержит запись тестового события.",
            "evidence": [*journal, *event],
        }
        if expected_journal
        else {
            "verdict": "missing",
            "explanation": "На проверенной странице отчёта отсутствует выгрузка журнала событий.",
            "evidence": [],
            "severity": "medium",
            "confidence": "high",
            "recommendation": "Приложить выгрузку журнала событий к итоговому отчёту.",
        }
    )
    comparisons = [
        {
            "source": source,
            "verdict": "context",
            "explanation": "Заголовок документа.",
            "evidence": [],
        }
        for source in ("application:1", "specification:1")
    ]
    comparisons.extend(
        [
            {
                "source": "application:2",
                "verdict": "covered",
                "explanation": "В этом примере панель наблюдения за сбоями подтверждает настройку мониторинга ошибок.",
                "evidence": work,
            },
            {
                "source": "specification:2",
                "verdict": "covered",
                "explanation": "Панель запущена 14 апреля 2026 года при сроке 15 апреля.",
                "evidence": [*work, *date],
            },
            {"source": "specification:3", **journal_check},
        ]
    )
    outcome = tools.call("compare", {"items": comparisons})
    if outcome["rejected"]:
        raise AuditError("Контрольные ссылки синтетического примера изменились.")
    tools.call(
        "calculate",
        {
            "items": [
                {
                    "label": "Мониторинг ошибок",
                    "operation": "product",
                    "operands": [{"ref": "budget:2:B2"}, {"ref": "budget:2:C2"}],
                    "claimed": {"ref": "budget:2:D2"},
                }
            ]
        },
    )
    result = tools.call("finish", {})
    result["execution"] = {"source": "reference"}
    return result
