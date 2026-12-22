"""Числа, интервалы и их локальные связи в проверяемых утверждениях."""

import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext

from .rules_core import DASHES, normalize
from .rules_fields import DATE, MONTHS, parse_date
from .rules_tasks_extract import ACTION_PATTERN, object_stem

CARDINALS = {}
for _values, _forms in (
    (
        range(20),
        (
            "ноль один два три четыре пять шесть семь восемь девять десять "
            "одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать "
            "семнадцать восемнадцать девятнадцать"
        ),
    ),
    (
        range(20),
        (
            "нуля одного двух трех четырех пяти шести семи восьми девяти десяти "
            "одиннадцати двенадцати тринадцати четырнадцати пятнадцати шестнадцати "
            "семнадцати восемнадцати девятнадцати"
        ),
    ),
    (range(20, 100, 10), "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто"),
    (range(20, 100, 10), "двадцати тридцати сорока пятидесяти шестидесяти семидесяти восьмидесяти девяноста"),
    (range(100, 1000, 100), "сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот"),
    (range(100, 1000, 100), "ста двухсот трехсот четырехсот пятисот шестисот семисот восьмисот девятисот"),
):
    CARDINALS.update(zip(_forms.split(), _values, strict=True))
CARDINALS.update(одна=1, одно=1, одну=1, одной=1, две=2, тысяча=1000, тысячи=1000,
                 тысяч=1000, тысячу=1000, миллион=10**6, миллиона=10**6, миллионов=10**6)
COUNT = re.compile(rf"\b(?:{'|'.join(CARDINALS)}|трёх|четырёх)\b", re.IGNORECASE)
_WORDS = re.compile(rf"{COUNT.pattern}(?:\s+{COUNT.pattern})*", re.IGNORECASE)


def _cardinal(match):
    total = group = 0
    scale = 10**9
    limit = 1000
    for word in normalize(match[0]).split():
        number = CARDINALS[word]
        if number >= 1000:
            if number >= scale:
                return match[0]
            total += (group or 1) * number
            group, limit, scale = 0, 1000, number
        elif number >= limit:
            return match[0]
        else:
            group += number
            limit = 100 if number >= 100 else 10 if number >= 20 else 0
    return str(total + group)


def _expand_scale(match):
    if len(match[1]) > 48:
        return match[0]
    with localcontext() as ctx:
        ctx.prec = 64
        scale = 1000 if match[2].casefold().startswith("тыс") else 10**6
        return format((Decimal(match[1]) * scale).normalize(), "f")


def _join_thousands(match):
    # Число после маркировки не продолжает её последнюю группу цифр.
    if not match[1]:
        return ""
    before = normalize(match.string[:match.start()])
    prefix = _WORD.findall(before)
    tail = match.string[match.end():]
    if _compact_kind(match[1], before, prefix, tail) in {"id", "designation"}:
        return match[0]
    return match[1]


_NUMBER_SCALE = r"тыс(?:яч[аиу]?)?|млн|миллион(?:а|ов)?"


def _normalize_numbers(text):
    text = _THOUSANDS.sub(_join_thousands, text)
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = re.sub(
        rf"(?<!\w)(\d+(?:\.\d+)?) *({_NUMBER_SCALE})\b\.?",
        _expand_scale, text, flags=re.IGNORECASE,
    )
    return _WORDS.sub(_cardinal, text)


def numeric_text(text):
    """Единая запись для чисел и маркеров, без изменения номеров документов."""
    # Явная подпись номера имеет тот же приоритет, что и знак номера.
    text = _ID_LABEL.sub(r"\g<0>№", text)
    text = _JOINED_LIMITS.sub(r"\1 \2 \3 ", text)
    text = _COMPOUND.sub(_sum_components, text)
    # Отделяем маркировки и единицы с показателем степени, чтобы их
    # последние цифры не сливались со следующим числом как разряды тысяч.
    parts = _PROTECTED.split(text)
    for i in range(0, len(parts), 2):
        parts[i] = _normalize_numbers(parts[i])
    text = "".join(parts)
    text = re.sub(r"\+\s*/\s*[-−](?=\s*\d)", "±", text)
    # Математические знаки не теряют смысл при пробеле. Дефис с пробелами
    # после подписи отделяет её от значения, после оператора задаёт знак.
    text = re.sub(r"([+−])\s+(?=\d)", r"\1", text)
    text = _SPACED_MINUS.sub(r"\1-", text)
    return re.sub(r"(?<=\d)[–—‑−](?=\d)", "-", text)


