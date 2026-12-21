"use strict";

const $ = (selector) => document.querySelector(selector);
const upload = $("#upload");
const example = $("#example");
const dateExample = $("#date-example");
const statusPanel = $("#status");
const retry = $("#retry");
const dialog = $("#source");
const setup = $("#setup");
const results = $("#results");
const switchView = $("#switch-view");
const linkNotice = $("#link-notice");
const fragments = new Map();
const documents = new Map();
let jobId = null;
let failedJob = false;
let busy = false;

const labels = {
  amount: "Расхождение суммы",
  missing: "Отсутствует подтверждение",
  conflict: "Противоречие",
  duplicate: "Дублирование",
  manual: "Нужна ручная проверка",
  covered: "Подтверждено",
  context: "Справочный текст",
};
const levels = { low: "низкая", medium: "средняя", high: "высокая" };
const operations = {
  product: "Пересчёт произведения",
  sum: "Пересчёт суммы",
  equal: "Сверка значений",
};
const ocrLabels = {
  local_http: "Локальный HTTP OCR",
  tesseract: "Tesseract rus/eng",
  tesseract_fallback: "Tesseract rus/eng · резерв после HTTP OCR",
};

function element(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
}

async function request(path, options) {
  const response = await fetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(payload.error || "Локальный сервер не ответил.");
    error.status = response.status;
    throw error;
  }
  return payload;
}

function updateJobUrl(id) {
  const url = new URL(window.location.href);
  if (id) url.searchParams.set("job", id);
  else url.searchParams.delete("job");
  history.replaceState(null, "", url);
}

function controls(value) {
  busy = value;
  for (const control of document.querySelectorAll("form input, form button, #retry")) {
    if (!dialog.contains(control)) control.disabled = value;
  }
}

function status(phase, detail, state) {
  statusPanel.hidden = false;
  statusPanel.dataset.state = state;
  $("#status-text").textContent = phase;
  $("#status-detail").textContent = detail;
  retry.hidden = state !== "failed" || !jobId;
  retry.textContent = failedJob ? "Повторить проверку" : "Проверить статус";
}

function jobPath() {
  return `/api/jobs/${encodeURIComponent(jobId)}`;
}

function expireLink() {
  jobId = null;
  failedJob = false;
  updateJobUrl(null);
  statusPanel.hidden = true;
  linkNotice.textContent = "Проверка по этой ссылке недоступна.";
  linkNotice.hidden = false;
}

function showResult(visible) {
  setup.hidden = visible;
  results.hidden = !visible;
  switchView.hidden = false;
  switchView.textContent = visible ? "Новая проверка" : "К результату";
  $(visible ? "#result-title" : "#setup-title").focus();
  window.scrollTo(0, 0);
}

async function poll(job) {
  let interruptions = 0;
  while (job.status === "queued" || job.status === "running") {
    const { step, max_steps: limit, tool_calls: calls } = job.progress;
    status(job.phase, step ? `Шаг ${step} из ${limit} · вызовов инструментов: ${calls}` : "", job.status);
    await new Promise((resolve) => setTimeout(resolve, 1300));
    try {
      job = await request(jobPath());
      interruptions = 0;
    } catch (error) {
      if (error.status === 404 || ++interruptions >= 3) throw error;
    }
  }
  failedJob = job.status === "failed";
  if (failedJob) {
    status(job.phase, job.error, job.status);
    $("#status-text").focus();
    return;
  }
  if (job.status !== "done") throw new Error("Сервер вернул неизвестный статус.");
  render(job);
  statusPanel.hidden = true;
}

async function track(start) {
  controls(true);
  try {
    await poll(await start());
  } catch (error) {
    if (error.status === 404 && jobId) {
      expireLink();
    } else {
      status("Проверка прервалась", error.message, "failed");
      $("#status-text").focus();
    }
  } finally {
    controls(false);
  }
}

