"use strict";

// node tests/test_semantic_ui.cjs [--demo] - автономная копия экрана без сервера.
const fs = require("node:fs");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { tmpdir } = require("node:os");
const { pathToFileURL } = require("node:url");

async function exercise(demo) {
  function doc(id, name, role, texts) {
    return {
      id, name, role, fragments: texts.length, ocr_pages: [],
      content: texts.map((text, i) => ({ id: id + ":" + (i + 1), location: "абзац " + (i + 1), text })),
    };
  }
  const spec = doc("specification", "ТЗ.docx", "Техническое задание", [
    "Провести два семинара.", "Передать три комплекта материалов.", "Порядок работ", "Предоставить запись.",
  ]);
  const report = doc("report", "Отчёт.docx", "Отчёт", [
    "Первый семинар прошёл в мае.", "В июне прошёл второй семинар.", "Не переданы два комплекта материалов.",
  ]);
  const rule = { code: "example", source: "specification:1", verdict: "context", evidence: [], explanation: "Проверка по правилам" };
  const comparisons = [
    { source: "specification:1", verdict: "covered", assessment: "supported", evidence: ["report:1", "report:2"],
      explanation: "В отчёте указаны оба семинара." },
    { source: "specification:2", verdict: "manual", assessment: "contradicted", evidence: ["report:3"],
      explanation: "Проверьте количество переданных комплектов." },
    { source: "specification:3", verdict: "context", assessment: "context", evidence: [], explanation: "Заголовок раздела." },
    { source: "specification:4", verdict: "manual", assessment: "insufficient", evidence: [],
      explanation: "В тексте не удалось установить, передана ли запись." },
  ];
  for (const [index, item] of comparisons.entries()) {
    item.source_quote = spec.content[index].text;
    item.evidence_quotes = item.evidence.map(id => report.content.find(p => p.id === id).text);
    item.evidence_quote = item.evidence_quotes[0] || "";
  }
  const missingCheck = { action: "verify", step: 2, status: "accepted", sources: [comparisons[3].source], rejected: 0,
    votes: { insufficient: 1 }, blocks: { missing: 1 }, insufficient: 1, evidence: [], proof_evidence: [] };
  const job = {
    status: "done", documents: [spec, report],
    result: {
      execution: { source: "qwen", status: "complete", steps: 2, tool_calls: 7, trace: [missingCheck] },
      coverage: { unreviewed: [], semantic: { processed: 4, required: 4, reviewed: 2, manual: 2, unreviewed: [] } },
      comparisons: [rule, comparisons[2], comparisons[0], comparisons[3], comparisons[1]], calculations: [],
      findings: comparisons.filter(c => c.verdict === "manual").map(c => ({
        code: "semantic_requirement", type: "manual", severity: "medium", confidence: "medium",
        explanation: c.explanation, sources: [c.source, ...c.evidence], recommendation: "Сверьте с оригиналом.",
      })),
    },
  };
  jobId = "0".repeat(32);
  render(job);
  if (demo) return;
  function check(ok, message) {
    if (!ok) throw Error(message);
  }
  const panel = $("#review-semantic");
  function toggle() {
    const done = new Promise(resolve => panel.addEventListener("toggle", resolve, { once: true }));
    panel.querySelector("summary").click();
    return done;
  }
  const choose = index => {
    const select = panel.querySelector("select");
    select.selectedIndex = index;
    select.dispatchEvent(new Event("change"));
    check(document.documentElement.scrollWidth <= innerWidth, "Горизонтальная прокрутка");
    return panel.querySelector("article");
  };
  check(panel && !panel.hidden && !panel.open, "Нет свёрнутого раздела Qwen");
  await toggle();
  check(panel.open && panel.querySelectorAll("option").length === 4, "Пропущены сопоставления");
  const chooser = panel.querySelector("select");
  check(chooser.selectedIndex === 3 && panel.querySelector("h3").textContent.includes("Возможное расхождение")
    && $(".review-body .review-hit").textContent === report.content[2].text, "Сначала спорный пункт и его основание");
  check([...chooser.options].every((option, i) => option.textContent.includes(job.result.comparisons[i + 1].source_quote)),
    "Исходный порядок сопоставлений");
  check(/на сверку - 2/i.test(panel.querySelector("summary").textContent)
    && chooser.options[0].textContent.includes("Справка") && chooser.options[1].textContent.includes("Qwen")
    && chooser.options[2].textContent.includes("Подтверждение не найдено"), "Состояния и число пунктов на сверку");
  check($("#comparisons").children.length === 1 && $("#comparisons").textContent.includes(rule.explanation), "Лента задвоена");
  check(/Шагов Qwen - 2.*вызовов инструментов - 7/i.test($("#execution").textContent), "Шаги и вызовы");
  chooser.focus();
  const first = choose(1);
  check(document.activeElement === chooser, "Фокус остаётся в списке");
  check(first.querySelector("h3").textContent.includes("Подтверждено моделью"), "Подтверждение модели");
  check(first.textContent.includes(spec.content[0].text) && first.textContent.includes(comparisons[0].explanation), "Требование и пояснение");
  const links = [...first.querySelectorAll(".source-links a")];
  const parts = [spec.content[0], ...report.content.slice(0, 2)];
  check(links.length === parts.length, "Точные ссылки на источники");
  links.forEach((link, i) => {
    check(decodeURIComponent(link.hash) === "#source-" + parts[i].id, "Неверная ссылка");
    link.click();
    if (innerWidth >= 901) {
      check($(".review-body .review-hit").textContent === parts[i].text, "Контекст фрагмента");
      check(document.activeElement === $(".review-body"), "Фокус на источнике");
      $(".review-body").dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
      check(document.activeElement === link, "Возврат по Escape");
      $(".review-open").click();
    }
    check(dialog.open && $("#source-body").textContent.includes(parts[i].text), "Диалог источника");
    dialog.close();
  });
  const dispute = choose(3);
  check(/возможное расхождение/i.test(dispute.textContent) && /сверк/i.test(dispute.textContent), "Спорный вывод");
  const paragraph = dispute.querySelector(".review-evidence p");
  check(paragraph.textContent === report.content[2].text && paragraph.querySelector("mark")?.textContent === comparisons[1].evidence_quote,
    "Отрицание и буквальная цитата в одном абзаце");
  dispute.querySelector(".review-evidence a").click();
  if (innerWidth >= 901) {
    check($(".review-body .review-hit mark")?.textContent === comparisons[1].evidence_quote, "Цитата в боковой панели");
    $(".review-open").click();
  }
  check(dialog.open && $("#source-body .quote").textContent === report.content[2].text
    && $("#source-body mark")?.textContent === comparisons[1].evidence_quote, "Отрицание и цитата в диалоге");
  dialog.close();
  check($(".review-count strong").textContent === "0", "Подозрение попало в расхождения");
  check(choose(0).querySelector("h3").textContent.includes("Справочн"), "Контекст");
  check(choose(2).querySelectorAll("a").length === 1 && panel.textContent.includes(comparisons[3].explanation),
    "Без доказательств сохранена причина");
  await toggle();
  check(!panel.open && $("#findings a[aria-current]"), "Возврат к замечаниям");
  panel.querySelector("summary").click();
  check(panel.open && chooser.selectedIndex === 2 && panel.querySelector("article h3").textContent.includes("Подтверждение не найдено")
    && panel.querySelector("article").textContent.includes(comparisons[3].explanation),
    "После повторного открытия сохраняется выбор специалиста");

  const gapCount = () => $(".review-count:last-child");
  const gapsHeight = $(".result-actions").offsetHeight;
  const ruleGaps = structuredClone(job);
  ruleGaps.result.coverage.unreviewed = spec.content.slice(1).map(part => part.id);
  ruleGaps.result.findings.push({ ...job.result.findings[0], code: rule.code, sources: [rule.source] });
  render(ruleGaps);
  check(gapCount().querySelector("small").textContent === "Не сверили правила"
    && gapCount().querySelector("strong").textContent === "3" && $("#partial-note").hidden,
    "Qwen завершила сверку, пропуски только у правил");
  const manualCount = $('.review-count[aria-controls="review-manual"]');
  check(manualCount.querySelector("strong").textContent === "3" && manualCount.querySelector("small").textContent.includes("Замечания")
    && $("#result-summary").textContent.includes("4 из 4 фрагментов заявки и ТЗ, из них для ручной сверки - 2"),
    "Замечания для ручной сверки и фрагменты Qwen считаются отдельно");
  gapCount().click();
  check($("#unreviewed-section").open && $("#unreviewed").querySelectorAll("h3").length === 1
    && $("#unreviewed h3").textContent === "Не сверили правила" && $("#unreviewed").querySelectorAll("a").length === 3
    && $("#unreviewed .hint").textContent.includes("и наоборот"), "Переход к пропускам правил и пояснению");
  check($(".result-actions").offsetHeight <= gapsHeight && document.documentElement.scrollWidth <= innerWidth,
    "Подпись пропусков правил помещается в панели");
  render(job);
  check(gapCount().querySelector("small").textContent === "Фрагменты документов"
    && !gapCount().matches("button") && $("#unreviewed-section").hidden, "Без пропусков подпись нейтральная");
  check(!panel.querySelector("article details"), "Без ответов пояснения нет");

  const questions = structuredClone(job);
  const execution = questions.result.execution;
  const yes = { answer: "yes", evidence: ["report:1"] };
  const accepted = { action: "verify", phase: "checklist", status: "accepted", rejected: 0 };
  execution.steps = 9;
  execution.checklist = [
    { step: 3, source: "specification:1", answers: { q1: yes, q2: { answer: "yes", evidence: ["report:2"] } } },
    { step: 6, source: "specification:2", answers: { q1: { answer: "no", evidence: ["report:3"] },
      q2: { answer: "unknown", evidence: [] }, q3: yes } },
    { step: 9, source: "specification:4", answers: { q1: { ...yes } } },
  ];
  execution.trace = [
    { ...accepted, step: 3, sources: ["specification:1"], evidence: ["report:1", "report:2"], votes: { yes: 2 }, supported: 1, blocks: {} },
    { ...accepted, step: 6, sources: ["specification:2"], evidence: ["report:1", "report:3"],
      votes: { yes: 1, no: 1, unknown: 1 }, contradicted: 1, blocks: { conflict: 1 } },
    { ...accepted, step: 9, sources: ["specification:4"], evidence: ["report:1"], votes: { yes: 1 }, insufficient: 1, blocks: { rules: 1 } },
    { action: "finish", step: 9, status: "complete" },
  ];
  for (const index of [3, 4]) {
    const evidence = index === 3 ? [report.content[0]] : report.content;
    Object.assign(questions.result.comparisons[index], { evidence: evidence.map(p => p.id),
      evidence_quotes: evidence.map(p => p.text), evidence_quote: evidence[0].text });
  }
  const reason = "Указанные строки расходятся с проверкой реквизитов или значений по документам.";
  questions.result.comparisons[3].explanation = reason;
  render(questions);
  await toggle();
  const how = panel.querySelector("article details");
  check(how && !how.open && how.querySelector("summary").textContent.includes("Как проверяли пункт"), "Ответы доступны по запросу");
  how.querySelector("summary").focus();
  how.querySelector("summary").click();
  check(how.open && document.activeElement === how.querySelector("summary") && /Вопросов - 3.*«да» - 1.*«нет» - 1.*«неизвестно» - 1/i.test(how.textContent)
    && !/q1|unknown|голос|услови/i.test(how.textContent) && document.documentElement.scrollWidth <= innerWidth,
    "Распределение ответов без содержимого вопросов и технических полей");
  panel.querySelector(".review-nav button:last-child").click();
  const caution = panel.querySelector("article details");
  const reasons = panel.querySelectorAll("article > p");
  check(reasons.length === 1 && reasons[0].textContent === reason && document.documentElement.scrollWidth <= innerWidth,
    "Конкретная причина проверки по вопросам заменяет общую подсказку");
  check(caution && !caution.open && /Вопросов - 1.*«да» - 1.*недостаточно.*ручная сверка/i.test(caution.textContent)
    && !panel.querySelector(".review-supported"), "Положительный ответ не отменяет ручную сверку");
  check(!choose(0).querySelector("details") && /Вопросов - 2.*«да» - 2/i.test(choose(1).querySelector("details").textContent)
    && !panel.querySelector("article details").textContent.includes("ручная сверка"), "У каждого пункта только свои ответы");
  for (const damage of [
    e => delete e.trace, e => e.checklist.pop(), e => e.checklist.push(e.checklist[2]), e => e.trace.push(e.trace[2]),
    e => e.trace[2].step--, e => e.trace[2].phase = "plan", e => e.trace[2].status = "rejected", e => e.trace[2].votes = { no: 0 },
    e => e.trace[2].sources = ["specification:1"], e => e.trace[2].votes.yes++, e => e.trace[2].insufficient = 0,
    e => e.trace[2].evidence = [], e => e.checklist[2].answers.q1.answer = "<img>", e => e.checklist[2].answers.q1.evidence = [],
    e => e.checklist[2].answers.q1.evidence = e.trace[2].evidence = ["report:2"],
  ]) {
    const bad = structuredClone(questions);
    damage(bad.result.execution);
    render(bad);
    panel.open = true;
    const card = choose(2);
    check(!card.querySelector("details") && card.textContent.includes(reason)
      && card.querySelector("h3").textContent.includes("Проверить найденный фрагмент")
      && card.querySelectorAll("a").length === 2, "При повреждении связи сохранены вывод и ссылки " + damage);
  }
  questions.result.comparisons[3].evidence_quote = "Подмена";
  render(questions);
  panel.open = true;
  check(!choose(2).querySelector("details") && /цитата/i.test(panel.querySelector("article").textContent)
    && !panel.textContent.includes(reason),
    "Проблема с цитатой скрывает пояснение, предупреждение сохранено");

  const overlap = structuredClone(job);
  const scope = { code: "task_scope", source: "specification:2", verdict: "covered", evidence: ["report:3"],
    explanation: "В задании и отчёте указана передача комплектов материалов." };
  const pendingRule = { code: "task_scope", source: "specification:1", verdict: "manual", evidence: ["report:1"],
    explanation: "Уточните, сколько семинаров проведено." };
  const pendingFinding = { ...job.result.findings[0], code: pendingRule.code, explanation: pendingRule.explanation,
    sources: [pendingRule.source, ...pendingRule.evidence] };
  overlap.result.comparisons.unshift(scope, pendingRule, { ...scope, source: "specification:4" });
  overlap.result.findings.push(pendingFinding);
  const beforeOverlap = JSON.stringify(overlap);
  render(overlap);
  panel.open = true;
  const scopeCard = panel.querySelector("article");
  check(scopeCard.querySelector("h3").textContent.includes("Возможное расхождение")
    && /правила нашли совпадение.*сверьте/i.test(scopeCard.textContent)
    && scopeCard.textContent.includes(comparisons[1].source_quote) && scopeCard.textContent.includes(comparisons[1].explanation)
    && scopeCard.querySelectorAll("a").length === 2,
    "Совпадение по составу работ и возможное расхождение Qwen требуют сверки по источникам");
  const supportedCard = choose(1);
  check(supportedCard.querySelector(".review-supported") && /отдельное замечание правил.*Ручная сверка/.test(supportedCard.textContent)
    && supportedCard.textContent.includes(comparisons[0].source_quote) && supportedCard.textContent.includes(comparisons[0].explanation)
    && supportedCard.querySelectorAll("a").length === 3,
    "Подтверждение Qwen оставляет видимым замечание правил к тому же пункту");
  check($("#review-manual").textContent.includes(pendingFinding.explanation) && $("#comparisons").textContent.includes(scope.explanation)
    && $('.review-count[aria-controls="review-manual"] strong').textContent === "3"
    && $(".review-count strong").textContent === "0" && /на сверку - 2/i.test(panel.querySelector("summary").textContent)
    && $(".review-partial").hidden && JSON.stringify(overlap) === beforeOverlap, "Обе проверки, счётчики и JSON сохранены");
  check(!choose(2).querySelector("p.review-check") && !choose(0).querySelector("p.review-check"),
    "Недостаток данных и справка не означают спора с правилами");
  scope.code = "task_deadline";
  overlap.result.comparisons.unshift({ ...scope, code: "task_scope", source: "specification:3", evidence: [scope.source, "report:3"] });
  pendingFinding.sources = ["specification:3", pendingRule.source];
  render(overlap);
  panel.open = true;
  check(!choose(3).querySelector("p.review-check") && !choose(1).querySelector("p.review-check"),
    "Другое правило, общий отчёт и упоминание пункта в доказательствах не связывают выводы");
  scope.code = "task_scope";
  pendingFinding.sources = [pendingRule.source];
  overlap.result.execution.status = "partial";
  render(overlap);
  panel.open = true;
  check(!choose(3).querySelector("p.review-check") && !choose(1).querySelector("p.review-check"),
    "При ненадёжном выводе Qwen нет пояснения о пересечении с правилами");

  function showOne(item, status = "done", execution = job.result.execution) {
    const source = spec.content.find(part => part.id === item.source) || spec.content[0];
    const manual = Number(item.verdict === "manual");
    const coverage = { unreviewed: [], semantic: { processed: 1, required: 1, reviewed: 1 - manual, manual, unreviewed: [] } };
    render({ status, documents: [{ ...spec, content: [source], fragments: 1 }, report],
      result: { ...job.result, findings: [], execution, coverage, comparisons: [item] } });
    panel.open = true;
    return panel.querySelector("article");
  }
  function checkManual(article, reason) {
    check(article.querySelector(".review-check") && /сверк/i.test(article.querySelector("h3").textContent)
      && !article.querySelector(".review-supported") && reason.test(article.textContent), "Требуется сверка " + reason);
  }
  const covered = comparisons[0];
  const searchScope = { document: "report", fragments: report.content.length, indexed: report.content.length };
  const searchItem = { ...comparisons[3], scope: searchScope };
  const noTrace = { source: "qwen", status: "complete", steps: 2 };
  const comparison = { action: "compare", step: 1, status: "accepted", sources: [searchItem.source], rejected: 0,
    bindings: [{ source: searchItem.source, verdict: "covered", evidence: ["report:1"] }], evidence: ["report:1"],
    remaining_pages: 0, provisional: [] };
  const context = { ...missingCheck, votes: { context: 1 }, blocks: { context: 1 } };
  const unclear = showOne({ ...searchItem, explanation: "Не удалось исключить наличие проверяемого условия." },
    "done", { ...noTrace, trace: [comparison, context] });
  check(unclear.querySelector("h3").textContent === "Нужна ручная сверка" && !panel.textContent.includes("Подтверждение не найдено")
    && /на сверку - 1/i.test(panel.querySelector("summary").textContent) && unclear.textContent.includes("наличие проверяемого условия"),
    "Ответ context после covered не означает пропуск даже при полной области поиска");
  const bounds = "Нарушены границы 0<x и y>10.";
  check(showOne({ ...searchItem, explanation: bounds }).querySelector("p").textContent === bounds,
    "Знаки сравнения в причине сохраняются как текст");
  check(showOne(searchItem, "done", noTrace).querySelector("h3").textContent === "Подтверждение не найдено",
    "Ссылка на область поиска не заменяет фрагмент");
  check(showOne(comparisons[3], "done", noTrace).querySelector("h3").textContent === "Нужна ручная сверка",
    "Без журнала и области поиска отсутствие ссылки не означает пропуск");
  check(showOne(searchItem, "done", { ...noTrace, checklist: [] }).querySelector("h3").textContent === "Нужна ручная сверка",
    "Для проверки по вопросам без журнала область поиска неоднозначна");
  for (const trace of [[comparison], [context, missingCheck], [{ ...missingCheck, sources: [covered.source] }],
    [{ ...missingCheck, status: "rejected" }], [{ ...missingCheck, votes: { context: 1 } }],
    [{ ...missingCheck, blocks: { context: 1, missing: 1 } }], [{ ...missingCheck, evidence: ["report:1"] }],
    [{ ...missingCheck, proof_evidence: null }], [{ ...missingCheck, conflict_evidence: ["report:1"] }],
    [{ ...missingCheck, phase: "plan" }], [{ ...missingCheck, step: 0 }], [{ ...missingCheck, blocks: { injection: 1 } }]]) {
    showOne(searchItem, "done", { ...noTrace, trace });
    check(!panel.textContent.includes("Подтверждение не найдено") && panel.querySelector("article .review-check"),
      "Неоднозначная проверка не доказывает отсутствие подтверждения");
  }
  for (const explanation of [undefined, "  ", { reason }, "<b>Подмена</b>"]) {
    const card = showOne({ ...comparisons[3], explanation });
    check(card.querySelector("p").textContent.includes("Qwen не указала") && !card.textContent.includes("Подмена"),
      "При отсутствии или порче причины остаётся запасная подсказка");
  }
  for (const change of [{ scope: { ...searchScope, fragments: 2 } }, { context_review: true },
    { evidence: ["report:1"], evidence_quote: "Подмена", evidence_quotes: ["Подмена"] }]) {
    check(showOne({ ...comparisons[3], ...change }).querySelector("h3").textContent === "Нужна ручная сверка",
      "Неполный поиск, спорная роль пункта и плохая цитата остаются на ручной сверке");
  }
  const legacy = { source: covered.source, verdict: "covered", evidence: ["report:1"], evidence_quote: report.content[0].text };
  check(showOne(legacy, "done", { source: "qwen" }).querySelector(".review-supported"), "Старый формат");
  const legacyItems = job.result.comparisons.slice(1).map(({ source, verdict, evidence, evidence_quote }) =>
    evidence_quote ? { source, verdict, evidence, evidence_quote } : { source, verdict, evidence });
  legacyItems[1] = legacy;
  render({ ...job, result: { ...job.result, comparisons: legacyItems } });
  check(panel.querySelector("select").selectedIndex === 2 && panel.querySelector("article .review-check"),
    "Первый пункт ручной сверки в старом формате без оценки");
  const shortened = showOne({ ...legacy, evidence: ["report:3"], evidence_quote: "переданы два комплекта" });
  checkManual(shortened, /цитат/i);
  check(shortened.textContent.includes(report.content[2].text) && shortened.querySelector("mark")?.textContent === "переданы два комплекта",
    "Контекст старого формата");
  for (const fields of [["evidence_quote", "evidence_quotes"], ["evidence_quote"], ["evidence_quotes"], ["source_quote"]]) {
    const missing = { ...covered };
    for (const field of fields) delete missing[field];
    checkManual(showOne(missing), /цитат/i);
  }
  checkManual(showOne({ source: legacy.source, verdict: "covered", evidence: legacy.evidence }), /цитат/i);
  const search = { ...legacy, verdict: "manual", evidence: ["report:2", "report:1"], explanation: "Сверьте материалы.",
    scope: { document: "report", fragments: 3, pages: 0 } };
  const oldManual = showOne(search);
  check(oldManual.querySelector("h3").textContent.includes("ручная сверка") && oldManual.textContent.includes(search.explanation)
    && oldManual.querySelectorAll(".review-evidence mark").length === 1,
    "Одна цитата на несколько ссылок в старом поиске");
  checkManual(showOne({ ...search, evidence_quote: "Подмена" }), /цитат/i);
  checkManual(showOne({ ...search, scope: { document: "report", fragments: 2 } }), /объём поиска/i);
  const long = report.content[2];
  const original = long.text;
  long.text = "Материалы.\n".repeat(7) + original + " <strong>Проверить</strong>";
  const full = showOne(comparisons[1]).querySelector(".review-evidence p");
  check(full.textContent === long.text && !full.querySelector("strong") && full.scrollHeight <= full.clientHeight + 1,
    "Длинный абзац целиком, без интерпретации HTML");
  long.text = original;
  for (const invalid of [
    { source_quote: "Подмена" }, { evidence_quote: "Подмена" }, { evidence_quotes: [...covered.evidence_quotes].reverse() },
    { evidence_quotes: [covered.evidence_quote] }, { evidence_quotes: [covered.evidence_quote, "Подмена"] },
  ]) {
    const article = showOne({ ...covered, ...invalid });
    checkManual(article, /цитат/i);
    check(!article.textContent.includes("Подмена") && !article.textContent.includes(covered.explanation), "Ложное пояснение");
  }
  checkManual(showOne({ ...covered, source: "report:1" }), /заявк|ТЗ/i);
  checkManual(showOne({ ...covered, evidence: ["specification:1"] }), /отчёт/i);
  const mixed = showOne({ ...legacy, evidence: ["report:1", "report:1", "specification:1", "report:999"] });
  checkManual(mixed, /отчёт/i);
  check(mixed.querySelectorAll("a").length === 2, "Оставлены только уникальные доступные ссылки");
  checkManual(showOne({ ...covered, verdict: "manual" }), /оценк/i);
  for (const assessment of ["contradicted", "insufficient", "context", null]) {
    checkManual(showOne({ ...covered, assessment }), /оценк/i);
  }
  for (const [status, model] of [["partial", "complete"], ["done", "partial"]]) {
    checkManual(showOne(covered, status, { source: "qwen", status: model }), /статус/i);
    check(!$(".review-partial").hidden && /статус/i.test($("#partial-note").textContent)
      && $("#result-title").textContent.includes("Частичный"), "Разные статусы");
    check($("#partial-retry").hidden === (status === "done"), "Повтор разрешён сервером");
  }
  check(showOne(covered, "partial", { source: "qwen", status: "partial" }).querySelector(".review-supported"),
    "Действительное сопоставление в частичном отчёте");
  for (const code of [null, "", 0, " ", " padded "]) {
    showOne({ ...rule, code });
    check(panel.hidden && !$("#comparisons").textContent.includes(rule.explanation) && !$(".review-partial").hidden,
      "Неверный код не проходит за правило");
  }
  for (const code of [null, "example"]) {
    showOne({ ...covered, code, evidence_quote: "Подмена" });
    check(!results.textContent.includes("Подмена") && !results.querySelector(".review-supported")
      && !$("#comparisons").textContent.includes(covered.explanation), "Подмена цитаты через code");
  }
  for (const change of [{ processed: 0 }, { required: 3 }, { reviewed: 0 }, { manual: 1 }, { unreviewed: [covered.source] }]) {
    const bad = structuredClone(job);
    bad.status = "partial";
    bad.result.execution.status = "partial";
    Object.assign(bad.result.coverage.semantic, change);
    render(bad);
    check(!panel.querySelector(".review-supported") && !$(".review-partial").hidden && /покрыт/i.test($("#partial-note").textContent)
      && !$("#result-source").textContent.includes("Только результаты") && !$("#partial-note").textContent.includes("0 из 4"),
      "Несогласованное покрытие");
  }

  const legacyPartial = structuredClone(job);
  legacyPartial.status = "partial";
  const old = legacyPartial.result;
  old.execution = { source: "qwen", status: "partial", reason: "Истекло время ожидания.",
    report_coverage: { indexed: 3, read: 2, checked: 2, unchecked: ["report:3"], unread: ["report:3"] } };
  old.comparisons = [rule, comparisons[2], covered];
  old.findings = [];
  old.coverage.semantic = { processed: 2, required: 4, reviewed: 2, manual: 0,
    unreviewed: ["specification:2", "specification:4"] };
  const compare = { action: "compare", status: "accepted", sources: [covered.source] };
  const completed = { ...compare, rejected: 0, remaining_pages: 0, provisional: [] };
  const nextPage = { action: "read", status: "next", sources: [covered.source] };
  const rejected = { ...compare, status: "rejected", rejected: 1, provisional: [] };
  const otherSource = "specification:2";
  for (const trace of [[], [compare], [nextPage, compare], [rejected], [nextPage, rejected],
    [{ ...compare, provisional: [] }], [completed, rejected], [{ ...completed, status: "partial" }],
    [{ ...completed, sources: [otherSource] }], [{ ...nextPage, sources: [otherSource] }],
    [{ ...completed, sources: [] }], [{ ...completed, remaining_pages: 1 }], [{ ...completed, rejected: 1 }],
    [{ ...completed, sources: [covered.source, covered.source] }], [{ ...completed, step: 0 }],
    [{ ...completed, bindings: [{ source: otherSource }] }], [{ ...completed, phase: "checklist" }],
    [completed, { ...completed, sources: [otherSource], bindings: [{ source: covered.source }] }],
    [{ ...completed, provisional: [{ source: otherSource, checked: 2 }], remaining_pages: 1 }],
    [{ ...compare, sources: [covered.source, otherSource], provisional: [{ source: otherSource, checked: 3 }] }],
    [completed, { ...compare, sources: [otherSource], provisional: [{ source: covered.source, checked: 2 }] }],
    [completed, nextPage, { ...completed, sources: [otherSource] }]]) {
    old.execution.trace = trace;
    render(legacyPartial);
    panel.open = true;
    checkManual(panel.querySelector("article"), /отчёт/i);
    check(panel.querySelector("select").selectedOptions[0].textContent.includes("Сверить"), "Предварительный вывод в списке");
    check(!panel.textContent.includes(covered.explanation) && $("#partial-note").textContent.includes("2 из 3"),
      "Неизвестно, с каким требованием не сверили остаток отчёта");
    check(choose(0).querySelector("h3").textContent.includes("Справочн"), "Контекст не требует подтверждения отчётом");
  }
  for (const trace of [[nextPage, completed], [completed, { ...nextPage, sources: [otherSource] }],
    [{ ...completed, status: "partial", rejected: 1 }]]) {
    old.execution.trace = trace;
    render(legacyPartial);
    check(panel.querySelector(".review-supported"), "Принятый пункт завершён независимо от остальных");
  }
  const mixedPages = structuredClone(legacyPartial);
  mixedPages.result.comparisons.push({ ...covered, source: otherSource, source_quote: spec.content[1].text });
  mixedPages.result.coverage.semantic = { processed: 3, required: 4, reviewed: 3, manual: 0, unreviewed: ["specification:4"] };
  mixedPages.result.execution.trace = [nextPage, { ...completed, sources: [otherSource] }, rejected];
  render(mixedPages);
  checkManual(panel.querySelector("article"), /отчёт/i);
  check(panel.querySelector("select").selectedIndex === 1 && choose(2).querySelector(".review-supported"),
    "Отклонённый ответ не снимает сверку первого пункта и не отменяет завершение второго");

  const pages = old.execution.report_coverage;
  const allRead = { ...pages, presented: 3, read: 3, unread: [] };
  const allChecked = { ...allRead, checked: 3, unchecked: [] };
  const binding = { source: covered.source, verdict: "covered", evidence: covered.evidence };
  const bound = { ...completed, bindings: [binding], evidence: binding.evidence };
  function showPages(coverage, trace) {
    const sample = structuredClone(legacyPartial);
    Object.assign(sample.result.execution, { report_coverage: coverage, trace });
    render(sample);
    panel.open = true;
    return panel.querySelector("article");
  }
  function requirePageReview(coverage, trace) {
    checkManual(showPages(coverage, trace), /отчёт/i);
    check(panel.querySelector("select").selectedIndex === 1 && /на сверку - 1/i.test(panel.querySelector("summary").textContent)
      && !panel.textContent.includes(covered.explanation), "В очереди остаётся только требование, без справочного пункта");
  }
  const missingList = { ...pages };
  delete missingList.unchecked;
  requirePageReview(missingList, [nextPage, rejected]);
  requirePageReview({ indexed: 3 }, [bound]);
  requirePageReview(allChecked, [nextPage, rejected]);
  for (const change of [
    { indexed: 4 }, { checked: 3 }, { read: 1 }, { presented: 1 }, { presented: 4 },
    { unchecked: [] }, { unchecked: null }, { unchecked: ["report:999"] }, { unchecked: [otherSource] },
    { checked: 1, unchecked: ["report:3", "report:3"] }, { unread: ["report:1"] },
    { unread: [otherSource] }, { read: 1, unread: ["report:3", "report:3"] },
  ]) {
    requirePageReview({ ...pages, ...change }, [bound]);
    check(!$("#partial-note").textContent.includes("Сверено"), "Нет утверждения о повреждённом покрытии");
  }
  requirePageReview(missingList, [bound]);
  for (const evidence of [["report:999"], ["report:3"], [otherSource], ["report:1", "report:1"], null, []]) {
    requirePageReview(pages, [{ ...completed, bindings: [{ ...binding, evidence }] }]);
  }
  requirePageReview(pages, [{ ...completed, evidence: ["report:3"] }]);
  requirePageReview(pages, [{ ...bound, evidence: ["report:1"] }]);
  requirePageReview(allChecked, [{ ...completed, evidence: ["report:999"] }]);
  requirePageReview({ ...pages, unread: ["report:2"], unchecked: ["report:2"] }, [completed]);
  const firstPage = { ...completed, remaining_pages: 1, provisional: [{ source: covered.source, checked: 1 }] };
  requirePageReview(pages, [{ ...firstPage, bindings: [{ ...binding, evidence: ["report:999"] }] }, nextPage, bound]);
  check(showPages(pages, [{ ...firstPage, bindings: [{ ...binding, evidence: ["report:1"] }] }, nextPage, bound])
    .querySelector(".review-supported"),
    "Следующая страница завершает корректное сопоставление");
  check(showPages(pages, [bound]).querySelector(".review-supported"), "Обоснование прочитано и относится к требованию");
  check(showPages(allChecked, []).querySelector(".review-supported"), "Полный отчёт без журнала переходов");
  check(showOne(covered, "done", { source: "qwen", status: "complete", report_coverage: allChecked, trace: [bound] })
    .querySelector(".review-supported") && $("#partial-note").hidden, "Полная проверка с корректным журналом");
  // Another requirement has not started yet, so the aggregate can include every report fragment.
  const shared = { ...allRead, checked: 0, unchecked: report.content.map(part => part.id) };
  check(showPages(shared, [bound, { ...nextPage, sources: [otherSource] }]).querySelector(".review-supported"),
    "Завершённое требование сохраняет прочитанные основания при общем неполном покрытии");
  check(showPages(shared, [{ ...bound, sources: [covered.source, otherSource], remaining_pages: 1,
    bindings: [binding, { ...binding, source: otherSource }], provisional: [{ source: otherSource, checked: 1 }] }])
    .querySelector(".review-supported"), "Один абзац разрешён в основаниях разных требований");

  const large = doc("report", "Отчёт.docx", "Отчёт", Array.from({ length: 49 },
    (_, i) => report.content[i]?.text || "Фрагмент отчёта " + (i + 1)));
  const interrupted = structuredClone(job);
  interrupted.status = "partial";
  interrupted.documents = [{ ...spec, content: spec.content.slice(0, 2), fragments: 2 }, large];
  const stopped = interrupted.result;
  stopped.execution = { source: "qwen", status: "partial", reason: "Истекло время ожидания.",
    report_coverage: { indexed: 49, read: 48, checked: 48, unchecked: ["report:49"], unread: ["report:49"] } };
  stopped.coverage.semantic = { processed: 2, required: 2, manual: 1, reviewed: 1, unreviewed: [] };
  stopped.comparisons = [covered, { ...comparisons[1], verdict: "manual", assessment: "insufficient",
    scope: { document: "report", fragments: 48, indexed: 49, pages: 0 } }];
  stopped.findings = [{ ...job.result.findings[0], scope: stopped.comparisons[1].scope }];
  render(interrupted);
  checkManual(panel.querySelector("article"), /отчёт/i);
  check($("#partial-note").textContent.includes("48 из 49") && !$("#partial-note").textContent.includes("2 из 2")
    && !$("#result-summary").textContent.includes("2 из 2"), "Незавершённое чтение старого отчёта");
  const scopeLink = $('#findings a[href="#source-report"]');
  check(scopeLink.textContent.includes("фрагментов - 48") && !scopeLink.textContent.includes("фрагментов - 49"),
    "Объём поиска сохранён");
  scopeLink.click();
  check(dialog.open && $("#source-body").textContent.includes("Фрагмент отчёта 49")
    && $("#source-location").textContent.includes("48 из 49"), "Весь отчёт и реальный объём поиска");
  dialog.close();
  panel.open = true;
  check(choose(1).querySelector('a[href="#source-report"]').textContent.includes("48 из 49"),
    "Объём поиска в сопоставлении");
  $(".review-count:last-child").click();
  const last = $('#unreviewed a[href="#source-report%3A49"]');
  check($("#unreviewed-section").open && last && $(".review-count:last-child strong").textContent === "1",
    "Непроверенный абзац отчёта доступен");
  check(gapCount().querySelector("small").textContent === "Не сверила Qwen", "Пропуск в отчёте относится к Qwen");
  last.click();
  check((innerWidth >= 901 ? $(".review-body .review-hit") : $("#source-body")).textContent.includes("Фрагмент отчёта 49"),
    "Переход к непроверенному абзацу");
  if (dialog.open) dialog.close();
  stopped.comparisons = [covered];
  stopped.findings = [];
  stopped.coverage.semantic = { processed: 1, required: 2, manual: 0, reviewed: 1, unreviewed: ["specification:2"] };
  stopped.execution.trace = [{ action: "read", status: "next", sources: [covered.source] }];
  render(interrupted);
  checkManual(panel.querySelector("article"), /отчёт/i);
  stopped.execution.trace = [{ action: "compare", status: "accepted", sources: [covered.source, "specification:2"],
    provisional: [{ source: "specification:2", verdict: "covered", checked: 48 }] }];
  render(interrupted);
  check(panel.querySelector(".review-supported") && !panel.querySelector("select") && $("#partial-note").textContent.includes("1 из 2"),
    "Новый контракт сохраняет завершённое сопоставление");
  check($(".review-count:last-child strong").textContent === "2" && $("#unreviewed").querySelectorAll("a").length === 2
    && $("#unreviewed").textContent.includes("абзац 49") && $("#unreviewed").textContent.includes("абзац 2"),
    "Остатки проверки требования и отчёта доступны раздельно");
  stopped.comparisons = [];
  stopped.coverage.semantic = { processed: 0, required: 2, manual: 0, reviewed: 0, unreviewed: ["specification:1", "specification:2"] };
  render(interrupted);
  check(panel.hidden && $("#unreviewed").querySelectorAll("a").length === 3, "Нет вымышленных результатов");

  const partial = structuredClone(job);
  partial.status = "partial";
  const result = partial.result;
  result.execution = { source: "qwen", status: "partial", reason: "Запрос превышает бюджет контекста Qwen." };
  result.coverage.semantic = { processed: 1, required: 4, reviewed: 0, manual: 1, unreviewed: spec.content.slice(0, 3).map(p => p.id) };
  const unsafe = '<img src=x onerror=alert(1)>' + "текст".repeat(100);
  result.comparisons = [{ ...comparisons[3], explanation: unsafe, evidence: ["report:1"],
    evidence_quote: report.content[0].text, evidence_quotes: [report.content[0].text] }];
  result.findings = [];
  render(partial);
  panel.open = true;
  check(!panel.hidden && panel.querySelectorAll("article a").length === 2, "Частичный результат и ссылки");
  check(!panel.textContent.includes(unsafe) && !panel.querySelector("img"), "Нет свободного текста ответа и HTML");
  check(panel.querySelector("article h3").textContent.includes("Проверить найденный фрагмент"),
    "При частичной проверке доступен конкретный фрагмент");
  render({ ...partial, result: { ...result, comparisons: [comparisons[3]] } });
  check(!panel.textContent.includes("Подтверждение не найдено") && panel.querySelector("article .review-check"),
    "При частичной проверке отсутствие ссылки не подтверждает пропуск");
  render(partial);
  panel.open = true;
  check(!/подтверждено/i.test(panel.textContent), "Приоритет вердикта");
  check($("#partial-note").textContent.includes(result.execution.reason) && !$("#partial-retry").hidden, "Причина остановки");
  check($("#execution").hidden && document.documentElement.scrollWidth <= innerWidth, "Пропущенные числа и длинный текст");
  check($("#partial-note").textContent.includes("1 из 4") && $("#comparisons").closest("details").hidden, "Неполное покрытие");
  check(gapCount().querySelector("small").textContent === "Не сверила Qwen"
    && gapCount().querySelector("strong").textContent === "3" && $("#unreviewed h3").textContent === "Не обработала Qwen"
    && $("#unreviewed").querySelectorAll("h3").length === 1, "Правила завершили сверку, пропуски только у Qwen");
  check($(".result-actions").offsetHeight <= gapsHeight, "Подпись пропусков Qwen помещается в панели");
  result.coverage.unreviewed = ["specification:2", "specification:4"];
  render(partial);
  check(gapCount().querySelector("small").textContent === "Правила и Qwen"
    && gapCount().querySelector("strong").textContent === "4" && $("#unreviewed").querySelectorAll("h3").length === 2
    && $("#unreviewed").querySelectorAll('a[href="#source-specification%3A2"]').length === 2,
    "Общий пропуск учтён один раз и доступен в обеих группах");
  result.coverage.unreviewed = [];
  result.comparisons = [{ ...comparisons[0], evidence: ["report:999"], evidence_quote: "Мнимая цитата" }];
  render(partial);
  check(!panel.querySelector(".review-supported") && !panel.textContent.includes("Мнимая цитата"), "Нет проверяемого основания");
  result.execution.reason = "Qwen недоступна (HTTP 503) или не ответила вовремя. Повторите проверку.";
  result.execution.steps = 1;
  result.execution.tool_calls = 0;
  result.comparisons = [rule];
  result.coverage.semantic = { processed: 0, required: 4, unreviewed: spec.content.map(p => p.id) };
  render(partial);
  const note = $("#partial-note").textContent;
  check(panel.hidden && !panel.querySelector("article") && note.includes("Qwen недоступна (HTTP 503) или не ответила вовремя.")
    && note.match(/Qwen/g).length === 1 && !note.includes("Повторите проверку") && note.includes("0 из 4")
    && !$("#result-source").textContent.includes("Qwen"), "Модель недоступна");
  check($("#execution").textContent.includes("инструментов - 0"), "Нулевое число вызовов");
  // Exercise the real retry buttons, request handling and polling without a server.
  const browser = { fetch: window.fetch, confirm: window.confirm, setTimeout: window.setTimeout };
  const response = (status, data) => ({ status, ok: status < 400, json: async () => data });
  const clickAndWait = button => new Promise(resolve => {
    const observer = new MutationObserver(() => {
      if (!button.disabled) {
        observer.disconnect();
        resolve();
      }
    });
    observer.observe(button, { attributes: true, attributeFilter: ["disabled"] });
    button.click();
  });
  try {
    render(legacyPartial);
    const retryPartial = $("#partial-retry");
    const download = $("#download-result").href;
    const calls = [];
    let accepted = false;
    let terminal = { status: "failed", error: "Ошибка повтора", phase: "Проверка прервалась" };
    let clearedInQueue = false;
    window.confirm = () => false;
    window.setTimeout = callback => queueMicrotask(callback);
    window.fetch = async (path, options) => {
      calls.push([path, options?.method || "GET"]);
      if (path === jobPath() + "/retry" && options?.method === "POST") {
        return accepted ? response(202, { status: "queued", phase: "В очереди", progress: {} })
          : response(429, { error: "Очередь занята" });
      }
      if (path !== jobPath()) throw Error("Неожиданный запрос");
      clearedInQueue = switchView.hidden && results.hidden && !$("#download-result").hasAttribute("href");
      return response(200, terminal);
    };
    retryPartial.click();
    check(!calls.length && !results.hidden && $("#download-result").href === download, "Отмена повтора сохраняет отчёт");
    window.confirm = () => true;
    await clickAndWait(retryPartial);
    check(calls.length === 1 && $("#status-detail").textContent.includes("Очередь занята")
      && !switchView.hidden && $("#download-result").href === download, "Отказ до старта сохраняет частичный отчёт");
    switchView.click();
    check(!results.hidden && !retryPartial.hidden && !retryPartial.disabled, "Возврат после отказа");
    $("#documents").closest("details").open = true;
    $("#documents a").click();
    check(dialog.open && $("#download").hasAttribute("href"), "Исходный документ доступен после отказа");
    dialog.close();
    accepted = true;
    await clickAndWait(retryPartial);
    check(clearedInQueue && calls.length === 3 && calls[2][1] === "GET", "Старый отчёт недоступен уже в очереди");
    check(switchView.hidden && results.hidden && !$("#download").hasAttribute("href")
      && !results.querySelector("a[download][href]") && !retry.hidden && $("#status-detail").textContent.includes(terminal.error),
      "После ошибки нет старых ссылок и доступен повтор");
    switchView.click();
    check(results.hidden, "Скрытый переключатель не возвращает удалённый результат");
    terminal = job;
    await clickAndWait(retry);
    check(!results.hidden && !switchView.hidden && retryPartial.hidden && $("#download-result").href === download
      && panel.querySelectorAll("option").length === 4, "После успешного повтора доступен новый результат");

    // Capture the rendered status before each subsequent poll response.
    async function progressScreens(frames, final) {
      switchView.click();
      const seen = [];
      window.fetch = async path => {
        if (path !== jobPath()) throw Error("Неожиданный запрос при опросе");
        seen.push({
          title: $("#status-text").textContent, detail: $("#status-detail").textContent,
          visible: statusPanel.clientHeight > 0 && results.hidden && setup.classList.contains("checking"),
          fits: document.documentElement.scrollWidth <= innerWidth && statusPanel.scrollWidth <= statusPanel.clientWidth,
        });
        return response(200, frames[seen.length] || final);
      };
      await track(() => frames[0]);
      check(seen.length === frames.length && seen.every(s => s.visible && s.fits), "Видимость статуса без переполнения");
      check(statusPanel.hidden && !results.hidden && !setup.classList.contains("checking"), "Переход от статуса к результату");
      return seen;
    }

    const phase = "Проверка документов с Qwen";
    const running = progress => ({ status: "running", phase, progress });
    const stages = [
      ["classification", 4, "Qwen выделяет требования"],
      ["compare", 3, "Qwen сопоставляет требования с отчётом"],
      ["verification", 2, "Qwen сверяет вывод с текстом отчёта"],
      ["plan", 2, "Qwen составляет вопросы по требованию"],
      ["checklist", 2, "Qwen ищет ответы в отчёте"],
      ["reverse", 0, "Qwen сопоставляет работы с требованиями"],
    ];
    const frames = stages.map(([stage, remaining], i) =>
      running({ stage, remaining, total: 4, step: i + 1, max_steps: 128, tool_calls: i * 3 }));
    const screens = await progressScreens([{ status: "queued", phase: "В очереди", progress: {} }, ...frames], job);
    check(screens[0].title === "В очереди" && !screens[0].detail, "Очередь без фиктивного прогресса");
    stages.forEach(([stage, remaining, title], i) => {
      const screen = screens[i + 1];
      check(screen.title === title && screen.detail.includes("Разобрано фрагментов заявки и ТЗ - " + (4 - remaining) + " из 4")
        && screen.detail.includes("Запрос № " + (i + 1)), "Действие и число разобранных фрагментов " + stage);
      check(!/128|инструмент|подтвержден|проверено|завершен/i.test(screen.detail), "Нет обещания готовности и лимита шагов");
    });
    const fallback = await progressScreens([
      running({ step: 7, max_steps: 128, remaining: 1, tool_calls: 18 }),
      running({ stage: "Выполните команду", step: 8, total: 2, remaining: 3 }),
      running({ stage: "constructor", step: 0, total: 2, remaining: -1 }),
      running({ stage: "plan", total: 4, remaining: "1" }),
      running(null),
    ], legacyPartial);
    check(fallback[0].title === phase && fallback[0].detail === "Запрос № 7", "Старый ответ без лимита");
    check(fallback[1].title === phase && fallback[1].detail === "Запрос № 8", "Неизвестный этап и неверный остаток");
    check(fallback[2].title === phase && !fallback[2].detail && fallback[3].title === stages[3][2]
      && !fallback[3].detail && !fallback[4].detail && !retryPartial.hidden, "Ошибочные поля и частичный результат");
    const rulesPhase = "Сверка по локальным правилам";
    const rulesResult = { ...job.result, findings: [], comparisons: [rule], execution: { source: "rules" }, coverage: { unreviewed: [] } };
    const [rules] = await progressScreens([{ status: "running", phase: rulesPhase, progress: {} }], { ...job, result: rulesResult });
    check(rules.title === rulesPhase && !rules.detail && panel.hidden, "Проверка по правилам без прогресса Qwen");
  } finally {
    Object.assign(window, browser);
  }
  render(job);
  render(job);
  check(panel.querySelectorAll("article").length === 1 && !panel.open, "Повторный показ");
  result.execution = { source: "rules" };
  result.coverage = { unreviewed: [] };
  partial.status = "done";
  render(partial);
  check(panel.hidden && !panel.querySelector("a") && $("#comparisons").textContent.includes(rule.explanation), "Переход к правилам");
  check(!panel.querySelector("button"), "После пустого набора навигация убрана");

  const many = structuredClone(job);
  const sequence = Array.from({ length: 40 }, (_, i) => {
    if ([8, 17, 33].includes(i)) return comparisons[1];
    if ([0, 14, 39].includes(i)) return comparisons[3];
    return i % 2 ? comparisons[2] : comparisons[0];
  });
  const requirements = doc(spec.id, spec.name, spec.role, sequence.map((item, i) => (i + 1) + ". " + item.source_quote));
  many.documents[0] = requirements;
  many.result.comparisons = sequence.map((item, i) => ({
    ...item, source: requirements.content[i].id, source_quote: requirements.content[i].text,
  }));
  const otherReport = { id: "report:4", location: "абзац 4", text: "Передан один комплект материалов." };
  many.documents[1].content.push(otherReport);
  many.documents[1].fragments++;
  many.result.execution.steps = 3;
  many.result.execution.trace = [0, 14, 39].map((index, i) => ({
    ...missingCheck, step: i + 1, sources: [requirements.content[index].id],
  }));
  Object.assign(many.result.comparisons[17], { evidence: [otherReport.id],
    evidence_quote: otherReport.text, evidence_quotes: [otherReport.text] });
  many.result.comparisons[4].evidence = ["report:999"];
  many.result.coverage.semantic = { processed: 40, required: 40, reviewed: 34, manual: 6, unreviewed: [] };
  many.result.findings = many.result.comparisons.filter(item => item.verdict === "manual").map(item => ({
    ...job.result.findings[0], explanation: item.explanation, sources: [item.source, ...item.evidence],
  }));
  render(many);
  await toggle();
  const all = panel.querySelector("select");
  const [previous, next] = panel.querySelectorAll(".review-nav button");
  const position = panel.querySelector('[role="status"]');
  check(previous && next && position && previous.type === "button" && next.type === "button"
    && previous.textContent.includes("Предыдущий") && next.textContent.includes("Следующий"), "Переходы по пунктам на сверку");
  check(all.options.length === 40 && [...all.options].every((option, i) => option.textContent.startsWith((i + 1) + ". ")
    && option.textContent.includes(requirements.content[i].text)), "Общий список сохраняет порядок и номера");
  check(/возможное расхождение/i.test(all.options[8].textContent) && /подтверждение не найдено/i.test(all.options[0].textContent)
    && /сверить/i.test(all.options[4].textContent) && !/подтверждает/i.test(all.options[4].textContent), "Статусы с учётом качества ссылок");
  function checkPosition(number, index, target) {
    const active = panel.querySelector('a[aria-current="true"]');
    check(all.selectedIndex === index && position.textContent === "На сверку " + number + " из 7"
      && panel.querySelector("article .review-fragment mark").textContent === requirements.content[index].text
      && decodeURIComponent(active.hash) === "#source-" + target.id && $(".review-body .review-hit mark").textContent === target.text,
      "Позиция, цитата и источник для пункта " + (index + 1));
    check(document.documentElement.scrollWidth <= innerWidth && panel.querySelectorAll("article").length === 1,
      "На экране одна карточка без горизонтальной прокрутки");
  }
  checkPosition(1, 8, report.content[2]);
  next.focus();
  for (const [step, index] of [17, 33, 0, 14, 39, 4, 8].entries()) {
    next.click();
    check(document.activeElement === next, "Фокус остаётся на следующем пункте");
    const reportPart = many.documents[1].content.find(part => part.id === many.result.comparisons[index].evidence[0]);
    checkPosition((step + 1) % 7 + 1, index, reportPart || requirements.content[index]);
  }
  previous.focus();
  previous.click();
  checkPosition(7, 4, requirements.content[4]);
  check(document.activeElement === previous && !panel.querySelector(".review-supported"), "Обратный переход к повреждённой ссылке");
  all.focus();
  choose(14);
  checkPosition(5, 14, requirements.content[14]);
  previous.click();
  checkPosition(4, 0, requirements.content[0]);
  choose(1);
  check(position.textContent === "Всего на сверку 7" && panel.querySelector("article h3").textContent.includes("Справочный"),
    "У справки нет номера в очереди на сверку");
  next.click();
  checkPosition(1, 8, report.content[2]);
  choose(2);
  previous.click();
  checkPosition(7, 4, requirements.content[4]);
  for (const manual of [1, 0]) {
    const items = [comparisons[0], comparisons[2], comparisons[1]].slice(0, 2 + manual);
    const content = items.map(item => spec.content.find(part => part.id === item.source));
    const short = { ...job.result, comparisons: items, findings: job.result.findings.slice(0, manual),
      coverage: { unreviewed: [], semantic: { processed: items.length, required: items.length, reviewed: 2, manual, unreviewed: [] } } };
    render({ ...job, result: short, documents: [{ ...spec, content, fragments: content.length }, report] });
    check(!panel.querySelector("button") && panel.querySelector("select"), "При нуле или одном пункте остаётся только общий выбор");
  }
  render(many);
  check(panel.querySelectorAll(".review-nav button").length === 2 && panel.querySelector("select").selectedIndex === 8,
    "После набора без спорных пунктов навигация начинается с первого возможного расхождения");
  const grouped = structuredClone(many);
  grouped.result.execution.trace.shift();
  Object.assign(grouped.result.comparisons[0], { evidence: [otherReport.id], evidence_quote: otherReport.text,
    evidence_quotes: [otherReport.text], explanation: unsafe });
  const before = JSON.stringify(grouped);
  render(grouped);
  check(panel.querySelector(".review-first").textContent === "Возможное расхождение - 3",
    "Приоритет и число видны до раскрытия панели");
  await toggle();
  const shortcuts = [...panel.querySelectorAll(".review-groups button")];
  const titles = ["Возможное расхождение", "Подтверждение не найдено", "Проверить найденный фрагмент", "Сверить вручную"];
  check(shortcuts.length === 4 && shortcuts.every((link, i) => link.textContent.includes(titles[i])
    && Number(link.querySelector("strong").textContent) === [3, 2, 1, 1][i]) && /на сверку - 7/i.test(panel.querySelector("summary").textContent),
    "Группы учитывают только ручные пункты и отдельно показывают проблему со ссылкой");
  for (const i of [2, 1, 3, 0]) {
    const jump = shortcuts[i];
    jump.focus();
    jump.click();
    check(document.activeElement === jump && panel.querySelector("select").selectedIndex === [8, 14, 0, 4][i]
      && panel.querySelector('[role="status"]').textContent === "На сверку " + [1, 4, 6, 7][i] + " из 7"
      && document.documentElement.scrollWidth <= innerWidth, "Переход к началу группы " + titles[i]);
    if (i === 2) check(panel.querySelector("article h3").textContent.includes(titles[i])
      && panel.querySelector("a[aria-current]").hash === "#source-report%3A4" && !panel.textContent.includes(unsafe),
      "У найденного фрагмента есть связанный источник без произвольного текста");
  }
  panel.querySelector(".review-nav button:last-child").click();
  check(panel.querySelector("select").selectedIndex === 17 && JSON.stringify(grouped) === before,
    "После перехода по группе кнопки продолжают обход без изменения результата");
  const ambiguous = structuredClone(grouped);
  const question = ambiguous.result.comparisons[14];
  question.scope = { document: "report", fragments: 4, indexed: 4 };
  ambiguous.result.execution.trace[0] = { ...context, sources: [question.source] };
  render(ambiguous);
  check([...panel.querySelectorAll(".review-groups strong")].map(node => node.textContent).join() === "3,1,1,2"
    && panel.querySelector("select").options[14].textContent.includes("Сверить вручную")
    && /на сверку - 7/i.test(panel.querySelector("summary").textContent),
    "Неясное назначение пункта не увеличивает число ненайденных подтверждений");
  dump("SEMANTIC PASS " + innerWidth + "\n");
}

