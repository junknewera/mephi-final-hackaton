"use strict";

const $ = (selector) => document.querySelector(selector);
const upload = $("#upload");
const example = $("#example");
const statusPanel = $("#status");
const retry = $("#retry");
const dialog = $("#source");
const setup = $("#setup");
const results = $("#results");
const switchView = $("#switch-view");
const linkNotice = $("#link-notice");
const historyPanel = $("#history");
const historyList = $("#history-list");
const showHistory = $("#show-history");
const historyKey = "audit-tab-jobs";
const jobPattern = /^[0-9a-f]{32}$/;
const fragments = new Map();
const documents = new Map();
const tabJobs = readTabJobs();
let jobId = null;
let jobMode = null;
let failedJob = false;
let busy = false;

const labels = {
  amount: "Суммы не совпадают",
  missing: "Нет подтверждения",
  conflict: "Данные противоречат друг другу",
  duplicate: "Повторная запись",
  manual: "Сверьте с оригиналом",
  covered: "Есть подтверждение",
  context: "Справочный текст",
};
const levels = { low: "низкая", medium: "средняя", high: "высокая" };
const operations = {
  product: "Умножение",
  sum: "Сложение",
  equal: "Сверка значений",
};
const ocrLabels = {
  local_http: "Локальный сервис OCR по HTTP",
  tesseract: "Tesseract (русский и английский)",
  tesseract_fallback: "Tesseract (русский и английский) после локального сервиса OCR",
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
  for (const control of document.querySelectorAll("form input, form button, form select, #retry, #partial-retry, #release-result, #history-list button, #switch-view, #show-history")) {
    if (!dialog.contains(control)) control.disabled = value;
  }
  if (!value) updateSelection();
  else updateMode();
}

function readTabJobs() {
  try {
    const records = JSON.parse(sessionStorage.getItem(historyKey) || "[]");
    return new Map(records.filter(([id, time]) =>
      typeof id === "string" && jobPattern.test(id) && Number.isFinite(time)));
  } catch {
    return new Map();
  }
}

function updateHistory() {
  try {
    sessionStorage.setItem(historyKey, JSON.stringify([...tabJobs]));
  } catch {
    // The in-memory list also works when session storage is disabled.
  }
  historyPanel.hidden = !tabJobs.size;
  showHistory.hidden = !tabJobs.size || statusPanel.dataset.state !== "limited";
  $("#history-count").textContent = String(tabJobs.size);
  historyList.replaceChildren(...[...tabJobs].reverse().map(([id, created]) => {
    const row = element("li");
    const time = new Intl.DateTimeFormat("ru", {
      day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit",
    }).format(created);
    const open = element("button", time, "history-open");
    open.type = "button";
    open.setAttribute("aria-label", `Открыть проверку от ${time}`);
    open.addEventListener("click", () => openJob(id));
    const release = element("button", "Удалить проверку", "secondary compact");
    release.type = "button";
    release.setAttribute("aria-label", `Удалить проверку от ${time}`);
    release.addEventListener("click", () => releaseJob(id, historyPanel));
    open.disabled = release.disabled = busy;
    row.append(open, release);
    return row;
  }));
}

function notice(text) {
  linkNotice.textContent = text;
  linkNotice.hidden = false;
}

function status(phase, detail, state) {
  statusPanel.hidden = false;
  statusPanel.dataset.state = state;
  setup.classList.toggle("checking", state === "queued" || state === "running");
  $("#status-text").textContent = phase;
  retry.hidden = state !== "failed" || !jobId;
  $("#status-detail").textContent = !retry.hidden && failedJob
    ? detail + " При повторе сохранятся прежние настройки. Настройки формы действуют только для новой проверки."
    : detail;
  retry.textContent = failedJob ? "Повторить проверку" : "Проверить статус";
  showHistory.hidden = state !== "limited" || !tabJobs.size;
}

function jobPath() {
  return `/api/jobs/${encodeURIComponent(jobId)}`;
}

function expireLink() {
  if (tabJobs.delete(jobId)) updateHistory();
  jobId = null;
  jobMode = null;
  failedJob = false;
  updateJobUrl(null);
  statusPanel.hidden = true;
  setup.classList.remove("checking");
  notice("Ссылка на проверку больше не работает.");
}