# У приставок милли- и мега- одинаковый casefold. В обозначениях сохраняем
# регистр и приставки, и единицы, в полных названиях различаются сами слова.
_PREFIXES = (
    ("м", "m", "милли", Decimal("0.001")),
    ("М", "M", "мега", Decimal(1_000_000)),
)
# Одна пара обозначений задаёт и исходную единицу, и все её масштабы.
# Символы сопоставляются до нормализации текста. У названий регистр свободный.
_DERIVED = (
    ("frequency", "Гц", "Hz", "герц"),
    ("force", "Н", "N", "ньютон"),
    ("energy", "Дж", "J", "джоул"),
    ("charge", "Кл", "C", "кулон"),
    ("resistance", "Ом", "[ΩΩ]", "ом"),
    ("capacitance", "Ф", "F", "фарад"),
    ("inductance", "Гн", "H", "генри"),
    ("magnetic_flux", "Вб", "Wb", "вебер"),
    ("magnetic_flux_density", "Тл", "T", "тесл"),
    ("luminous_flux", "лм", "lm", "люмен"),
    ("illuminance", "лк", "lx", "люкс"),
    ("activity", "Бк", "Bq", "беккерел"),
    ("absorbed_dose", "Гр", "Gy", "грей"),
    ("dose_equivalent", "Зв", "Sv", "зиверт"),
)
_BASES = _DERIVED + (
    ("length", "м", "m", "метр"),
    ("mass", "г", "g", "грамм"),
    ("volume", "л", "[lL]", "литр"),
    ("duration", "с", "s", "секунд"),
    ("power", "Вт", "W", "ватт"),
    ("current", "А", "A", "ампер"),
    ("voltage", "В", "V", "вольт"),
    ("pressure", "Па", "Pa", "паскал"),
)


def _prefixed_symbols():
    for dimension, russian, international, _ in _DERIVED:
        yield dimension, Decimal(1), rf"(?-i:{russian}|{international})"
        yield dimension, Decimal(1000), rf"к{russian}|k{international}"
    for ru, latin, _, scale in _PREFIXES:
        length = rf"(?:{ru}м|{latin}m)"
        yield "area", scale**2, rf"{length}(?:²|\^?2)"
        yield "volume", 1000 * scale**3, rf"{length}(?:³|\^?3)"
        yield "speed", 3600 * scale, rf"{length} */ *[сs]"
        for dimension, russian, international, _ in _BASES:
            yield dimension, scale, rf"{ru}{russian}|{latin}{international}"
    yield "bytes", Decimal(1_000_000), "МБ|MB"
    yield "bytes", Decimal(1_000_000_000), "ГБ|GB"


_SYMBOLS = tuple(_prefixed_symbols())

# Коэффициенты приводят значения к общей единице своей размерности.
# Календарный месяц не задаёт фиксированного количества суток.
_UNITS = (
    ("area", "1", r"[мm](?:²|\^?2)|кв\.? *м|квадратн\w* метр\w*"),
    ("area", ".0001", r"(?:см|cm)(?:²|\^?2)"),
    ("area", "1000000", r"(?:км|km)(?:²|\^?2)"),
    ("volume", "1000", r"[мm](?:³|\^?3)|куб\.? *м|кубическ\w* метр\w*"),
    ("speed", "1000", r"(?:км|km) */ *(?:ч|h)"),
    ("speed", "3600", r"[мm] */ *[сs]"),
    ("length", "1000", r"км|km|километр\w*"),
    ("length", "1", r"м|m|метр(?:а|ов|ы|ах)?"),
    ("length", ".01", r"см|cm|сантиметр\w*"),
    ("mass", "1000", r"кг|kg|килограмм\w*"),
    ("mass", "1", r"г|g|грамм\w*"),
    ("volume", "1", r"л|l|литр\w*"),
    ("duration", "1", r"с|сек|секунд\w*|s"),
    ("duration", "60", r"мин|минут\w*|min"),
    ("duration", "3600", r"ч|час(?:а|ов|ы|ах)?|h"),
    ("duration", "86400", r"день|дня|дней|дн|дни|сут(?:ки|ок)?"),
    ("duration", "604800", r"недел\w*"),
    ("calendar", "1", r"мес|месяц\w*"),
    ("calendar", "12", r"год(?:а|ов)?|лет"),
    ("power", "1", r"вт|w|ватт\w*"),
    ("power", "1000", r"квт|kw|киловатт\w*"),
    ("current", "1", r"(?-i:А|A)|ампер\w*"),
    ("voltage", "1", r"(?-i:В|V)|вольт\w*"),
    ("voltage", "1000", r"кв|kv|киловольт\w*"),
    ("pressure", "1", r"па|pa|паскал\w*"),
    ("pressure", "1000", r"кпа|kpa|килопаскал\w*"),
    ("pressure", "100000", r"бар(?:а|ов)?"),
    ("celsius", "1", r"°\s*[cс]|градус\w* цельсия"),
    ("fahrenheit", "1", r"°\s*f|градус\w* фаренгейта"),
    ("angle", "1", r"°|градус\w*"),
    ("percent", "1", r"%|процент\w*"),
    ("pieces", "1", r"шт|штук\w*|экз|экземпляр\w*|единиц(?:а|ы|у)?"),
    ("bytes", "1000000", r"мегабайт\w*"),
    ("bytes", "1000000000", r"гигабайт\w*"),
) + tuple(
    (dimension, factor, rf"{prefix}{name}(?:а|у|е|и|ы|ей|ов|ах|я|ь)?")
    for prefix, factor in (("", "1"), ("кило", "1000"))
    for dimension, _, _, name in _DERIVED
) + tuple(
    (dimension, scale, rf"{prefix}{name}\w*")
    for _, _, prefix, scale in _PREFIXES
    for dimension, _, _, name in _BASES
)
# При поиске учитываем и потерю регистра, и смешение алфавитов у приставки.
# Для вычисления масштаба принимаем только исходное обозначение из справочника.
_FOLDED_SYMBOL = re.compile(
    "|".join(p for _, _, p in _SYMBOLS)
    + "|[мm](?:" + "|".join(f"{ru}|{latin}" for _, ru, latin, _ in _BASES) + ")",
    re.IGNORECASE,
)
_UNIT_SYMBOL = rf"(?:{_FOLDED_SYMBOL.pattern}|" + "|".join(p for _, _, p in _UNITS) + ")"
# У неизвестной буквенной единицы с собственной прописной буквой нельзя
# выводить масштаб из регистра приставки. Не расширяем этим правилом
# грамматику составных единиц: она участвует в распознавании кодов.
_UNRESOLVED = re.compile(r"[МмMm][А-ЯЁA-ZΩΩ][а-яёa-z]*")
PREFIXED_WORD = re.compile(rf" *((?!(?i:{_NUMBER_SCALE})\b)[МмMm][^\W\d_]+)\b")
_UNIT = rf"(?:{_UNIT_SYMBOL}|(?-i:{_UNRESOLVED.pattern}))(?!\w)"
_JOINED_LIMITS = re.compile(
    rf"(?<![\w№#])(от|с) *([+−-]?\d+(?:[.,]\d+)?(?: *{_UNIT_SYMBOL})?) *(до|по) *(?=[+−-]?\d)",
    re.IGNORECASE,
)
UNIT = re.compile(rf"\d\s*({_UNIT})", re.IGNORECASE)
_SCALES = [(re.compile(p), key, k) for key, k, p in _SYMBOLS] + [
    (re.compile(p, re.IGNORECASE), key, Decimal(k)) for key, k, p in _UNITS
]