const dir = fs.mkdtempSync(path.join(tmpdir(), "semantic-ui-"));
const demo = process.argv.includes("--demo");
async function run() {
  const root = path.join(__dirname, "../auditor/static");
  for (const file of ["app.js", "results.js", "style.css", "results.css"]) {
    fs.copyFileSync(path.join(root, file), path.join(dir, file));
  }
  const page = path.join(dir, "index.html");
  const html = fs.readFileSync(path.join(root, "index.html"), "utf8").replaceAll("/static/", "./");
  fs.writeFileSync(page, html.replace("</head>", `<script>
    window.fetch = () => Promise.reject(Error("offline"));
    window.onerror = message => window.dump?.("SEMANTIC ERROR " + message + "\\n");
    window.addEventListener("unhandledrejection", event => window.onerror(event.reason));
    window.addEventListener("DOMContentLoaded", () => {
      if (!${demo} && location.search !== "?size=" + innerWidth + "," + innerHeight) {
        return window.onerror("Неверный размер окна " + innerWidth + "x" + innerHeight);
      }
      (${exercise})(${demo}).catch(window.onerror);
    });
  </script></head>`));
  if (demo) {
    console.log(page);
  } else {
    const profile = path.join(dir, "profile");
    const env = { PATH: process.env.PATH, HOME: path.join(dir, "home"), TMPDIR: dir, LIBGL_ALWAYS_SOFTWARE: "1",
      XDG_CACHE_HOME: path.join(dir, "cache"), XDG_CONFIG_HOME: path.join(dir, "config") };
    for (const folder of [profile, env.HOME, env.XDG_CACHE_HOME, env.XDG_CONFIG_HOME]) fs.mkdirSync(folder);
    fs.writeFileSync(path.join(profile, "user.js"), 'user_pref("browser.dom.window.dump.enabled", true);\n' +
      'user_pref("gfx.webrender.software", true);\nuser_pref("webgl.disabled", true);\n' +
      'user_pref("network.proxy.type", 1);\nuser_pref("network.proxy.http", "127.0.0.1");\n' +
      'user_pref("network.proxy.http_port", 1);\nuser_pref("network.proxy.share_proxy_settings", true);\n');
    for (const size of ["1366,768", "360,800", "1503,945"]) {
      await runFirefox(profile, env, size);
      console.log("OK", size);
    }
  }
}

