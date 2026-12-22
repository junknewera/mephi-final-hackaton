"use strict";

(() => {
  const desktop = matchMedia("(min-width: 901px)");
  const quotedSources = new WeakMap();
  const list = element("div", undefined, "review-list");
  const materials = results.querySelector(".details-panel");
  const gaps = $("#unreviewed-section");
  const semantic = element("details", undefined, "panel review-semantic");
  semantic.id = "review-semantic";
  const counts = element("div", undefined, "review-counts");
  const execution = element("details");
  const coverage = element("p", undefined, "hint");
  const comparisonTitle = $("#comparisons").closest("details").querySelector("summary");
  const standardTitle = comparisonTitle.textContent;
  const footer = element("footer", undefined, "review-footer");
  const partial = element("div", undefined, "review-partial");
  const actions = results.querySelector(".result-actions");

  // Keep the original controls, details and render targets across jobs.
  actions.before(partial);
  partial.append($("#partial-note"), $("#partial-retry"));
  actions.prepend(counts);
  footer.append($("#release-result"), $("#result-action-error"));
  execution.append(element("summary", "Покрытие и ход проверки"), coverage, $("#result-summary"), $("#execution"));
  materials.append(execution);
  gaps.classList.add("panel");
  list.append(semantic, $("#findings"), gaps, materials, footer);

  const search = element("details", undefined, "panel review-semantic");
  search.id = "review-search";
  semantic.after(search);

  function renderSearch(data) {
    search.open = false;
    search.replaceChildren();
    search.hidden = !data;
    if (!data) return;
    const review = data.review;
    const suggestions = new Map((review?.items || []).map(x => [x.source, x]));
    const labels = {
      possible_conflict: "Возможное расхождение",
      insufficient: "Недостаточно данных",
      possible_match: "Возможное соответствие",
      possible_context: "Возможно, справка",
    };
    const priority = { possible_conflict: 0, insufficient: 1, possible_match: 3, possible_context: 4 };
    const rank = row => priority[suggestions.get(row.source)?.suggestion] ?? 2;
    const rows = [...(data.rows || [])].sort((a, b) => rank(a) - rank(b));
    const summary = element("summary", review ? "Сравнение фрагментов с Qwen" : "Поиск по смыслу");
    search.append(summary);
    if (!rows.length) {
      const message = {
        empty: "Для поиска нужны текст задания и текст отчёта.",
        limit: "Комплект превышает лимит поиска. Откройте документы для ручной сверки.",
      }[data.status] || "Локальная модель недоступна. Остальные проверки выполнены отдельно.";
      search.append(element("p", message, "hint"));
      return;
    }
    summary.append(element("span", "Пунктов для сравнения · " + rows.length, "hint"));
    if (review) {
      const detail = review.scope === "all_passages"
        ? "Qwen сопоставляет пункт со всеми текстовыми фрагментами отчёта, кроме заголовков."
        : "Qwen видит до двух найденных фрагментов на пункт.";
      search.append(element("p", detail + " Подсказки не подтверждают выполнение работ и не меняют замечания аудитора.", "hint"));
      if (review.status !== "complete") {
        search.append(element("p", "Не все пункты удалось сопоставить. Сверьте их по оригиналам.", "review-check"));
      }
    } else {
      search.append(element("p", "Здесь показаны похожие фрагменты. Они могут противоречить заданию. Проверьте текст перед выводом о выполнении.", "hint"));
    }
    if (data.truncated?.length) {
      search.append(element("p", "Для длинных фрагментов поиск учитывает только начало. Откройте оригиналы.", "review-check"));
    }
    const chooser = element("select");
    chooser.setAttribute("aria-label", "Пункт заявки или технического задания");
    for (const [i, row] of rows.entries()) {
      const ref = fragments.get(row.source);
      const role = ref?.doc.id === "application" ? "Заявка" : "ТЗ";
      const label = review ? (labels[suggestions.get(row.source)?.suggestion] || "Без оценки") + " · " : "";
      chooser.append(element("option", (i + 1) + ". " + label + role + " · " + (ref?.part.text || "").slice(0, 100)));
    }
    const content = element("article");
    function display() {
      const row = rows[chooser.selectedIndex];
      content.replaceChildren();
      const item = suggestions.get(row.source);
      if (review) {
        content.append(element("h3", labels[item?.suggestion] || "Без оценки Qwen",
          rank(row) < 3 ? "review-check" : ""));
      }
      const candidates = [...new Set([...(item?.selected || []), ...row.candidates])];
      for (const [i, id] of [row.source, ...candidates].entries()) {
        const ref = fragments.get(id);
        if (!ref) continue;
        const block = element("div", undefined, "review-fragment");
        block.append(sourceLinks([id]), element("p", ref.part.text));
        const caption = item?.selected.includes(id) ? "Отчёт · выбрано Qwen" : "Фрагмент отчёта " + i;
        content.append(element("h4", i ? caption : "Исходный пункт"), block);
      }
      if (search.open) select(content.querySelectorAll(".source-links a")[1] || firstSource(content));
    }
    chooser.addEventListener("change", display);
    search.ontoggle = () => {
      if (search.open) display();
      else if (search.contains(current())) select(firstSource($("#findings")) || firstSource(gaps));
    };
    search.append(chooser, content);
    display();
    if (review) search.open = true;
  }

  function button(label, className) {
    const node = element("button", label, className);
    node.type = "button";
    return node;
  }

  const viewer = element("aside", undefined, "panel review-source");
  viewer.id = "review-source";
  viewer.setAttribute("aria-label", "Источник");
  const heading = element("div", undefined, "review-document");
  heading.setAttribute("aria-live", "polite");
  heading.setAttribute("aria-atomic", "true");
  const body = element("div", undefined, "review-body");
  body.tabIndex = 0;
  body.setAttribute("role", "region");
  body.setAttribute("aria-label", "Фрагмент в контексте");
  const tools = element("div", undefined, "review-tools");
  const open = button("Открыть источник", "review-open");
  const scan = button("Показать скан", "review-scan");
  const download = element("a", "Скачать оригинал");
  download.download = "";
  tools.append(open, scan, download);
  viewer.append(element("h2", "Источник"), heading, body, tools);
  results.querySelector(".work-grid").append(list, viewer);

  function sourceId(link) {
    return decodeURIComponent(link.hash.slice("#source-".length));
  }

  function cellAddress(cell) {
    // Only the workbook's public location is an Excel address. Other formats
    // also use A1-like IDs internally, even for cells extracted from a scan.
    return cell.location.match(/^(лист «.*»), ([A-Z]+)([1-9]\d*)$/);
  }

  function cellValue(cell) {
    return cell.number === cell.text ? formattedNumber(cell.number) : cell.text;
  }

  function rowFields(row, part) {
    const fields = element("dl", undefined, "review-row");
    fields.setAttribute("aria-label", row.location);
    if (row === part) fields.classList.add("review-hit");
    const prefix = row.location + ", ";
    for (const cell of row.cells) {
      const location = cell.location.startsWith(prefix) ? cell.location.slice(prefix.length) : cell.location;
      const position = cellAddress(cell);
      const name = element("dt", position ? position[2] + position[3] : location);
      const field = element("div");
      if (cell === part) {
        field.className = "review-hit";
        field.setAttribute("aria-current", "true");
      }
      field.append(name, element("dd", cellValue(cell)));
      fields.append(field);
    }
    return fields;
  }

  function tableKey(row) {
    if (!row?.cells?.length) return;
    return cellAddress(row.cells[0])?.[1] || row.id.match(/^(.+:[tp]\d+):r\d+$/)?.[1];
  }

  function rowContext(rows, index, part) {
    const block = element("div", undefined, "review-rows");
    const row = rows[index];
    block.append(element("h3", row.location, "review-row-title"), rowFields(row, part));
    const previous = rows[index - 1];
    const key = tableKey(row);
    if (key && key === tableKey(previous)) {
      block.append(element("h3", previous.location, "review-row-title"), rowFields(previous));
    }
    return block;
  }

  window.renderSourceCell = (content, doc, part) => {
    if (!part) return;
    const index = doc.content.findIndex(row => row.cells?.includes(part));
    if (index < 0) return;
    // openSource already created the page viewer and wired up its zoom controls.
    content.replaceChildren(rowContext(doc.content, index, part), ...content.querySelectorAll("details"));
  };

  function sheetContext(rows, selected, part) {
    const table = element("table");
    table.setAttribute("aria-label", part.location);
    const sheet = cellAddress(rows[selected].cells[0])?.[1];
    const nearby = rows.slice(Math.max(0, selected - 1), selected + 2);
    const columns = new Set();
    const lines = [];
    for (const row of nearby) {
      const cells = new Map();
      for (const cell of row.cells || []) {
        const address = cellAddress(cell);
        if (!address || address[1] !== sheet) continue;
        columns.add(address[2]);
        cells.set(address[2], cell);
      }
      if (cells.size) lines.push({ row, cells });
    }
    const letters = [...columns].sort((a, b) => a.length - b.length || a.localeCompare(b));
    const head = table.createTHead().insertRow();
    head.append(element("td"));
    for (const letter of letters) head.append(element("th", letter));
    const content = table.createTBody();
    for (const { row, cells } of lines) {
      const tr = content.insertRow();
      const rowLabel = element("th", cellAddress(cells.values().next().value)[3]);
      rowLabel.scope = "row";
      tr.append(rowLabel);
      if (row === part) tr.className = "review-hit";
      for (const letter of letters) {
        const cell = cells.get(letter);
        const td = tr.insertCell();
        if (!cell) continue;
        td.textContent = cellValue(cell);
        if (cell === part) td.className = "review-hit";
      }
    }
    return table;
  }

  function context(doc, part, quote) {
    const index = doc.content.findIndex(row => row === part || row.cells?.includes(part));
    const row = doc.content[index];
    if (row?.cells?.length) {
      return cellAddress(row.cells[0])
        ? sheetContext(doc.content, index, part)
        : rowContext(doc.content, index, part);
    }
    const paragraphs = element("div", undefined, "review-text");
    const nearby = row ? doc.content.slice(Math.max(0, index - 1), index + 2) : [part];
    for (const item of nearby) {
      const hit = item === part;
      const block = element("div");
      block.append(element("p", item.location, "hint"),
        hit && quote ? quotedText("p", item.text, quote, "review-hit")
          : element(hit ? "mark" : "p", item.text, hit ? "review-hit" : ""));
      paragraphs.append(block);
    }
    return paragraphs;
  }

  function current() {
    return results.querySelector('.source-links a[aria-current="true"]');
  }

  function linkedSource(link) {
    return link && (quotedSources.get(link) || fragments.get(sourceId(link)));
  }

  function select(link) {
    current()?.removeAttribute("aria-current");
    const ref = linkedSource(link);
    viewer.hidden = !ref;
    if (!ref) {
      heading.replaceChildren();
      body.replaceChildren();
      download.removeAttribute("href");
      return;
    }
    link.setAttribute("aria-current", "true");
    const { doc, part } = ref;
    const location = element("p", part.location);
    const engine = ocrLabels[doc.ocr_sources?.[part.page]];
    if (part.ocr) location.append(" · OCR", engine ? " · " + engine : "");
    heading.replaceChildren(element("h3", sourceName(doc)), location);
    scan.hidden = !doc.ocr_pages.includes(part.page);
    if (doc.unverified_raster_pages?.includes(part.page)) {
      heading.append(element("p", "Проверьте скан вручную.", "review-warning"));
    }
    download.href = jobPath() + "/documents/" + doc.id;
    viewer.scrollTop = 0;
    body.replaceChildren(context(doc, part, ref.quote));
    // render() still has #results hidden. Scroll only the preview after showResult().
    requestAnimationFrame(() => {
      const hit = body.querySelector(".review-hit");
      if (!hit || !body.clientWidth) return;
      const bounds = hit.getBoundingClientRect();
      const panel = body.getBoundingClientRect();
      body.scrollLeft += bounds.left - panel.left - Math.max(0, (body.clientWidth - bounds.width) / 2);
      const header = body.querySelector("thead")?.offsetHeight || 0;
      body.scrollTop += bounds.top - panel.top - Math.max(header, (body.clientHeight - bounds.height) / 2);
    });
  }

  function openSelected() {
    openSource(linkedSource(current()));
  }

  open.addEventListener("click", openSelected);
  scan.addEventListener("click", () => {
    openSelected();
    const details = dialog.querySelector("#source-body details");
    if (details) {
      details.open = true;
      details.querySelector("summary").focus();
      details.scrollIntoView({ block: "nearest" });
    }
  });

  // Capture only fragment links in split view. Document links and narrow screens
  // keep evidenceLink's own dialog handler, including all scan controls.
  results.addEventListener("click", event => {
    const link = event.target.closest('.source-links a[href^="#source-"]');
    if (!link || !desktop.matches || !fragments.has(sourceId(link))) return;
    event.preventDefault();
    event.stopPropagation();
    select(link);
    if (event.detail === 0) body.focus({ preventScroll: true });
  }, true);

  viewer.addEventListener("keydown", event => {
    if (event.key === "Escape") current()?.focus();
  });

  function firstSource(section) {
    const first = section.querySelector(".source-links a");
    const card = first?.closest(".finding");
    return card?.querySelector("[data-review-primary]") || first;
  }

  const verdicts = { supported: "covered", contradicted: "manual", insufficient: "manual", context: "context" };

  const reviewTypes = {
    conflict: { label: "Возможное расхождение", title: "Возможное расхождение. Нужна сверка",
      hint: "Сравните требование и выделенный текст отчёта." },
    missing: { label: "Подтверждение не найдено", hint: "Qwen не указала подтверждающий фрагмент. Проверьте отчёт вручную." },
    linked: { label: "Проверить найденный фрагмент", hint: "Сверьте с требованием. Для подтверждения недостаточно данных." },
    other: { label: "Сверить вручную", title: "Нужна ручная сверка", hint: "Сопоставьте исходный пункт с оригиналом отчёта." },
  };

  function searchFoundNothing({ source, scope }, { trace = [], steps, checklist }, size) {
    if (scope !== undefined && (scope?.document !== "report" || scope.fragments !== size ||
        (scope.indexed !== undefined && scope.indexed !== size))) return false;
    if (!Array.isArray(trace)) return false;
    // Older searches only recorded the scope. Checklist also sets it for context and errors.
    if (checklist === undefined && trace.every(event => event?.action && !["compare", "verify"].includes(event.action))) {
      return Boolean(scope);
    }
    const checks = trace.filter(event => event?.action === "verify" &&
      Array.isArray(event.sources) && event.sources.includes(source));
    const check = checks[0];
    if (checks.length !== 1 || check.sources.length !== 1 || Object.hasOwn(check, "phase") ||
        check.status !== "accepted" || check.rejected !== 0 || !Number.isSafeInteger(check.step) || check.step < 1 ||
        (steps !== undefined && (!Number.isSafeInteger(steps) || check.step > steps))) return false;
    const { evidence, proof_evidence: proof = [], conflict_evidence: conflict = [] } = check;
    return check.insufficient === 1 && !["supported", "contradicted", "context"].some(key => Object.hasOwn(check, key)) &&
      check.blocks?.missing === 1 && Object.keys(check.blocks).length === 1 &&
      check.votes?.insufficient === 1 && Object.keys(check.votes).length === 1 &&
      [evidence, proof, conflict].every(ids => Array.isArray(ids) && !ids.length);
  }

  function reviewType({ item, issue, evidence }, complete, size, execution) {
    if (issue) return reviewTypes.other;
    if (item.verdict !== "manual") return;
    if (item.assessment === "contradicted") return reviewTypes.conflict;
    if (item.assessment !== "insufficient" || item.context_review) return reviewTypes.other;
    // A search scope is not a citation. Only use the decision's validated report links.
    if (evidence.size) return reviewTypes.linked;
    if (complete && size && searchFoundNothing(item, execution, size)) return reviewTypes.missing;
    return reviewTypes.other;
  }

  function matchFragment(ref, quote) {
    const block = element("div", undefined, "review-fragment");
    const text = ref.part.text || "";
    const literal = typeof quote === "string" && quote.trim() && text.includes(quote) ? quote : "";
    const target = literal ? { ...ref, quote: literal } : ref;
    const links = element("div", undefined, "source-links");
    const link = evidenceLink(target);
    if (literal) quotedSources.set(link, target);
    links.append(link);
    block.append(links, quotedText("p", text, literal));
    return block;
  }

  function validQuotes(item, source, evidence, cycle) {
    const texts = [...evidence.values()].map(({ ref }) => ref.part.text);
    const quote = item.evidence_quote;
    if (cycle) {
      return item.source_quote === source.part.text && Array.isArray(item.evidence_quotes) &&
        item.evidence_quotes.length === texts.length && item.evidence_quotes.every((q, i) => q === texts[i]) &&
        quote === (texts[0] ?? "");
    }
    if (!Object.hasOwn(item, "evidence_quote")) return item.verdict !== "covered";
    if (typeof quote !== "string" || !quote.trim() || !texts.length) return false;
    // A legacy search could cite one of several paragraphs. Never let a short
    // quotation stand for a positive decision about the full paragraph.
    if (item.verdict === "covered") return texts.every(text => text.trim() === quote.trim());
    const compact = text => text.toLowerCase().replaceAll("ё", "е").trim().replace(/\s+/gu, " ");
    const contains = text => compact(text).includes(compact(quote));
    return item.scope?.document === "report" ? texts.some(contains) : texts.every(contains);
  }

  function inspectMatch(item, cycle, reportParts, coverageIssue) {
    const source = fragments.get(item.source);
    const validSource = ["application", "specification"].includes(source?.doc.id);
    let issue = "";
    if (!validSource) issue = "Источник требования должен быть фрагментом заявки или ТЗ.";
    if (!cycle && item.verdict === "manual" && Object.hasOwn(item, "scope") &&
        (item.scope?.document !== "report" || item.scope.fragments !== reportParts.size)) {
      issue ||= "Объём поиска не совпадает с размером отчёта.";
    }
    if (!["covered", "context", "manual"].includes(item.verdict) ||
        (cycle && (typeof item.assessment !== "string" || verdicts[item.assessment] !== item.verdict))) {
      issue ||= "Оценка содержания и итоговый вывод не совпадают.";
    }
    const ids = Array.isArray(item.evidence) ? item.evidence : [];
    if (!Array.isArray(item.evidence) || (!ids.length && (item.verdict === "covered" || item.assessment === "contradicted")) ||
        (ids.length && item.verdict === "context")) {
      issue ||= "Ссылки на отчёт не соответствуют выводу.";
    }
    const evidence = new Map();
    for (const [index, id] of ids.entries()) {
      const ref = fragments.get(id);
      if (!reportParts.has(ref?.part)) {
        issue ||= ref ? "Ссылка ведёт в другой документ вместо отчёта." : "Фрагмент отчёта недоступен.";
        continue;
      }
      if (evidence.has(id)) {
        issue ||= "Ссылка на фрагмент отчёта повторяется.";
        continue;
      }
      const quote = !cycle ? item.evidence_quote : Array.isArray(item.evidence_quotes) ? item.evidence_quotes[index] : undefined;
      evidence.set(id, { ref, quote });
      if (!ref.part.text?.trim()) issue ||= "Нет текста для проверки цитаты.";
    }
    if (!issue && (!source.part.text?.trim() || !validQuotes(item, source, evidence, cycle))) {
      issue = "Цитата отсутствует или не совпадает с полным текстом фрагмента.";
    }
    issue ||= coverageIssue;
    return { item, source: validSource ? source : null, evidence, issue };
  }

  function ruleNote(item, rules, findings) {
    const sameSource = rules.filter(rule => rule.source === item.source);
    if (item.assessment === "contradicted" && sameSource.some(rule =>
      rule.code === "task_scope" && rule.verdict === "covered")) {
      return "Правила нашли совпадение в описании работ. Сверьте источники обеих проверок.";
    }
    // A manual comparison does not always produce a finding.
    if (item.verdict === "covered" && sameSource.some(rule => rule.verdict === "manual" &&
      findings.some(finding => finding.type === "manual" && finding.code === rule.code && finding.sources[0] === item.source))) {
      return "По этому пункту есть отдельное замечание правил в разделе «Ручная сверка».";
    }
  }

  function checklistDetails(item, { checklist, trace, steps }) {
    if (!Array.isArray(checklist) || !Array.isArray(trace) || !item.assessment || item.verdict === "context") return;
    const records = checklist.filter(row => row?.source === item.source);
    if (records.length !== 1) return;
    const { step, answers } = records[0];
    if (!Number.isSafeInteger(step) || step < 1 || (steps !== undefined && (!Number.isSafeInteger(steps) || step > steps)) ||
        checklist.some(row => row?.step === step && row.source !== item.source)) return;
    const events = trace.filter(e => e?.phase === "checklist" &&
      (e.step === step || (Array.isArray(e.sources) && e.sources.includes(item.source))));
    const event = events[0];
    if (events.length !== 1 || event.step !== step || event.action !== "verify" || event.status !== "accepted" ||
        event.rejected !== 0 || !Array.isArray(event.sources) || event.sources.length !== 1 || event.sources[0] !== item.source ||
        event[item.assessment] !== 1 || Object.keys(verdicts).some(key => key !== item.assessment && Object.hasOwn(event, key))) return;

    if (!answers || typeof answers !== "object" || Array.isArray(answers)) return;
    // qwen_cycle limits a checklist to 6 questions and each answer to 32 references.
    const total = Object.keys(answers).length;
    if (!total || total > 6) return;
    const counts = { yes: 0, no: 0, unknown: 0 };
    const used = new Set();
    for (let i = 1; i <= total; i++) {
      const { answer, evidence } = answers["q" + i] || {};
      if (typeof answer !== "string" || !Object.hasOwn(counts, answer) || !Array.isArray(evidence) ||
          (!evidence.length && answer !== "unknown") || evidence.length > 32 || new Set(evidence).size !== evidence.length) return;
      counts[answer]++;
      for (const id of evidence) used.add(id);
    }
    // A manual decision may cite additional report fragments beyond the answers.
    const cited = item.evidence.filter(id => used.has(id));
    if (cited.length !== used.size || (item.verdict === "covered" && cited.length !== item.evidence.length) ||
        !Array.isArray(event.evidence) || event.evidence.length !== cited.length || cited.some((id, i) => event.evidence[i] !== id)) return;
    const kinds = Object.keys(counts).filter(key => counts[key]);
    if (!event.votes || Object.keys(event.votes).length !== kinds.length ||
        kinds.some(key => event.votes[key] !== counts[key])) return;
    if (counts.no ? item.assessment !== "contradicted" : counts.unknown && item.assessment !== "insufficient") return;

    const details = element("details", undefined, "recommendation");
    details.append(element("summary", "Как проверяли пункт"),
      element("p", `Вопросов - ${total}. Ответов «да» - ${counts.yes}, «нет» - ${counts.no}, «неизвестно» - ${counts.unknown}.`,
        "recommendation"));
    if (counts.yes === total && item.verdict === "manual") {
      details.append(element("p", "Положительных ответов недостаточно. Итог проверки - нужна ручная сверка.", "review-check"));
    }
    return details;
  }

  function showMatch({ item, source, evidence, issue, review }, rules, findings, execution) {
    const article = element("article");
    const heading = review?.title || review?.label;
    const title = element("h3", heading || (item.verdict === "covered" ? "Подтверждено моделью" : "Справочный фрагмент"));
    if (!issue && item.verdict === "covered") title.className = "review-supported";
    else if (issue || item.verdict !== "context") title.className = "review-check";
    article.append(title);
    const reason = typeof item.explanation === "string" ? item.explanation.trim() : "";
    // Render as text. A pair of inequality signs by itself is not markup.
    const markup = /<\/[a-z][\w:-]*\s*>|<[a-z][\w:-]*\s+[\w:-]+\s*=[^<>]*>/i.test(reason);
    const explanation = issue || (reason && !markup ? reason : review?.hint);
    if (explanation) article.append(element("p", keepAmountsTogether(explanation)));
    const note = !issue && ruleNote(item, rules, findings);
    if (note) article.append(element("p", note, "recommendation review-check"));
    const how = !issue && checklistDetails(item, execution);
    if (how) article.append(how);
    article.append(element("h4", "Исходный фрагмент"));
    article.append(source ? matchFragment(source, item.source_quote) : element("p", "Исходный фрагмент недоступен.", "hint"));
    const report = element("section", undefined, "review-evidence");
    report.append(element("h4", "В отчёте"));
    for (const { ref, quote } of evidence.values()) report.append(matchFragment(ref, quote));
    if (item.scope?.document === "report") report.append(sourceLinks([], item.scope));
    else if (!evidence.size) report.append(element("p", "Нет доступной ссылки на фрагмент отчёта.", "hint"));
    article.append(report);
    return article;
  }

  function previewMatch() {
    const report = semantic.querySelector(".review-evidence .review-fragment a");
    select(report || firstSource(semantic));
  }

  semantic.addEventListener("toggle", () => {
    if (semantic.open) previewMatch();
    else if (semantic.contains(current())) select(firstSource($("#findings")) || firstSource(gaps));
  });

  function renderComparisons({ rules, decisions, matchIssue, unchecked }, { execution, findings }, archive) {
    const cycle = Object.hasOwn(execution, "report_coverage") || decisions.some(item =>
      ["assessment", "source_quote", "evidence_quotes"].some(key => Object.hasOwn(item, key)));
    const report = documents.get("report");
    const reportParts = new Set(report?.content);
    const matches = decisions.map(item => inspectMatch(item, cycle, reportParts, matchIssue(item)));
    renderRuleComparisons(rules);
    comparisonTitle.textContent = archive ? "Сопоставление документов"
      : execution.source === "qwen" ? "Сопоставления по правилам" : standardTitle;
    comparisonTitle.parentElement.hidden = execution.source === "qwen" && !rules.length;
    semantic.open = false;
    semantic.hidden = !matches.length;
    semantic.replaceChildren();
    if (!matches.length) return;

    const complete = execution.status === "complete" && !unchecked.length &&
      report?.fragments === reportParts.size && !report.unverified_raster_pages?.length;
    for (const match of matches) match.review = reviewType(match, complete, reportParts.size, execution);
    const groups = Object.values(reviewTypes)
      .map(type => matches.filter(match => match.review === type))
      .filter(group => group.length);
    const checks = groups.flat();
    const initial = checks[0] || matches.find(({ item }) => item.verdict === "covered") || matches[0];
    const summary = element("summary", "Как Qwen сопоставила требования");
    const totals = element("span", " Сопоставлений - " + matches.length, "hint");
    if (checks.length) totals.append(element("span", " · на сверку - " + checks.length, "review-check"));
    summary.append(totals);
    if (checks.length && checks[0].review !== reviewTypes.other) {
      summary.append(element("span", checks[0].review.label + " - " + groups[0].length, "review-first"));
    }
    const detail = element("div");
    detail.setAttribute("aria-live", "polite");
    semantic.append(summary);
    let chooser;
    let position;
    function show(match) {
      if (chooser) chooser.selectedIndex = matches.indexOf(match);
      if (position) {
        const index = checks.indexOf(match);
        const count = index < 0 ? checks.length : (index + 1) + " из " + checks.length;
        position.replaceChildren(index < 0 ? "Всего на сверку " : "На сверку ", element("strong", count));
      }
      detail.replaceChildren(showMatch(match, rules, findings, execution));
      if (semantic.open) previewMatch();
    }
    if (matches.length > 1) {
      chooser = element("select");
      chooser.setAttribute("aria-label", "Выберите сопоставление Qwen");
      matches.forEach((match, index) => {
        const { item, source } = match;
        const text = source?.part.text?.trim() || source?.part.location || "Источник недоступен";
        const label = text.length > 72 ? text.slice(0, 72) + "…" : text;
        const location = source ? " · " + source.doc.role + ", " + source.part.location : "";
        const status = match.review?.label || (item.verdict === "covered" ? "Qwen подтверждает" : "Справка");
        chooser.append(element("option", (index + 1) + ". " + status + " · " + label + location));
      });
      chooser.addEventListener("change", () => show(matches[chooser.selectedIndex]));
      if (groups.length > 1 && checks.length > 2) {
        const jumps = element("div", undefined, "review-groups");
        jumps.setAttribute("role", "group");
        jumps.setAttribute("aria-label", "Перейти к первому пункту группы");
        for (const group of groups) {
          const first = group[0];
          const jump = button(first.review.label + " ", "plain");
          jump.append(element("strong", group.length));
          jump.addEventListener("click", () => show(first));
          jumps.append(jump);
        }
        semantic.append(jumps);
      }
      semantic.append(chooser);
    }
    if (checks.length > 1) {
      const nav = element("div", undefined, "review-nav");
      position = element("span");
      position.setAttribute("role", "status");
      nav.append(position);
      for (const [label, delta] of [["Предыдущий", -1], ["Следующий", 1]]) {
        const control = button(label, "secondary compact");
        control.setAttribute("aria-label", label + " пункт на сверку");
        control.addEventListener("click", () => {
          const index = checks.indexOf(matches[chooser.selectedIndex]);
          // From a reference or supported item, enter at the first or last check.
          const next = index < 0 ? (delta > 0 ? 0 : -1) : (index + delta) % checks.length;
          show(checks.at(next));
        });
        nav.append(control);
      }
      semantic.append(nav);
    }
    semantic.append(detail);
    show(initial);
  }

  function counter(label, count, target, unit) {
    const node = count ? button(undefined, "review-count") : element("span", undefined, "review-count");
    const caption = element("span", label);
    caption.append(element("small", unit));
    node.append(element("strong", count), caption);
    if (count) node.setAttribute("aria-controls", target.id);
    return node;
  }

  function gapCaption(data, review) {
    const rules = data.unreviewed?.length;
    const qwen = review.pending.length || review.unchecked.length;
    if (rules && qwen) return "Правила и Qwen";
    if (rules) return "Не сверили правила";
    if (qwen) return "Не сверила Qwen";
    return "Фрагменты документов";
  }

  function splitUnreviewed(data, review) {
    const panel = $("#unreviewed");
    const links = new Map([...panel.querySelectorAll("a")].map(link => [sourceId(link), link]));
    const groups = [];
    for (const [title, ids] of [
      ["Не сверили правила", data.unreviewed],
      ["Не обработала Qwen", review.pending],
      ["Qwen не завершила сверку фрагментов отчёта", review.unchecked],
    ]) {
      const list = element("div", undefined, "source-links");
      for (const id of new Set(ids)) {
        const ref = fragments.get(id);
        if (!ref) continue;
        // Reuse render()'s links. Only a fragment in both groups needs a second link.
        list.append(links.get(id) || evidenceLink(ref));
        links.delete(id);
      }
      if (!list.childElementCount) continue;
      const group = element("section", undefined, "detail-item");
      group.append(element("h3", title), list);
      groups.push(group);
    }
    panel.replaceChildren(element("p",
      "Правила могут пропустить фрагмент, который сопоставила Qwen, и наоборот. В счётчике каждый фрагмент учтён один раз. Сверьте текст с оригиналами.",
      "hint"), ...groups);
  }

  counts.addEventListener("click", event => {
    const node = event.target.closest("button");
    if (!node) return;
    const target = document.getElementById(node.getAttribute("aria-controls"));
    if (target === gaps) gaps.open = true;
    const link = firstSource(target);
    if (link) select(link);
    const focus = target === gaps ? gaps.querySelector("summary") : target;
    focus.focus({ preventScroll: true });
    target.scrollIntoView({ block: "start" });
  });

  function prepareCard(card, findings, observations = []) {
    const links = [...card.querySelectorAll(".source-links a")];
    const calculation = card.querySelector(".calculation");
    if (calculation && !calculation.classList.contains("review-amount")) {
      const item = findings.find(item => item.calculation && item.code === card.dataset.code &&
        item.sources.every((id, i) => links[i] && sourceId(links[i]) === id));
      const claim = item?.calculation.sources.at(-1);
      links.find(link => sourceId(link) === claim)?.setAttribute("data-review-primary", "");
      const unit = /руб\.|₽/.test(item?.explanation) ? "\u00a0₽" : "";
      const formula = calculation.querySelector(".calculation-expression");
      const [expression, value] = formula.textContent.split(" = ");
      formula.replaceChildren(value ? expression + " = " : "Ожидается ", element("strong", (value || expression) + unit));
      for (const span of calculation.querySelectorAll(".calculation-values span")) {
        const split = span.textContent.indexOf(" ") + 1;
        span.replaceChildren(span.textContent.slice(0, split), element("strong", span.textContent.slice(split) + unit));
      }
      calculation.classList.add("review-amount");
    }
    if (card.dataset.code === "photo_date") {
      links.find(link => fragments.get(sourceId(link))?.part.ocr)?.setAttribute("data-review-primary", "");
    }
    const observation = observations.find(item => item.code === card.dataset.code &&
      links.some(link => sourceId(link) === item.caption_source));
    const labels = new Map();
    if (observation) {
      card.querySelector(".finding-head h2").textContent = "Что входит в последнюю сумму?";
      const last = observation.sources.at(-1);
      observation.operands.forEach((value, i) => {
        labels.set(observation.sources[i], `Позиция ${i + 1} (${formattedNumber(value)} ₽)`);
      });
      labels.set(last, `Последняя сумма (${formattedNumber(observation.last_amount)} ₽)`);
      labels.set(observation.caption_source, "Подпись");
      links.find(link => sourceId(link) === last)?.setAttribute("data-review-primary", "");
    }
    // A filename can be shared by several document roles.
    let group;
    let previousId;
    let previousSheet;
    for (const link of links) {
      const id = sourceId(link);
      const ref = fragments.get(id);
      if (!ref || link.hasAttribute("aria-label")) continue;
      const sheet = cellAddress(ref.part.cells?.[0] || ref.part)?.[1];
      if (ref.doc.id !== previousId || sheet !== previousSheet) {
        const name = sourceName(ref.doc);
        group = element("div", undefined, "review-references");
        group.append(element("span", name + (sheet ? ", " + sheet : ""), "review-file"));
        link.before(group);
        previousId = ref.doc.id;
        previousSheet = sheet;
      }
      const prefix = labels.has(id) ? labels.get(id) + ", " : "";
      link.setAttribute("aria-label", prefix + link.textContent);
      const location = sheet && ref.part.location.startsWith(sheet + ", ")
        ? ref.part.location.slice(sheet.length + 2) : ref.part.location;
      link.textContent = prefix + location;
      group.append(link);
    }
  }

  window.renderReview = (job, review = reviewData(job)) => {
    const { coverage: data, findings } = job.result;
    const archive = packages.archive.every(role => documents.has(role));
    if (job.status !== "partial" && !review.issue) {
      $("#result-title").textContent = archive ? "Сверка договора и отчётов" : "Результаты проверки";
    }
    partial.hidden = !archive && job.status !== "partial" && !review.issue;
    renderComparisons(review, job.result, archive);
    renderSearch(job.result.retrieval);
    const [differences, manual] = $("#findings").children;
    const empty = differences.querySelector(".clear-result");
    if (empty && job.result.sum_observations?.length) {
      empty.textContent = "Нужно уточнить, какие позиции входят в сумму.";
    }
    differences.id = "review-differences";
    manual.id = "review-manual";
    for (const group of [differences, manual]) {
      group.tabIndex = -1;
      group.setAttribute("aria-label", group.firstChild.textContent);
    }
    if (data.semantic || review.unchecked.length) splitUnreviewed(data, review);
    counts.replaceChildren(
      counter("Расхождения", differences.querySelectorAll(".finding").length, differences, "Замечания аудитора"),
      counter("Ручная сверка", manual.querySelectorAll(".finding").length, manual, "Замечания"),
      counter("Неполная сверка", review.unreviewed.size, gaps, gapCaption(data, review)),
    );
    coverage.textContent = Number.isInteger(data.reviewed) && Number.isInteger(data.required)
      ? "По правилам сверено фрагментов - " + data.reviewed + " из " + data.required + "." : "";
    if (archive) {
      const note = $("#partial-note");
      note.hidden = false;
      if (data.required === 0) coverage.textContent = "Нет фрагментов для оценки покрытия.";
      note.replaceChildren(element("strong", "Ограниченная сверка архива. "),
        [coverage.textContent, "Заявка, ТЗ и калькуляция в эту проверку не входят.",
          job.result.execution.reason].filter(Boolean).join(" "));
    }
    for (const section of materials.querySelectorAll("details")) section.open = false;
    for (const card of results.querySelectorAll(".finding")) {
      prepareCard(card, findings, job.result.sum_observations);
    }
    const first = firstSource($("#findings"));
    gaps.open = !first && !gaps.hidden;
    select(first || firstSource(gaps));
  };
})();