def case_sensitive_unit(unit: str) -> bool:
    return bool(_FOLDED_SYMBOL.fullmatch(unit) or _UNRESOLVED.fullmatch(unit))


def unit_scale(unit):
    """Вернуть размерность и множитель, None для неизвестной единицы.

    Неоднозначное обозначение вызывает ValueError даже при буквальном совпадении.
    """
    for pattern, dimension, factor in _SCALES:
        if pattern.fullmatch(unit):
            return dimension, factor
    if case_sensitive_unit(unit):
        raise ValueError("Неоднозначное обозначение единицы")
    return None


def _sum_components(match):
    """Сводим убывающие единицы одной размерности к последней единице."""
    parts = match["parts"]
    if not parts:
        return match[0]
    result = []
    previous = None
    end = 0
    total = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 128
        for component in _COMPONENT.finditer(parts):
            raw, unit = component.groups()
            try:
                scale = unit_scale(unit)
            except ValueError:
                return match[0]
            if not scale or len(raw) > 48:
                return match[0]
            if previous and (previous[0] != scale[0] or previous[1] <= scale[1]):
                # Слитную маркировку нельзя разбирать по частям.
                if component.start() == end:
                    return match[0]
                result.append(f"{(total / previous[1]).normalize():f} {previous[2]}")
                total = Decimal(0)
            total += Decimal(raw.replace(",", ".")) * scale[1]
            previous = (*scale, unit)
            end = component.end()
        if previous:
            result.append(f"{(total / previous[1]).normalize():f} {previous[2]}")
    return (match["operator"] or "") + " ".join(result)