function showResult(visible) {
  setup.hidden = visible;
  results.hidden = !visible;
  switchView.hidden = false;
  switchView.textContent = visible ? "Новая проверка" : "Вернуться к результату";
  setup.classList.remove("checking");
  updateMode();
  $(visible ? "#result-title" : "#setup-title").focus();
  window.scrollTo(0, 0);
}

async function poll(job) {
  let interruptions = 0;
  while (job.status === "queued" || job.status === "running") {
    const { step, max_steps: limit, tool_calls: calls } = job.progress;
    status(job.phase, step ? `Шаг ${step} из ${limit}. Запросов от Qwen к аудитору - ${calls}` : "", job.status);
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
    let badFile;
    if (uploadJob === jobId) {
      for (const entry of selectedFiles) {
        const type = fileTypes.find((item) => item.key === entry.select.value);
        const prefix = type.label + " «" + entry.file.name.slice(0, 230) + "». ";
        if (job.error.startsWith(prefix)) {
          entry.error = job.error.slice(prefix.length) + " Уберите файл и добавьте исправленный.";
          badFile = entry.file;
          break;
        }
      }
    }
    if (badFile) {
      status("Не удалось прочитать файл", "Уберите «" + badFile.name + "» и добавьте исправленную копию. Остальные файлы останутся в форме.", "invalid");
    } else {
      status(job.phase, job.error, job.status);
    }
    $("#status-text").focus();
    return;
  }
  if (!["done", "partial"].includes(job.status)) throw new Error("Сервер вернул неизвестный статус.");
  render(job);
  if (uploadJob === jobId) clearFiles();
  statusPanel.hidden = true;
}

async function track(start) {
  controls(true);
  try {
    await poll(await start());
  } catch (error) {
    if (error.status === 404 && jobId) {
      expireLink();
      $("#setup-title").focus();
    } else if (error.status === 429 && !jobId) {
      const detail = tabJobs.size
        ? "Попробуйте позже или откройте завершённую проверку в истории этой вкладки. Если отчёт готов и вы хотите его сохранить, скачайте JSON. Затем нажмите «Удалить проверку»."
        : "Попробуйте позже или удалите завершённую проверку во вкладке, где её запускали.";
      status("Сервер пока не принимает новые проверки", detail, "limited");
      $("#status-text").focus();
    } else {
      status("Проверка прервалась", error.message, "failed");
      $("#status-text").focus();
    }
  } finally {
    controls(false);
  }
}

function prepareJob(id) {
  jobId = id;
  jobMode = null;
  historyPanel.open = false;
  setup.hidden = false;
  updateJobUrl(id);
  failedJob = false;
  linkNotice.hidden = true;
  results.hidden = true;
  switchView.hidden = true;
  fragments.clear();
  documents.clear();
}

function openJob(id) {
  if (busy) return;
  prepareJob(id);
  status("Открываем проверку", "", "queued");
  $("#status-text").focus();
  track(() => request(jobPath()));
}

function start(body, ownFiles) {
  if (busy) return;
  prepareJob(null);
  jobMode = body.get("mode") === "qwen" ? "qwen" : body.has("ocr") ? "ocr" : "rules";
  status("Запускаем проверку", "", "queued");
  $("#status-text").focus();
  track(async () => {
    const job = await request("/api/jobs", { method: "POST", body });
    jobId = job.id;
    updateJobUrl(jobId);
    tabJobs.set(jobId, Date.now());
    updateHistory();
    if (ownFiles) uploadJob = job.id;
    return job;
  });
}

const bulkInput = $("#bulk-files");
const fileList = $("#file-list");
const submitFiles = $("#check-files");
const examples = $("#examples");
const selectedFiles = [];
let nextFileId = 0;
let uploadJob = null;