// --screenshot exits at page load, before the asynchronous checks have finished.
function runFirefox(profile, env, size) {
  const [width, height] = size.split(",");
  const page = path.join(dir, "viewport.html");
  // Firefox enforces a minimum outer window width even in headless mode.
  fs.writeFileSync(page, `<!doctype html><iframe width="${width}" height="${height}" src="index.html?size=${size}"></iframe>`);
  return new Promise((resolve, reject) => {
    const child = spawn("firefox", ["--headless", "--no-remote", "--profile", profile, pathToFileURL(page).href], { env });
    const pass = "SEMANTIC PASS " + width + "\n";
    let output = "";
    let errors = "";
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      child.kill("SIGKILL");
    }, 20000);
    child.on("error", reject);
    child.stderr.setEncoding("utf8").on("data", chunk => { errors += chunk; });
    child.stdout.setEncoding("utf8").on("data", chunk => {
      output += chunk;
      if (output.includes(pass) || /SEMANTIC ERROR.*\n/.test(output)) child.kill();
    });
    child.on("close", (code, signal) => {
      clearTimeout(timer);
      const log = output + errors;
      if (timedOut || (code !== 0 && signal !== "SIGTERM") || !output.includes(pass) || log.includes("SEMANTIC ERROR")) {
        const failures = log.match(/SEMANTIC ERROR.*/g);
        reject(Error(size + (timedOut ? " timeout" : "") + "\n" + (failures?.join("\n") || log)));
      } else {
        resolve();
      }
    });
  });
}

run().catch(error => {
  console.error(error);
  process.exitCode = 1;
}).finally(() => {
  if (!demo) fs.rmSync(dir, { recursive: true, force: true });
});