function start(form) {
  if (busy) return;
  const body = new FormData(form);
  if (form === upload && !body.has("mode")) body.set("mode", "rules");
  jobId = null;
  updateJobUrl(null);
  failedJob = false;
  linkNotice.hidden = true;
  results.hidden = true;
  switchView.hidden = true;
  status("Запуск проверки", "", "queued");
  $("#status-text").focus();
  track(async () => {
    const job = await request("/api/jobs", { method: "POST", body });
    jobId = job.id;
    updateJobUrl(jobId);
    return job;
  });
}

upload.addEventListener("submit", (event) => {
  event.preventDefault();
  start(upload);
});
example.addEventListener("submit", (event) => {
  event.preventDefault();
  start(example);
});
dateExample.addEventListener("submit", (event) => {
  event.preventDefault();
  start(dateExample);
});
function showFile(input) {
  const name = input.files[0]?.name;
  const file = input.closest("label");
  file.classList.toggle("has-file", Boolean(name));
  const filename = file.querySelector(".file-name");
  filename.textContent = name || "";
  filename.title = name || "";
  filename.hidden = !name;
  file.querySelector(".file-action").textContent = name ? "Заменить" : "Выбрать";
}

const primaryInputs = [...upload.querySelectorAll('input[type="file"]:not([required])')];
function updateFileCounts() {
  const count = upload.querySelectorAll('input[type="file"][required]:valid').length;
  const primaryCount = primaryInputs.filter((input) => input.files.length).length;
  $("#upload-count").textContent = `Выбрано ${count} из 4`;
  $("#primary-count").textContent = primaryCount ? `выбрано ${primaryCount} из 4` : "необязательно";
  $("#clear-primary").hidden = primaryCount === 0;
}

upload.addEventListener("change", (event) => {
  if (event.target.type === "checkbox" && event.target.checked) {
    const other = event.target.name === "mode" ? "ocr" : "mode";
    upload.elements[other].checked = false;
  }
  if (event.target.type !== "file") return;
  showFile(event.target);
  updateFileCounts();
});
$("#clear-primary").addEventListener("click", () => {
  for (const input of primaryInputs) {
    input.value = "";
    showFile(input);
  }
  updateFileCounts();
});
request("/api/options").then(({ qwen, local_ocr, demo }) => {
  $("#advanced").hidden = !qwen && !local_ocr;
  $("#use-qwen").hidden = !qwen;
  $("#use-local-ocr").hidden = !local_ocr;
  const dateOptions = [...dateExample.querySelectorAll("input")];
  for (const option of dateOptions) option.closest("label").hidden = !demo.includes(option.value);
  const firstExample = dateOptions.find((option) => demo.includes(option.value));
  if (firstExample) {
    firstExample.checked = true;
    $("#date-examples").hidden = false;
  }
}).catch(() => {});
switchView.addEventListener("click", () => showResult(results.hidden));
retry.addEventListener("click", () => {
  if (!busy && jobId) {
    track(() => failedJob ? request(`${jobPath()}/retry`, { method: "POST" }) : request(jobPath()));
  }
});

function formattedNumber(value) {
  const [whole, fraction] = String(value).split(".");
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, "\u202f").replace("-", "−") +
    (fraction ? `,${fraction}` : "");
}

function calculation(record) {
  const separator = record.operation === "product" ? " × " : " + ";
  const expression = record.operands.map(formattedNumber).join(separator);
  const computed = formattedNumber(record.computed);
  const claimed = formattedNumber(record.claimed);
  const delta = formattedNumber(record.delta);
  const sign = String(record.delta).startsWith("-") || record.matches ? "" : "+";
  const formula = record.operation === "equal" ? computed : `${expression} = ${computed}`;
  const block = element("div", undefined, "calculation");
  const values = element("p", undefined, "calculation-values");
  values.append(element("span", `Заявлено ${claimed}`), element("span", `Разница ${sign}${delta}`));
  block.append(element("p", formula, "calculation-expression"), values);
  return block;
}

function calculationTitle(record) {
  const operation = operations[record.operation];
  const target = fragments.get(record.sources.at(-1));
  return target ? `${operation} · ${target.doc.name}, ${target.part.location}` : operation;
}