const fileTypes = [
  { key: "application", label: "Заявка", ext: "docx" },
  { key: "specification", label: "Техническое задание", ext: "docx", aliases: ["тз", "техзадание", "тех задание"] },
  { key: "budget", label: "Калькуляция", ext: "xlsx", aliases: ["смета"] },
  { key: "report", label: "Итоговый отчёт", ext: "pdf", aliases: ["отчет"] },
  { key: "act", label: "Акт", ext: "pdf", optional: true },
  { key: "invoice", label: "Счёт", ext: "pdf", optional: true },
  { key: "upd", label: "УПД", ext: "pdf", optional: true },
  { key: "payment", label: "Платёжное поручение", ext: "pdf", aliases: ["платежка"], optional: true },
];
const requiredTypes = fileTypes.filter((type) => !type.optional);
for (const type of requiredTypes) {
  const item = $("#required-item").content.firstElementChild.cloneNode(true);
  item.dataset.type = type.key;
  item.querySelector(".doc-name").textContent = type.label;
  item.querySelector(".doc-format").textContent = type.ext.toUpperCase();
  $("#requirements").append(item);
}

function normalizeName(name) {
  return name.normalize("NFC").toLowerCase().replaceAll("ё", "е").replace(/[^a-zа-я]+/g, " ").trim();
}

function matchType(name, compatible) {
  const stem = normalizeName(name.slice(0, name.lastIndexOf(".")));
  const matches = compatible.filter((type) =>
    [type.key, type.label, ...(type.aliases || [])].some((alias) =>
      (" " + stem + " ").includes(" " + normalizeName(alias) + " ")));
  if (matches.length === 1) return matches[0].key;
  return compatible.length === 1 ? compatible[0].key : "";
}

function addFile(file, folder = false) {
  const ext = file.name.slice(file.name.lastIndexOf(".") + 1).toLowerCase();
  const compatible = file.name.includes(".") ? fileTypes.filter((type) => type.ext === ext) : [];
  let error = "";
  if (folder) error = "Откройте папку и добавьте файлы из неё.";
  else if (!compatible.length) error = "Нужен DOCX, XLSX или PDF. Уберите этот файл и добавьте документ в подходящем формате.";
  else if (!file.size) error = "Файл пуст. Уберите его и добавьте копию с данными.";
  else if (file.size > 12 * 1024 * 1024) error = "Размер больше 12 МиБ. Уберите файл и добавьте копию меньшего размера.";

  const row = $("#file-row").content.firstElementChild.cloneNode(true);
  const title = row.querySelector(".file-name");
  title.textContent = file.name;
  title.title = file.name;
  row.querySelector(".file-format").textContent = folder ? "Папка" : compatible.length ? ext.toUpperCase() : "Файл";
  const select = row.querySelector("select");
  const hint = row.querySelector(".file-error");
  hint.id = "file-error-" + nextFileId++;
  select.setAttribute("aria-label", "Тип документа для «" + file.name + "»");
  select.setAttribute("aria-describedby", hint.id);
  select.hidden = Boolean(error);
  for (const type of compatible) select.append(new Option(type.label, type.key));
  select.value = error ? "" : matchType(file.name, compatible);
  const entry = { file, row, select, hint, error };
  select.addEventListener("change", selectionChanged);
  const remove = row.querySelector("button");
  remove.setAttribute("aria-label", "Убрать «" + file.name + "»");
  remove.addEventListener("click", () => {
    const index = selectedFiles.indexOf(entry);
    selectedFiles.splice(index, 1);
    row.remove();
    selectionChanged();
    const next = selectedFiles[index] || selectedFiles[index - 1];
    (next ? next.row.querySelector("button") : $("#pick-set")).focus();
  });
  selectedFiles.push(entry);
  fileList.append(row);
}

function selectionChanged() {
  uploadJob = null;
  if (!busy && (statusPanel.dataset.state !== "invalid" || !selectedFiles.some((entry) => entry.error && !entry.select.hidden))) {
    statusPanel.hidden = true;
  }
  updateSelection();
}

