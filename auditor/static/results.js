"use strict";

(() => {
  const desktop = matchMedia("(min-width: 901px)");
  const list = element("div", undefined, "review-list");
  const materials = results.querySelector(".details-panel");
  const gaps = $("#unreviewed-section");
  const counts = element("div", undefined, "review-counts");
  const execution = element("details");
  const coverage = element("p", undefined, "hint");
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
  list.append($("#findings"), gaps, materials, footer);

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
    return cell.location.match(/^(.*), ([A-Z]+)([1-9]\d*)$/);
  }

  function cellValue(cell) {
    return cell.number === cell.text ? formattedNumber(cell.number) : cell.text;
  }

  function rowFields(row, part) {
    const fields = element("dl", undefined, "review-row");
    fields.setAttribute("aria-label", row.location);
    for (const cell of row.cells) {
      const position = cellAddress(cell);
      const name = element("dt", position ? position[2] + position[3] : cell.location);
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

  window.renderSourceCell = (content, doc, part) => {
    const address = part && cellAddress(part);
    if (!address) return;
    const index = doc.content.findIndex(row => row.cells?.includes(part));
    if (index < 0) return;

    // The workbook supplies addresses and values, but no verified column headings.
    const row = doc.content[index];
    content.replaceChildren(element("h3", row.location, "review-row-title"), rowFields(row, part));
    const previous = doc.content[index - 1];
    if (previous?.cells?.length && cellAddress(previous.cells[0])?.[1] === address[1]) {
      content.append(element("h3", previous.location, "review-row-title"), rowFields(previous));
    }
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

  function context(doc, part) {
    const index = doc.content.findIndex(row => row === part || row.cells?.includes(part));
    const row = doc.content[index];
    if (row?.cells?.length && cellAddress(row.cells[0])) {
      return sheetContext(doc.content, index, part);
    }
    const paragraphs = element("div", undefined, "review-text");
    const nearby = row ? doc.content.slice(Math.max(0, index - 1), index + 2) : [part];
    for (const item of nearby) {
      const hit = item === part;
      const block = element("div");
      block.append(element("p", item.location, "hint"),
        element(hit ? "mark" : "p", item.text, hit ? "review-hit" : ""));
      paragraphs.append(block);
    }
    return paragraphs;
  }

  function current() {
    return results.querySelector('.source-links a[aria-current="true"]');
  }

  function select(link) {
    current()?.removeAttribute("aria-current");
    const ref = link && fragments.get(sourceId(link));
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
    body.replaceChildren(context(doc, part));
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
    openSource(fragments.get(sourceId(current())));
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

  function counter(label, count, target, unit) {
    const node = count ? button(undefined, "review-count") : element("span", undefined, "review-count");
    const caption = element("span", label);
    caption.append(element("small", unit));
    node.append(element("strong", count), caption);
    if (count) node.setAttribute("aria-controls", target.id);
    return node;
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

  function prepareCard(card, findings) {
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
    // A filename can be shared by several document roles.
    let group;
    let previousId;
    let previousSheet;
    for (const link of links) {
      const ref = fragments.get(sourceId(link));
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
      link.setAttribute("aria-label", link.textContent);
      link.textContent = sheet && ref.part.location.startsWith(sheet + ", ")
        ? ref.part.location.slice(sheet.length + 2) : ref.part.location;
      group.append(link);
    }
  }

  window.renderReview = job => {
    const { coverage: data, findings } = job.result;
    if (job.status !== "partial") $("#result-title").textContent = "Результаты проверки";
    partial.hidden = job.status !== "partial";
    const [differences, manual] = $("#findings").children;
    differences.id = "review-differences";
    manual.id = "review-manual";
    for (const group of [differences, manual]) {
      group.tabIndex = -1;
      group.setAttribute("aria-label", group.firstChild.textContent);
    }
    const incomplete = new Set([...(data.unreviewed || []), ...(data.semantic?.unreviewed || [])]);
    counts.replaceChildren(
      counter("Расхождения", differences.querySelectorAll(".finding").length, differences, "Замечания аудитора"),
      counter("Ручная сверка", manual.querySelectorAll(".finding").length, manual, "Сверьте с оригиналом"),
      counter("Неполная сверка", incomplete.size, gaps, "Фрагменты документов"),
    );
    coverage.textContent = Number.isInteger(data.reviewed) && Number.isInteger(data.required)
      ? "По правилам сверено фрагментов - " + data.reviewed + " из " + data.required + "." : "";
    for (const section of materials.querySelectorAll("details")) section.open = false;
    for (const card of results.querySelectorAll(".finding")) prepareCard(card, findings);
    const first = firstSource($("#findings"));
    gaps.open = !first && !gaps.hidden;
    select(first || firstSource(gaps));
  };
})();
