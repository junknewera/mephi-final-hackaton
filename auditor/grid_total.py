"""Подпись последней строки единственной проверенной рублёвой калькуляции."""

import re

from . import grid_roles as roles

_CURRENCY = re.compile(
    rf"(?: *,? *\( *{roles._RUBLES}\.? *\)|(?: *, *| |(?=₽)){roles._RUBLES}\.?)$"
)
_TOTAL = rf"(?:{roles._TOTAL_WORD}|общий итог|суммарно)"
_VALUE = r"(?:сумма|стоимость|цена)"
_PAYMENT = r"к (?:оплате|уплате)"
_WORK = (
    r"(?:всех |(?:всего )?(?:комплекса|объема) )?"
    r"(?:(?:выполненных |выполняемых |выполнения )?работ(?: и (?:оказанных )?услуг)?"
    r"|(?:оказанных |оказываемых |оказания )?услуг)"
)
_SUBJECT = rf"(?:{_WORK}|договора|контракта|сметы|калькуляции)"
_AMOUNT = (
    rf"(?:{_TOTAL}(?: на сумму| {_VALUE}(?: {_SUBJECT})?)?"
    rf"|(?:общая|итоговая|суммарная|полная|окончательная) {_VALUE}(?: {_SUBJECT})?"
    rf"|{_VALUE} (?:{_WORK}|всего)|{_VALUE}(?= (?:по|за|на) ))"
)
_HEAD = re.compile(rf"(?:(?:сумма )?{_PAYMENT}|{_AMOUNT}(?: {_PAYMENT})?)(?= |$)")
_FOR_WORK = re.compile(
    r"^(?:за (?:все )?(?:(?:выполненные )?работы(?: и услуги)?|(?:оказанные )?услуги)"
    rf"|за весь (?:комплекс|объем) {_WORK}"
    r"|(?:за|на) (?:выполнение работ|оказание услуг))(?= по |$)"
)
_SCOPE = re.compile(
    rf"(?:{roles._SCOPE}|по всем (?:видам (?:работ|услуг)|выполненным работам|оказанным услугам))(?= |$)"
)

# Допускаем только явный охват документа или всех строк. Произвольный
# предмет после предлога может обозначать категорию или исключение.
_DOCUMENT = re.compile(
    r"(?:(?:по (?:всему )?заказу|за (?:весь )?(?:заказ|объем работ|комплекс услуг))"
    r"|(?:за все (?:позиции|задачи|строки)|по всем (?:статьям|задачам)))"
)

# «Всего» перед произвольным существительным не указывает размерность.
# В денежном столбце «Итого за ...» допускает сверку стоимости предмета,
# но само по себе не подтверждает охват всей таблицы.
_PAYABLE = r"к (?:оплате|перечислению|выплате|уплате|возмещению|начислению)"
_AMOUNT_LABEL = re.compile(
    rf"^(?:{_TOTAL} за |(?:{_PAYABLE}|"
    rf"(?:(?:итоговая|общая|полная|суммарная|окончательная) )?{_VALUE})\b)"
)
_MONEY = re.compile(
    rf"\b(?:{_VALUE}|{_PAYABLE}|расходы|затраты|платеж|плата|оплата|выплата|"
    r"начислено|начисления|возмещение|подлежит (?:возмещению|перечислению|выплате|оплате))\b"
    rf"|(?:^| ){roles._RUBLES}$"
)
COUNT_TOTAL = re.compile(
    rf"^{roles._TOTAL_WORD} (?:работ|услуг|товаров|задач|строк|позиций|операций)\b"
)
_EXCLUDE = re.compile(
    r"[%$€+*/=]|\b(?:кроме|исключ\w*|вычет\w*|подытог\w*|промежут\w*|подраздел\w*|раздел\w*|"
    r"отдельн\w*|только|без|част[ьи]\w*|после|предоплат\w*|остат\w*|пен[ия]\w*|"
    r"включая|плюс|минус|прочи\w*|задач[уе]|этап\w*|страниц\w*|лист[аеу]?|"
    r"возврат\w*|оплачено|предварительн\w*|категори\w*|коррект\w*|скидк\w*|ндс|"
    r"нацен\w*|надбав\w*|налог\w*|доплат\w*|аванс\w*|удерж\w*|в том числе|"
    r"тыс|млн|млрд|доллар\w*|евро|usd|eur|перерасчет\w*|поправ\w*)\b"
)
_DETAIL = re.compile(
    r"^(?:\d|№|(?:поз(?:иция)?|задача|работа|услуга|операция|строка)\b)"
    rf"|\b(?:{roles._UNIT}|{roles._TIME}|{roles._LABOR}|количеств\w*|кол[-. ]?во|"
    r"числ(?:о|у|енность|енности)|объем\w*|штук\w*|минут\w*|трудозатрат\w*|"
    r"трудоемкост\w*|единиц\w*|масс[аыуе]|вес[ау]?|длин[аыуе]|ширин[аыуе]|"
    r"высот[аыуе]|площад[ьи]|протяженност[ьи]|времени|длительности|"
    r"продолжительности|тонн[аы]?|т|(?:к|д|с|м)м[23]?|м[23]|га|мл|секунд\w*)\b"
)
_KIND = re.compile(r"\b(работ|услуг)(?:а|ы|и|ам|у|е|ой|ами|ах)?\b")
_OTHER_ITEM = re.compile(
    r"\b(?:материал(?:ы|ов)?|товар(?:ы|ов)?|оборудование|комплектующие|сырье|"
    r"запчасти|издели[ея]|продукция)\b"
)


def covers_items(caption: str, heading: str, names) -> bool:
    """Итог категории применим только к таблице с подтверждённым составом."""
    scope = set(_KIND.findall(roles._normalize(caption)))
    if not scope:
        return True
    title = roles._normalize(heading)
    categories = set(_KIND.findall(title))
    # В свободной подписи после «работ» может идти любая другая категория.
    if not roles._NAME.fullmatch(title) or not categories or not categories <= scope:
        return False
    for name in names:
        text = roles._normalize(name)
        if _OTHER_ITEM.search(text) or not set(_KIND.findall(text)) <= scope:
            return False
    return True


def can_compare_amount(text: str, *, closed_grid: bool) -> bool:
    """Свободная денежная подпись допустима только в проверенной сетке."""
    text = roles._normalize(text)
    if not (_AMOUNT_LABEL.match(text) or (closed_grid and _MONEY.search(text))):
        return False
    return bool(
        text
        and not COUNT_TOTAL.match(text)
        and not _EXCLUDE.search(text)
        and not _DETAIL.search(text)
    )


def is_table_total(label: str) -> bool:
    """Вызывается только для строки с единственной суммой в столбце стоимости."""
    text = " ".join(label.casefold().replace("ё", "е").split())
    text = _CURRENCY.sub("", text.removesuffix(":").rstrip()).removesuffix(".")
    if not re.fullmatch(r"[а-я -]+", text):
        return False
    head = _HEAD.match(text)
    if not head:
        return False
    scope = text[head.end() :].strip()
    if not re.search(rf"\b{_PAYMENT}$", head[0]):
        scope = re.sub(rf"(?:^| ){_PAYMENT}$", "", scope)
    scope = _FOR_WORK.sub("", scope).strip()
    if not scope:
        return True
    return bool(_SCOPE.fullmatch(scope) or _DOCUMENT.fullmatch(scope))