function updateSelection() {
  const hasFiles = selectedFiles.length > 0;
  upload.classList.toggle("has-files", hasFiles);
  $("#selection").hidden = !hasFiles;
  $("#upload-actions").hidden = !hasFiles;
  $("#pick-label").textContent = hasFiles ? "Добавить файлы" : "Выбрать файлы";
  const counts = new Map();
  for (const { select, error } of selectedFiles) {
    if (!error && select.value) counts.set(select.value, (counts.get(select.value) || 0) + 1);
  }
  let issues = 0;
  for (const { row, select, hint, error } of selectedFiles) {
    const duplicate = counts.get(select.value) > 1;
    const message = error || (!select.value ? "Выберите тип документа." :
      duplicate ? "Этот тип уже выбран. Измените тип или уберите лишний файл." : "");
    hint.textContent = message;
    hint.hidden = !message;
    row.classList.toggle("invalid", Boolean(message));
    select.setAttribute("aria-invalid", String(Boolean(message)));
    if (message) issues++;
  }
  const missing = [];
  for (const type of requiredTypes) {
    const done = counts.get(type.key) === 1;
    const item = $("#requirements [data-type=" + type.key + "]");
    item.classList.toggle("complete", done);
    item.querySelector(".visually-hidden").textContent = !hasFiles ? "" : done ? "Добавлен" : "Нужно добавить или уточнить";
    if (!done) missing.push(type.label);
  }
  const complete = !missing.length;
  $("#requirements").hidden = complete;
  $("#upload-count").hidden = complete;
  $("#upload-count").textContent = "Обязательные документы (" + (4 - missing.length) + " из 4)";
  const conflicts = [];
  const qwen = upload.elements.mode.checked;
  if (qwen && fileTypes.some((type) => type.optional && counts.has(type.key))) {
    conflicts.push("Отключите Qwen в настройках или уберите первичные документы. С моделью можно проверить только четыре обязательных файла.");
  }
  if (qwen && upload.elements.ocr.checked) conflicts.push("Отключите Qwen или локальный сервис OCR. С Qwen сканы читает Tesseract.");
  $("#form-conflict").textContent = conflicts.join(" ");
  $("#form-conflict").hidden = !conflicts.length;
  if (conflicts.length) $("#advanced").open = true;
  $("#selection-status").textContent = issues ? "Уточните данные в отмеченных строках." :
    missing.length ? "Осталось добавить - " + missing.join(", ") + "." :
    conflicts.length ? "Проверьте настройки." : "Обязательные документы - 4 из 4";
  submitFiles.disabled = busy || issues > 0 || missing.length > 0 || conflicts.length > 0;
  updateMode();
}

function clearFiles() {
  selectedFiles.length = 0;
  fileList.replaceChildren();
  selectionChanged();
}

function selectSet(files, folders = new Set()) {
  if (busy || !files.length) return;
  for (const file of files) addFile(file, folders.has(file));
  selectionChanged();
}

$("#pick-set").addEventListener("click", () => bulkInput.click());
bulkInput.addEventListener("change", () => {
  selectSet(bulkInput.files);
  bulkInput.value = "";
});
$("#clear-set").addEventListener("click", () => {
  clearFiles();
  $("#pick-set").focus();
});
upload.addEventListener("change", (event) => {
  if (event.target.type === "checkbox") updateSelection();
});
for (const name of ["dragover", "drop"]) {
  document.addEventListener(name, (event) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    const allowed = !busy && !setup.hidden && !examples.open && upload.contains(event.target);
    upload.classList.toggle("drag-over", allowed && name === "dragover");
    if (name === "dragover") {
      event.dataTransfer.dropEffect = allowed ? "copy" : "none";
    } else if (allowed) {
      const transfer = event.dataTransfer;
      const items = [...transfer.items].filter((item) => item.kind === "file");
      const files = [...transfer.files];
      const folders = files.filter((_, index) => items[index]?.webkitGetAsEntry?.()?.isDirectory);
      selectSet(files, new Set(folders));
    }
  });
}
upload.addEventListener("dragleave", (event) => {
  if (!upload.contains(event.relatedTarget)) upload.classList.remove("drag-over");
});
upload.addEventListener("submit", (event) => {
  event.preventDefault();
  updateSelection();
  if (submitFiles.disabled) return;
  const body = new FormData(upload);
  if (!body.has("mode")) body.set("mode", "rules");
  for (const { file, select } of selectedFiles) body.set(select.value, file);
  start(body, true);
});

function dateSelected() {
  return ["05", "06"].includes(example.elements.example.value);
}

function updateExample() {
  $("#example-settings").hidden = !modelAvailable || dateSelected();
  if (dateSelected()) example.elements.mode.checked = false;
  $("#example-settings summary").textContent = example.elements.mode.checked ? "Настройки примера (Qwen)" : "Настройки примера";
  $("#example-qwen-note").hidden = !example.elements.mode.checked;
}