function evidenceLink(ref) {
  const link = element("a");
  if (ref.part) {
    link.textContent = `${ref.doc.name} · ${ref.part.location}`;
  } else {
    link.textContent = ref.label || ref.doc.name;
  }
  link.href = `#source-${encodeURIComponent(ref.part?.id || ref.doc.id)}`;
  link.addEventListener("click", (event) => {
    event.preventDefault();
    openSource(ref);
  });
  return link;
}

function sourceLinks(ids, scope) {
  const list = element("div", undefined, "source-links");
  for (const id of new Set(ids)) {
    const ref = fragments.get(id);
    if (ref) list.append(evidenceLink(ref));
  }
  if (scope && documents.has(scope.document)) {
    const range = scope.pages === 1 ? "страница 1" : `страницы 1–${scope.pages}`;
    list.append(evidenceLink({
      doc: documents.get(scope.document),
      label: `Область просмотра · отчёт, ${range}, фрагментов: ${scope.fragments}`,
    }));
  }
  return list;
}

function openSource({ doc, part }) {
  const ocrSource = ocrLabels[doc.ocr_sources?.[part?.page]];
  $("#source-title").textContent = doc.name;
  $("#source-location").textContent = part
    ? `${part.location}${part.ocr ? ` · OCR: ${ocrSource || "Tesseract rus/eng"}` : ""}`
    : `${doc.role} · фрагментов: ${doc.fragments}${doc.pages ? ` · страниц: ${doc.pages}` : ""}`;
  $("#download").href = `${jobPath()}/documents/${doc.id}`;
  const content = $("#source-body");
  content.replaceChildren();
  const shown = part ? [part] : doc.content;
  const scans = new Set();
  for (const item of shown) {
    if (!part) content.append(element("p", item.location, "hint"));
    if (item.text) content.append(element("blockquote", item.text, "quote"));
    for (const cell of item.cells || []) {
      content.append(element("p", `${cell.location} · ${cell.text}`, "hint"));
    }
    if (doc.ocr_pages.includes(item.page)) scans.add(item.page);
  }
  for (const page of scans) {
    const details = element("details", undefined, "panel");
    const engine = ocrLabels[doc.ocr_sources?.[page]];
    const unreadable = doc.unverified_raster_pages?.includes(page);
    details.append(element("summary", `Скан страницы ${page}${engine ? ` · ${engine}` : ""}` +
      (unreadable ? " · нужна ручная сверка" : "")));
    const image = element("img", undefined, "scan");
    image.alt = `Скан: ${doc.name}, страница ${page}`;
    const scanUrl = `${jobPath()}/scan/${doc.id}/${page}`;
    details.addEventListener("toggle", () => {
      if (details.open && !image.hasAttribute("src")) image.src = scanUrl;
    });
    details.append(image);
    content.append(details);
  }
  if (!dialog.open) dialog.showModal();
  content.scrollTop = 0;
}

function finding(item) {
  const block = element("article", undefined, "panel finding");
  if (item.code) block.dataset.code = item.code;
  const head = element("header", undefined, "finding-head");
  const tags = element("div", undefined, "tags");
  const severity = element("span", `Серьёзность · ${levels[item.severity]}`, "tag");
  severity.dataset.level = item.severity;
  tags.append(severity, element("span", `Уверенность · ${levels[item.confidence]}`, "tag"));
  head.append(element("h2", labels[item.type]), tags);
  const explanation = !item.code && item.calculation ? calculationTitle(item.calculation) : item.explanation;
  block.append(head, element("p", explanation));
  if (item.calculation) block.append(calculation(item.calculation));
  const recommendation = element("p", undefined, "recommendation");
  recommendation.append(element("strong", "Рекомендация. "), item.recommendation);
  block.append(recommendation, sourceLinks(item.sources, item.scope));
  return block;
}

function findingsGroup(title, items, empty) {
  const section = element("section", undefined, "finding-group");
  section.append(element("h2", title, "finding-group-title"));
  section.append(...(items.length ? items.map(finding) : [element("p", empty, "panel clear-result")]));
  return section;
}