OPERATORS = {
    phrase: op
    for op, phrases in {
        "≥": ("не менее", "не меньше", "не ниже", "не ранее", "не раньше",
              "минимум", "как минимум", "от", ">=", "≥"),
        "≤": ("не более", "не больше", "не выше", "не позднее", "не позже",
              "не превышает", "не превышают",
              *(f"не {modal} превышать" for modal in ("должен", "должна", "должно", "должны")),
              "максимум", "до", "<=", "≤"),
        ">": ("больше", "более", "выше", "свыше", "позже", "после", ">"),
        "<": ("меньше", "менее", "ниже", "раньше", "ранее", "<"),
        "=": ("ровно", "равно", "="),
        "≠": ("не равно", "≠", "!="),
        "±": ("±",),
    }.items()
    for phrase in phrases
}
_OP = "|".join(sorted(map(re.escape, OPERATORS), key=len, reverse=True))
_SPACED_MINUS = re.compile(
    rf"((?:^|(?<!\w)(?:{_OP}|по)|[:(–—…])\s*)-\s+(?=\d)", re.IGNORECASE
)
_CLOCK = r"\d{1,2}:\d{2}(?::\d{2})?"
_DAY = rf"\d{{1,2}} (?:{'|'.join(MONTHS)})\b"
_CALENDAR = rf"(?:{DATE}(?:ода)?|{_DAY})"
_CLOCK_DATE = re.compile(rf"({_CLOCK}) ({_CALENDAR})")
_TEMPORAL = {"clock", "date", "day", "date+clock", "day+clock"}
_TEMPORAL_PREPS = {"с", "к", "в", "на"}
_ATTR = re.compile(r"[а-я]{3,}(?:ые|ие|ых|их|ого|его|ый|ий|ая|яя|ое|ую|ыми|ими)")
# Числовая часть сложного прилагательного описывает свойство предмета.
_NUM_ATTR = (
    rf"(?<!\d)\d+(?:[.,]\d+)?(?:[–—‑-]\d+)?"
    # Без дефиса сохраняем самостоятельную единицу и родительный
    # множественного на -ий без следующего существительного.
    rf"(?:[–—‑-]|(?!{_UNIT})(?![а-я]+ий\b(?! +[а-я]))){_ATTR.pattern}\b"
)
_NUMBER = rf"(?:{_CALENDAR}|{_CLOCK}(?: {_CALENDAR})?|[+−-]?(?!{_NUM_ATTR})\d+(?:\.\d+)?)"
_ID_LABEL = re.compile(
    r"\b(?:(?:код|номер|идентификатор|шифр|артикул)(?:а|у|ом|е)?|обозначени(?:[еяю]|ем)|id)"
    r'\b *[:=]? *[«"]?(?=\d)', re.IGNORECASE,
)
_JOIN = r"[./_–—‑-]"
_ID_PREFIX = rf"[^\W\d_]+(?:{_JOIN}[^\W\d_]+)*"
_ID_SUFFIX = r"\w*(?:[./–—‑-]\w+)*"
_NAMED_ID = rf"(?:[№#] *[\w./–—‑-]*\d|{_ID_PREFIX}{_JOIN}?\d){_ID_SUFFIX}"
_MEASURE_TAIL = rf"{_UNIT_SYMBOL}(?:[–—‑-]\d+(?:[.,]\d+)?{_UNIT_SYMBOL}?)?(?!\w|{_JOIN}\w)"
_DIGIT_CODE = rf"\d+(?!{_MEASURE_TAIL}){_JOIN}?{_ID_PREFIX}{_JOIN}?\d"
_ID = rf"(?:{_NAMED_ID}|{_DIGIT_CODE}{_ID_SUFFIX})"
# Внутри величины связь между разрядами задают только единицы, без тире.
_COMPONENT = re.compile(r"(\d+(?:[.,]\d+)?) *([^\W\d_]+)")
_PART = rf"\d+(?:[.,]\d+)? *(?={_UNIT_SYMBOL}(?![^\W\d_]))[^\W\d_]+"
_COMPOUND = re.compile(
    rf"(?<!\w)(?:(?P<operator>{_OP})?(?P<parts>{_PART}(?: *{_PART})+)"
    rf"(?!\w|[./]\w|[–—‑-][^\W\d_])|{_ID})", re.IGNORECASE,
)
_COMPACT_RANGE = re.compile(r"\d+[^\W\d_]+[–—‑-]\d+")
_THOUSANDS = re.compile(
    rf"(?:(?<!\w)(?<!\d[.,])({_COMPACT_RANGE.pattern}))?"
    r"(?<=\d)[ \u00a0\u202f](?=\d{3}(?!\d))"
)
_PROTECTED = re.compile(
    rf"((?<!\w)(?!(?:{_OP})-?\d)(?:{_ID}|{_NUM_ATTR})|(?<=\d){_UNIT}(?<=\d))", re.IGNORECASE
)
# Оборот перед границами входит в числовое выражение. Тогда и при поиске
# ролей, и при привязке меры остаются параметр и его носитель.
_SEPARATOR = r"[-–—‑]|…|\.\.|±|(?:до|по)(?![^\W\d_])"
_INTERVAL_INTRO = (
    r"в +(?:[а-яё]+(?:ом|ем|ых|их) +)*(?:диапазоне|интервале|пределах|границах)\b *(?:: *)?"
    # При поиске ролей регистр символов уже потерян. Масштаб проверяется
    # отдельно по исходному тексту, здесь нужна лишь форма границы.
    rf"(?:с +)?(?=(?:(?:{_OP}) *)?{_NUMBER}(?: *(?:{_UNIT}|[^\W\d_]+))? *(?:{_SEPARATOR}))"
)
VALUE = re.compile(
    rf"(?:(?<!\w)|(?=[+−±]))(?:{_INTERVAL_INTRO})?(?:(?P<op>{_OP})(?![^\W\d_]) *)?"
    rf"(?P<number>(?P<identifier>{_ID})|{_NUMBER})"
    # Только величина может продолжаться единицей или второй границей.
    r"(?(identifier)|"
    rf"(?: *(?P<target>{_UNIT}))?"
    rf"(?:(?(target)\.?) *(?P<sep>{_SEPARATOR}) *(?P<end>{_NUMBER})"
    rf"(?: *(?P<end_unit>{_UNIT}))?)?"
    r")",
    re.IGNORECASE,
)