$("#show-examples").addEventListener("click", () => {
  updateExample();
  examples.showModal();
  updateMode();
});
$("#close-examples").addEventListener("click", () => examples.close());
example.addEventListener("change", updateExample);
example.addEventListener("submit", (event) => {
  event.preventDefault();
  const body = new FormData(example);
  if (dateSelected()) body.delete("mode");
  else if (!body.has("mode")) body.set("mode", "rules");
  examples.close();
  start(body, false);
});

let modelAvailable = false;
function updateMode() {
  const qwen = upload.elements.mode.checked;
  const ocr = upload.elements.ocr.checked;
  $("#local-mode").hidden = qwen || ocr || busy || !results.hidden || examples.open || !statusPanel.hidden;
  $("#active-mode").textContent = qwen ? "Qwen" : ocr ? "Сервис OCR" : "";
}
request("/api/options").then(({ qwen, local_ocr, demo }) => {
  modelAvailable = qwen;
  $("#advanced").hidden = !qwen && !local_ocr;
  $("#use-qwen").hidden = !qwen;
  $("#use-local-ocr").hidden = !local_ocr;
  for (const option of example.querySelectorAll("input[name=example]")) {
    if (["05", "06"].includes(option.value)) option.closest("label").hidden = !demo.includes(option.value);
  }
  updateExample();
}).catch(() => {});
updateSelection();
examples.addEventListener("close", updateMode);
switchView.addEventListener("click", () => showResult(results.hidden));
showHistory.addEventListener("click", () => {
  historyPanel.open = true;
  historyPanel.querySelector("summary").focus();
});
function repeatJob() {
  if (busy || !jobId) return;
  const qwen = "Аудитор может отправить на настроенный сервер Qwen имена файлов, реквизиты и фрагменты текста с суммами.";
  const ocr = "Аудитор может отправить изображения страниц на настроенный сервер OCR.";
  const warning = jobMode === "rules" ? "Проверка пройдёт на этом компьютере без Qwen и сервиса OCR."
    : jobMode === "qwen" ? qwen : jobMode === "ocr" ? ocr
    : "Режим этой проверки неизвестен. " + qwen + " " + ocr;
  if (!window.confirm("Повторить проверку с прежними настройками?\n\n" + warning +
    "\n\nЧтобы изменить настройки, нажмите «Отмена» и запустите новую проверку.")) return;
  failedJob = false;
  if (!results.hidden) showResult(false);
  status("Повторяем проверку", "", "queued");
  $("#status-text").focus();
  track(() => request(`${jobPath()}/retry`, { method: "POST" }));
}

retry.addEventListener("click", () => {
  if (busy || !jobId) return;
  if (failedJob) repeatJob();
  else track(() => request(jobPath()));
});
$("#partial-retry").addEventListener("click", repeatJob);

$("#release-result").addEventListener("click", () => releaseJob(jobId));

async function releaseJob(id, origin) {
  if (busy || !id || !window.confirm(
    "Удалить эту проверку с сервера вместе с результатом и копиями файлов? Ссылка перестанет работать. Если отчёт готов и вы хотите его сохранить, отмените удаление и скачайте JSON."
  )) return;
  controls(true);
  let message = "Проверка удалена. Можно запустить новую.";
  try {
    await request(`/api/jobs/${encodeURIComponent(id)}/release`, { method: "POST" });
  } catch (error) {
    if (error.status !== 404) {
      if (origin) notice(error.message);
      else {
        const errorNote = $("#result-action-error");
        errorNote.textContent = error.message;
        errorNote.hidden = false;
      }
      return;
    }
    message = "Эта проверка уже недоступна.";
  } finally {
    controls(false);
  }
  tabJobs.delete(id);
  updateHistory();
  if (id === jobId) {
    prepareJob(null);
    showResult(false);
    switchView.hidden = true;
  }
  if (!jobId || statusPanel.dataset.state === "limited") statusPanel.hidden = true;
  updateMode();
  notice(message);
  if (origin) (origin.hidden ? $("#setup-title") : origin.querySelector("summary")).focus();
}