function render(job) {
  const { findings, coverage, execution, comparisons, calculations } = job.result;
  fragments.clear();
  documents.clear();
  for (const doc of job.documents) {
    documents.set(doc.id, doc);
    for (const part of doc.content) {
      for (const fragment of [part, ...(part.cells || [])]) {
        fragments.set(fragment.id, { doc, part: fragment });
      }
    }
  }
  const isReference = execution.source === "reference";
  const isRules = execution.source === "rules";
  const isQwen = execution.source === "qwen";
  $("#result-source").textContent = isReference ? "Локальные правила синтетического примера (без Qwen)"
    : isRules ? "Локальная проверка по правилам · CPU"
      : `Аудит с Qwen (${execution.model})`;
  $("#execution").textContent = isQwen
    ? `Шагов: ${execution.steps} · вызовов инструментов: ${execution.tool_calls}`
    : "Проверяются явные поля. Откройте источники и сверьте исходные документы по пунктам ручной проверки. Оценка выполненных работ и юридическая экспертиза требуют отдельной проверки.";
  $("#execution").hidden = isReference;
  const forms = { one: "замечание", few: "замечания", many: "замечаний" };
  const count = findings.length;
  const word = forms[new Intl.PluralRules("ru").select(count)] || forms.many;
  const findingsSummary = count ? `${count} ${word} · ` : "";
  const sorted = [...findings].sort((a, b) => ["high", "medium", "low"].indexOf(a.severity) -
    ["high", "medium", "low"].indexOf(b.severity));
  const manual = sorted.filter((item) => item.type === "manual");
  const confirmed = sorted.filter((item) => item.type !== "manual");
  $("#result-summary").textContent = isRules
    ? `Подтверждённые расхождения: ${confirmed.length} · На ручную сверку: ${manual.length}`
    : `${findingsSummary}Проверено фрагментов плана и сметы: ${coverage.reviewed} из ${coverage.required}`;
  $("#findings").replaceChildren(
    findingsGroup("Расхождения", confirmed, "По выполненным проверкам расхождений не найдено."),
    ...(isRules || manual.length
      ? [findingsGroup("Ручная сверка", manual, "Отдельных пунктов на ручную сверку нет.")]
      : []),
  );
  $("#comparisons").replaceChildren(...(comparisons.length ? comparisons.map((item) => {
    const row = element("div", undefined, "detail-item");
    row.append(element("h3", labels[item.verdict]), element("p", item.explanation),
      sourceLinks([item.source, ...item.evidence]));
    return row;
  }) : [element("p", "Сопоставлений для этого комплекта нет.", "detail-item")]));
  $("#calculations").replaceChildren(...(calculations.length ? calculations.map((item) => {
    const row = element("div", undefined, "detail-item");
    row.append(element("h3", calculationTitle(item)), calculation(item), sourceLinks(item.sources));
    return row;
  }) : [element("p", "Доступных для пересчёта сумм не найдено.", "detail-item")]));
  $("#documents").replaceChildren(...job.documents.map((doc) => {
    const row = element("div", undefined, "detail-item");
    row.append(evidenceLink({ doc }), element("p", `${doc.role} · фрагментов: ${doc.fragments}` +
      (doc.ocr_pages.length ? ` · OCR: стр. ${doc.ocr_pages.join(", ")}` : ""), "hint"));
    return row;
  }));
  const unreviewed = coverage.unreviewed || [];
  $("#unreviewed-section").hidden = !unreviewed.length;
  $("#unreviewed").replaceChildren(
    element("p", "Эти фрагменты заявки, ТЗ или калькуляции не участвовали в завершённых формальных сверках.", "hint"),
    sourceLinks(unreviewed),
  );
  showResult(true);
}

const originalUrl = new URL(window.location.href);
if (originalUrl.searchParams.has("job")) {
  const existingJob = originalUrl.searchParams.get("job");
  if (/^[0-9a-f]{32}$/.test(existingJob)) {
    jobId = existingJob;
    status("Загрузка проверки", "", "queued");
    track(() => request(jobPath()));
  } else {
    expireLink();
  }
}