def unit_spans(text):
    """Границы регистрозависимых единиц в исходном тексте без номеров и дат."""
    # В отличие от numeric_text здесь нельзя вставить № и сдвинуть границы.
    identifiers = {label.end() for label in _ID_LABEL.finditer(text)}
    for reading in VALUE.finditer(text):
        if reading["identifier"] or reading.start("number") in identifiers:
            continue
        for side in ("target", "end_unit"):
            unit = reading[side]
            if unit and case_sensitive_unit(unit):
                unit_scale(unit)  # Неоднозначная запись требует ручной сверки.
                yield reading.span(side)
        if (
            not (reading["target"] or reading["end_unit"])
            and reading[0][-1].isdigit()
            and (suffix := PREFIXED_WORD.match(text, reading.end()))
        ):
            yield suffix.span(1)


@dataclass(frozen=True)
class Measure:
    value: str
    operator: str
    target: str
    symbol: bool
    upper: str | None = None
    role: str = ""
    subject: frozenset[str] = frozenset()
    qualifiers: tuple[str, ...] = ()
    scope: tuple = ()
    owner: "Measure | None" = None
    compact_token: str = ""
    reading: "Measure | None" = None
    # Синтаксис нужен для сложения, но не меняет равенство одиночных мер.
    aggregation: str = field(default="", kw_only=True, compare=False)
    # Неизвестное слово после числа может быть счётным существительным.
    # Сохраняем возможную приставку, не назначая слову размерность.
    literal_prefix: str = field(default="", kw_only=True)

    def bounds(self):
        value = Decimal(self.value)
        lower = Decimal("-Infinity") if self.operator in ("<", "≤") else value
        upper = Decimal("Infinity") if self.operator in (">", "≥") else Decimal(self.upper or self.value)
        return lower, upper

    def _comparison_bounds(self, other):
        lower, upper = self.bounds()
        if self.target in {"date", "day"} and other.target == self.target + "+clock":
            # Без часов дата задаёт весь день. Строгая граница исключает
            # его целиком, включительная допускает и последнюю секунду.
            lower = lower * 86400 + (86399 if self.operator == ">" else 0)
            upper = upper * 86400 + (0 if self.operator == "<" else 86399)
        return lower, upper

    def same_slot(self, other):
        if self.reading and other.reading:
            return self.reading.same_slot(other.reading)
        if self.reading and not other.role.startswith("id:"):
            return self.reading.subject == other.subject and self.reading.same_slot(other)
        if other.reading and not self.role.startswith("id:"):
            return other.same_slot(self)
        return (
            self.role != "invalid"
            and self.role == other.role
            and self.target.removesuffix("+clock") == other.target.removesuffix("+clock")
            and self.symbol == other.symbol
            and (not self.scope or not other.scope or self.scope == other.scope)
            and (self.subject <= other.subject or other.subject <= self.subject)
            and (not self.owner or not other.owner or self.owner.same_slot(other.owner))
        )

    def accepts_parts(self, parts, *, additive: bool) -> bool | None:
        """Сверить итог, если вызывающий код подтвердил независимые части поставки.

        None означает недостаточную связь. Совпадения неполных подписей,
        допустимого для одиночной меры, для сложения недостаточно.
        """
        total = self._sum_parts(parts) if additive else None
        return self.accepts(total) if total else None

    def _sum_parts(self, parts):
        if self.role or self.owner or self.compact_token or not self.target:
            return None
        if self.symbol and (
            not self.aggregation or not self.subject
            or self.target not in {"mass", "length", "area", "volume", "bytes"}
        ):
            return None
        point = replace(self, operator="=", upper=None)
        total = Decimal(0)
        count = 0
        with localcontext() as ctx:
            ctx.prec = 128
            for part in parts:
                # Признак дополнительной партии доказывает независимость
                # поставок, но размер каждой вещи не задаёт объём поставки.
                if self.aggregation == "amount" and part.aggregation != "amount":
                    return None
                if part != replace(point, value=part.value):
                    return None
                amount = Decimal(part.value)
                if not amount.is_finite() or amount < 0:
                    return None
                total += amount
                count += 1
        if count < 2:
            return None
        return replace(point, value=format(total, "f"))

    def accepts(self, other):
        """Все значения, допустимые фактом, должны удовлетворять требованию."""
        if not self.same_slot(other):
            return False
        if self.reading and not other.role.startswith("id:"):
            return self.reading.accepts(other)
        if other.reading and not self.role.startswith("id:"):
            return self.accepts(other.reading)
        if self.role.startswith("id"):
            return self.value == other.value
        if self.literal_prefix and other.literal_prefix and self.literal_prefix != other.literal_prefix:
            return False
        # У двух одинаково неоднозначных записей вложенность границ
        # не доказывает тождество маркировок.
        if self.compact_token and other.compact_token and self.compact_token != other.compact_token:
            return False
        if self.owner and other.owner and not self.owner.accepts(other.owner):
            return False
        try:
            low, high = self._comparison_bounds(other)
            left, right = other._comparison_bounds(self)
        except InvalidOperation:
            return self.operator == other.operator == "=" and self.value == other.value
        if other.operator == "≠":
            return self.operator == "≠" and left <= low <= high <= right
        if self.operator == "≠":
            return (
                high < left or low > right
                or high == left and other.operator == ">"
                or low == right and other.operator == "<"
            )
        return (
            low <= left <= right <= high
            and not (low == left and self.operator == ">" and other.operator != ">")
            and not (high == right and self.operator == "<" and other.operator != "<")
        )