function keepAmountsTogether(text) {
  return text.replace(/\b\d{1,3}(?:[ \u00a0\u202f]\d{3})+\b/gu,
    (amount) => amount.replace(/[ \u00a0\u202f]/g, "\u202f"))
    .replace(/(\d)[ \u00a0\u202f]+(?=руб\.|₽)/gu, "$1\u00a0");
}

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
  return target ? `${operation} · ${sourceName(target.doc)}, ${target.part.location}` : operation;
}

function sourceName(doc) {
  const repeated = [...documents.values()].some((other) => other.id !== doc.id && other.name === doc.name);
  return repeated ? `${doc.name} (${doc.role})` : doc.name;
}

function evidenceLink(ref) {
  const link = element("a");
  const name = sourceName(ref.doc);
  if (ref.part) {
    link.textContent = `${name} · ${ref.part.location}`;
  } else if (name !== ref.doc.name) {
    link.textContent = ref.label ? `${name} · ${ref.label}` : name;
    link.setAttribute("aria-label", link.textContent);
  } else {
    link.textContent = ref.label || name;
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
    const range = scope.pages === 1 ? "страница 1" : `страницы с 1 по ${scope.pages}`;
    list.append(evidenceLink({
      doc: documents.get(scope.document),
      label: `Поиск в отчёте, ${range}, фрагментов - ${scope.fragments}`,
    }));
  }
  return list;
}