def _scaled(raw, unit):
    raw = normalize(raw)
    # В записи «до ЧЧ:ММ дата» ограничение относится ко всему моменту.
    if moment := _CLOCK_DATE.fullmatch(raw):
        _, seconds = _scaled(moment[1], None)
        target, day = _scaled(moment[2], None)
        return target + "+clock", str(int(day) * 86400 + int(seconds))
    if re.fullmatch(_CLOCK, raw):
        hour, minute, second = [int(x) for x in raw.split(":")] + [0] * (2 - raw.count(":"))
        if hour >= 24 or minute >= 60 or second >= 60:
            raise ValueError
        return "clock", str(hour * 3600 + minute * 60 + second)
    if re.fullmatch(_DAY, raw):
        day, month = raw.split()
        return "day", str(date(2000, MONTHS.index(month) + 1, int(day)).timetuple().tm_yday)
    if re.fullmatch(rf"{DATE}(?:ода)?", raw):
        return "date", str(parse_date(raw.removesuffix(" года")).toordinal())
    if len(raw) > 48:
        raise ValueError
    dimension, factor = "", Decimal(1)
    if unit:
        scale = unit_scale(unit)
        if scale is None:
            raise TypeError("Неизвестная единица измерения")
        dimension, factor = scale
    with localcontext() as ctx:
        ctx.prec = 64
        return dimension, format((Decimal(raw) * factor).normalize(), "f")


_WORD = re.compile(rf"{_NUM_ATTR}|[^\W\d_]+")
_PREP = re.compile(r"из|от|в|во|к|на|для|до|за|по|с|между|через|под|у|при|без")
_VERB = re.compile(r"[а-я]{3,}(?:ить|ать|ять|еть|или|али|ены?|ена|ено|ан[оаы]?|ирован[оаы]?)")


def _noun(words):
    attrs = []
    for word in words:
        if word[0].isdigit() or (_ATTR.fullmatch(word) and not word.endswith("ние")):
            attrs.append(word)
        elif (
            _PREP.fullmatch(word)
            or word in {"и", "или", "а", "но"}
            or ACTION_PATTERN.fullmatch(word)
            or _VERB.fullmatch(word)
        ):
            break
        else:
            attrs.append(word)
            break
    if not attrs:
        return "", ()
    # У последнего слова именной группы окончание может совпадать
    # с прилагательным (например, родительный множественного на -ий).
    return quantity_stem(attrs.pop()), tuple(attrs)


def quantity_stem(word: str) -> str:
    """Общая основа исходного слова для привязки предмета и его количества."""
    head = normalize(word)
    root = object_stem(head).rstrip("ь")
    # У существительных на -ие и -ия сохраняем и перед падежным
    # окончанием, чтобы не отождествлять их с однокоренными словами.
    if head.endswith(("ие", "ия", "ии", "ий", "ию")) and root == head[:-2]:
        root += "и"
    # Беглое о перед конечным к в родительном множественного.
    if len(root) > 4:
        root = re.sub(r"(?<=[бвгджзклмнпрстфхцчшщ])ок$", "к", root)
    return re.sub(r"^([а-я]{3})[ыиауе]$", r"\1", root)


_OWNER_PREPS = {"в", "на", "у", "для"}


def _property(prefix, suffix=()):
    """Сохраняем и параметр, и его носитель, пока не встретили границу."""
    terms = set()
    attached = False
    for word in reversed(prefix):
        if terms and not attached and word in _OWNER_PREPS:
            attached = True
            continue
        noun, _ = _noun([word])
        # Отглагольное существительное в родительном падеже уточняет
        # параметр, даже если его основа распознана как действие.
        if (
            not noun and word.endswith(("а", "я", "ы", "и"))
            and ACTION_PATTERN.fullmatch(word) and not _VERB.fullmatch(word)
        ):
            noun = quantity_stem(word)
        if not noun:
            break
        terms.add(noun)
    if suffix and suffix[0] in _OWNER_PREPS:
        owner, _ = _noun(suffix[1:])
        if owner:
            terms.add(owner)
    return frozenset(terms)


def _identifier(raw, prefix):
    direction = prefix[-2] if len(prefix) > 1 and _PREP.fullmatch(prefix[-2]) else ""
    noun, _ = _noun(prefix[-1:])
    code = raw.translate(DASHES).replace(" ", "").lstrip("№#")
    return Measure(code, "=", noun, True, role="id:" + direction)


def _compact_kind(token, before, prefix, tail):
    terms = _property(prefix)
    if terms.intersection({"диапазон", "интервал", "предел"}):
        return "range"
    padded = re.search(r"(?:^|[–—‑-])0\d", token)
    if padded or re.match(rf"\d+(?:[.,]\d+)? *{_UNIT}", tail, re.IGNORECASE):
        return "id"
    # Внутри высказывания одиночная прописная буква после составного
    # имени может быть частью маркировки. У отдельной подписи и значения
    # основное чтение числовое, исходную запись сохраняем в обоих случаях.
    if (
        len(terms) > 1 and (tail or len(prefix) > len(terms))
        and not before.endswith((":", "=", "-"))
        and re.search(r"\d[A-ZА-ЯЁ][–—‑-]", token)
    ):
        return "designation"
    return "ambiguous"


def _measure(match, before, after):
    prefix = _WORD.findall(before)
    if match["identifier"]:
        return _identifier(match["number"], prefix)
    # Слитная запись с единственной буквенной единицей внутри может
    # обозначать как интервал, так и маркировку при имени предмета.
    if match["target"] and match["target"].isalpha() and _COMPACT_RANGE.fullmatch(match[0]):
        tail = match.string[match.end():].strip(" .")
        kind = _compact_kind(match[0], before, prefix, tail)
        if kind == "id":
            return _identifier(match[0], prefix)
        if kind == "designation":
            code = _identifier(match[0], prefix)
            try:
                reading = _quantity(match, before, after, prefix)
            except ValueError:
                return code
            return replace(code, reading=replace(reading, compact_token=code.value))
        if kind == "ambiguous":
            value = _quantity(match, before, after, prefix)
            return replace(value, compact_token=match[0].translate(DASHES))
    return _quantity(match, before, after, prefix)


_SUM_LABEL = re.compile(r"суммарн[а-я]*|итого|всего")


def _measured_subject(prefix, words, subject, context):
    """Различаем «сколько материала» и «какой размер у предмета»."""
    if subject:
        # У прямого количества название материала следует за единицей.
        # Если перед числом есть именная подпись, она может называть
        # свойство даже при наличии дополнения после единицы.
        terms = context | {subject}
        if not prefix or not _noun(prefix[-1:])[0] or _SUM_LABEL.fullmatch(prefix[-1]):
            return terms, "amount"
        # Сказуемое прошедшего времени или наречие после него.
        if re.fullmatch(r"[а-я]+(?:ли|ло|но|то|лось|[ею]тся)|еще", prefix[-1]):
            return terms, "amount"
        if prefix[-2:] == ["в", "сумме"]:
            return terms, "amount"
        return terms, ""
    terms = _property(prefix, words)
    labels = {quantity_stem(w) for w in prefix if _SUM_LABEL.fullmatch(w)}
    if terms & labels:
        return terms - labels, "sum"
    return terms, ""


def _quantity(match, before, after, prefix):
    raw = match["number"]
    prep = prefix[-1] if prefix and _PREP.fullmatch(prefix[-1]) else ""
    start_unit, end_unit = match["target"], match["end_unit"]
    dimension, value = _scaled(raw, start_unit or end_unit)
    operator = OPERATORS.get(normalize(match["op"] or "="), "=")
    upper = None
    if operator == "±":
        if match["end"] or dimension in _TEMPORAL or Decimal(value) < 0:
            raise ValueError
        value, upper = str(Decimal(value).copy_negate()), value
        operator = "[]"
    elif match["end"]:
        second, upper = _scaled(match["end"], end_unit or start_unit)
        if second != dimension:
            raise ValueError
        if match["sep"] == "±":
            if dimension in _TEMPORAL:
                raise ValueError
            with localcontext() as ctx:
                ctx.prec = 128
                middle, deviation = Decimal(value), Decimal(upper)
                value, upper = str(middle - deviation), str(middle + deviation)
        if Decimal(value) > Decimal(upper):
            raise ValueError
        operator = "[]"
    words = _WORD.findall(re.split(r"[,;:!?]", after, maxsplit=1)[0])
    if dimension in _TEMPORAL:
        if operator == "=":
            operator = {"к": "≤", "с": "≥"}.get(prep, "=")
        terms = _property(prefix[:-1] if prep in _TEMPORAL_PREPS else prefix, words)
        return Measure(value, operator, dimension, True, upper, subject=terms)

    subject, attrs = _noun(words)
    context = _property((), words[len(attrs) + 1:]) if subject else frozenset()
    if dimension and dimension != "pieces":
        if subject and raw.startswith("+") and _noun(prefix)[0] == subject:
            # Между слагаемыми осталось название предыдущего материала.
            prefix = []
        terms, aggregation = _measured_subject(prefix, words, subject, context)
        periodic = re.search(r"\b(?:кажд\w*|раз в)$", before)
        role = "period" if periodic and dimension in ("duration", "calendar") else ""
        if prep == "по":
            role = "per"
        return Measure(value, operator, dimension, True, upper, role, terms, attrs, aggregation=aggregation)
    if subject:
        # Получатель может стать подлежащим в отчёте. Его роль в событии
        # проверяется отдельно, а число относится к той же группе.
        role = "" if prep == "для" else prep
        suffix = PREFIXED_WORD.match(match.string, match.end()) if not (dimension or attrs) else None
        return Measure(
            value, operator, subject, False, upper, role, context, attrs,
            literal_prefix=suffix[1][0] if suffix else "",
        )
    # Именная подпись задаёт предмет до числа, даже при уточнении места.
    label = re.search(r"\b(?:количеств[оа]|числ[оа]) +(.+)", before)
    if label:
        noun, attrs = _noun(_WORD.findall(label[1]))
        return Measure(value, operator, noun, False, upper, qualifiers=attrs)
    if prefix and not prep:
        noun, _ = _noun([prefix[-1]])
        if noun and not dimension and not before.endswith((":", "=", "-")) and operator == "=":
            return _identifier(raw, prefix)
        subject = noun
    return Measure(value, operator, subject, False, upper)