function openSource({ doc, part }) {
  const ocrSource = ocrLabels[doc.ocr_sources?.[part?.page]];
  $("#source-title").textContent = sourceName(doc);
  $("#source-location").textContent = part
    ? `${part.location}${part.ocr ? ` · ${ocrSource || "Tesseract (русский и английский)"}` : ""}`
    : `${doc.role} · фрагментов - ${doc.fragments}${doc.pages ? ` · страниц - ${doc.pages}` : ""}`;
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
      (unreadable ? " · проверьте скан вручную" : "")));
    const image = element("img", undefined, "scan");
    image.alt = `Скан документа «${sourceName(doc)}», страница ${page}`;
    const zoom = element("button", "Увеличить скан", "secondary compact scan-toggle");
    zoom.type = "button";
    zoom.hidden = true;
    zoom.setAttribute("aria-pressed", "false");
    const viewport = element("div", undefined, "scan-viewport");
    viewport.append(image);
    image.addEventListener("load", () => { zoom.hidden = false; });
    zoom.addEventListener("click", () => {
      const enlarged = viewport.classList.toggle("scan-enlarged");
      zoom.setAttribute("aria-pressed", String(enlarged));
      zoom.textContent = enlarged ? "Уменьшить скан" : "Увеличить скан";
      if (enlarged) {
        viewport.tabIndex = 0;
        viewport.setAttribute("role", "region");
        viewport.setAttribute("aria-label", `Увеличенный скан страницы ${page}`);
      } else {
        viewport.removeAttribute("tabindex");
        viewport.removeAttribute("role");
        viewport.removeAttribute("aria-label");
        viewport.scrollTo(0, 0);
      }
    });
    const scanUrl = `${jobPath()}/scan/${doc.id}/${page}`;
    details.addEventListener("toggle", () => {
      if (details.open && !image.hasAttribute("src")) image.src = scanUrl;
    });
    details.append(zoom, viewport);
    content.append(details);
  }
  window.renderSourceCell(content, doc, part);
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
  block.append(head, element("p", keepAmountsTogether(item.explanation)));
  if (item.calculation) block.append(calculation(item.calculation));
  const recommendation = element("p", undefined, "recommendation");
  recommendation.append(element("strong", "Рекомендация. "), keepAmountsTogether(item.recommendation));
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
  const isQwen = execution.source === "qwen";
  if (isQwen) jobMode = "qwen";
  const partial = job.status === "partial";
  $("#result-title").textContent = partial ? "Частичный отчёт" : "Результат проверки";
  $("#partial-retry").hidden = !partial;
  const partialNote = $("#partial-note");
  partialNote.textContent = partial
    ? ["Qwen не завершила сверку. Ниже есть результаты проверки по правилам.", execution.reason].filter(Boolean).join(" ")
    : "";
  partialNote.hidden = !partial;
  $("#download-result").href = `${jobPath()}/result.json`;
  $("#result-action-error").hidden = true;
  $("#result-source").textContent = isQwen ? "Локальные правила и Qwen"
    : "Проверка по правилам на этом компьютере (CPU)";
  $("#execution").textContent = isQwen
    ? `Шагов Qwen - ${execution.steps} · запросов от модели к аудитору - ${execution.tool_calls}`
    : "Правила учитывают только явно указанные данные. Если в разделе «Ручная сверка» есть замечания, откройте ссылки и сравните фрагменты с оригиналами. Отдельно проверьте, выполнены ли работы и имеют ли документы юридическую силу.";
  const sorted = [...findings].sort((a, b) => ["high", "medium", "low"].indexOf(a.severity) -
    ["high", "medium", "low"].indexOf(b.severity));
  const manual = sorted.filter((item) => item.type === "manual");
  const confirmed = sorted.filter((item) => item.type !== "manual");
  const semantic = coverage.semantic;
  const unreviewed = [...new Set([...(coverage.unreviewed || []), ...(semantic?.unreviewed || [])])];
  const summary = [`Найдено расхождений - ${confirmed.length}`, `Замечаний для ручной сверки - ${manual.length}`];
  if (unreviewed.length) summary.push(`Фрагментов с неполной сверкой - ${unreviewed.length}`);
  if (isQwen && semantic) {
    const { processed, required, reviewed, manual: manualFragments } = semantic;
    if (Number.isInteger(processed)) {
      const manualNote = Number.isInteger(manualFragments)
        ? `, из них для ручной сверки - ${manualFragments}`
        : "";
      summary.push(`Qwen обработала ${processed} из ${required} фрагментов заявки и ТЗ${manualNote}`);
    } else {
      summary.push(`Qwen сверила ${reviewed} из ${required} фрагментов заявки и ТЗ`);
    }
  }
  $("#result-summary").textContent = summary.join(" · ");
  $("#findings").replaceChildren(
    findingsGroup("Расхождения", confirmed, "Аудитор не нашёл расхождений в проверенных данных."),
    findingsGroup("Ручная сверка", manual, "Замечаний нет. Это не значит, что аудитор проверил все фрагменты."),
  );
  $("#comparisons").replaceChildren(...(comparisons.length ? comparisons.map((item) => {
    const row = element("div", undefined, "detail-item");
    row.append(element("h3", labels[item.verdict]), element("p", keepAmountsTogether(item.explanation)));
    if (item.evidence_quote) row.append(element("blockquote", item.evidence_quote));
    row.append(sourceLinks([item.source, ...item.evidence]));
    return row;
  }) : [element("p", "Для этих документов нет сравнений.", "detail-item")]));
  $("#calculations").replaceChildren(...(calculations.length ? calculations.map((item) => {
    const row = element("div", undefined, "detail-item");
    row.append(element("h3", calculationTitle(item)), calculation(item), sourceLinks(item.sources));
    return row;
  }) : [element("p", "Аудитор не нашёл сумм, которые можно пересчитать.", "detail-item")]));
  $("#documents").replaceChildren(...job.documents.map((doc) => {
    const row = element("div", undefined, "detail-item");
    row.append(evidenceLink({ doc }), element("p", `${doc.role} · фрагментов - ${doc.fragments}` +
      (doc.ocr_pages.length ? ` · распознавание на стр. ${doc.ocr_pages.join(", ")}` : ""), "hint"));
    return row;
  }));
  $("#unreviewed-section").hidden = !unreviewed.length;
  $("#unreviewed").replaceChildren(
    element("p", "По этим фрагментам не все проверки дали результат. Откройте ссылки и сверьте текст с оригиналами.", "hint"),
    sourceLinks(unreviewed),
  );
  window.renderReview(job);
  showResult(true);
}

const originalUrl = new URL(window.location.href);
updateHistory();
if (originalUrl.searchParams.has("job")) {
  $("#local-mode").hidden = true;
  const existingJob = originalUrl.searchParams.get("job");
  if (jobPattern.test(existingJob)) window.addEventListener("DOMContentLoaded", () => openJob(existingJob));
  else expireLink();
}