def _group_values(text, matches):
    previous = 0
    label = frozenset()
    for i, match in enumerate(matches):
        before = normalize(text[previous : match.start()])
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        after = normalize(text[match.end() : min(end, match.end() + 100)])
        try:
            value = _measure(match, before, after)
        except ValueError:
            # Даже у неоднозначной единицы есть исходное обозначение.
            # Разные такие обозначения нельзя считать одной безымянной мерой.
            unit = match["target"] or match["end_unit"] or ""
            value = Measure(match[0], "=", unit, bool(unit), role="invalid")
        # Номер между подписью и величиной уточняет объект, но не
        # заменяет название параметра. Сам номер остаётся в scope.
        if value.role.startswith("id:"):
            label = _property(_WORD.findall(before))
        else:
            adjacent_time = value.target in _TEMPORAL and before in _TEMPORAL_PREPS
            if label and value.symbol and (adjacent_time or not _WORD.search(before)):
                value = replace(value, subject=label | value.subject)
            label = frozenset()
        yield value
        previous = match.end()


def _measures_with_tokens(text):
    text = " ".join(numeric_text(text).split())
    # При перестановке групп в одном утверждении номер места должен
    # перемещаться вместе с количеством, которое к нему относится.
    for group in re.split(
        rf"[,;!?] +| +[иИ] +|\. +(?!(?:до|по) *\d)"
        rf"(?=[А-ЯЁA-Z]|(?:(?!(?:{_PREP.pattern})\b)[^\W\d_]+ +)+(?:[№#] *)?[+−-]?\d)",
        text,
    ):
        matches = list(VALUE.finditer(group))
        values = list(_group_values(group, matches))
        # Знак сложения между полными величинами однозначен только при
        # одинаковых единицах и подписях. Перечисление такого смысла не имеет.
        if len(values) > 1 and all(m["number"].startswith("+") for m in matches[1:]):
            total = values[0]._sum_parts(values)
            if total:
                yield total, matches[0]
                continue
        scope = tuple(sorted(
            (v.role, v.target, v.value) for v in values if v.role.startswith("id:")
        ))
        owner = None
        for value, match in zip(values, matches, strict=True):
            if not value.role.startswith("id:"):
                if scope:
                    value = replace(value, scope=scope)
                if value.role == "per" and owner:
                    value = replace(value, owner=owner)
                if not value.symbol and value.target:
                    owner = value
            yield value, match


def measures(text):
    for value, _ in _measures_with_tokens(text):
        yield value


def _physical_unit(unit):
    if not unit:
        return False
    try:
        scale = unit_scale(unit)
    except ValueError:
        # Неясное обозначение нельзя молча исключить из сверки.
        return True
    if scale is None:
        return False
    dimension, factor = scale
    if dimension == "duration":
        # Секунды и их доли/кратные отличаются от учёта труда в часах и минутах.
        return factor == 1 or any(factor == k for _, _, _, k in _PREFIXES)
    return dimension not in {"calendar", "pieces", "percent", "bytes"}


def _physical_measures(text):
    for value, match in _measures_with_tokens(text):
        if value.literal_prefix and (suffix := PREFIXED_WORD.match(match.string, match.end())):
            # Не приписываем масштаб неизвестной записи. Отличаем её от
            # обычного существительного по базовой единице или смене регистра.
            word = suffix[1]
            if _physical_unit(word[1:]) or (not word.isupper() and not word[1:].islower()):
                yield replace(value, role="invalid")
            continue
        if value.role.startswith("id:") or not (
            _physical_unit(match["target"]) or _physical_unit(match["end_unit"])
        ):
            continue
        if value.owner:
            # Удельный параметр связан с предметом, его количество сверяется отдельно.
            value = replace(value, owner=None, subject=value.subject | {value.owner.target})
        yield value


def measurement_scope_issue(source: str, report: str) -> str:
    """Сверить физические величины двух фрагментов до нормализации регистра.

    Пустой результат не отменяет замечаний остальных правил.
    """
    required = set(_physical_measures(source))
    actual = set(_physical_measures(report))
    if len(required) != len(actual):
        return "manual"
    used = set()
    for bound in required:
        # Сначала привязка без чисел. Нельзя выбрать удобное значение по совпадению.
        candidates = [v for v in actual if bound.same_slot(v)]
        if len(candidates) != 1 or not bound.accepts(candidates[0]):
            return "manual"
        used.add(candidates[0])
    return "" if used == actual else "manual"
