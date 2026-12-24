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

function discardResult() {
  results.hidden = true;
  switchView.hidden = true;
  switchView.textContent = "";
  fragments.clear();
  documents.clear();
  for (const link of document.querySelectorAll("#results a[download], #download")) link.removeAttribute("href");
}

function expireLink() {
  discardResult();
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

const qwenStages = new Map([
  ["classification", "Qwen выделяет требования"],
  ["compare", "Qwen сопоставляет требования с отчётом"],
  ["verification", "Qwen сверяет вывод с текстом отчёта"],
  ["plan", "Qwen составляет вопросы по требованию"],
  ["checklist", "Qwen ищет ответы в отчёте"],
  ["reverse", "Qwen сопоставляет работы с требованиями"],
]);

function showProgress(job) {
  const { stage, step, total, remaining } = job.progress ?? {};
  const details = [];
  if (Number.isSafeInteger(total) && total > 0 &&
      Number.isSafeInteger(remaining) && remaining >= 0 && remaining <= total) {
    details.push(`Разобрано фрагментов заявки и ТЗ - ${total - remaining} из ${total}`);
  }
  if (Number.isSafeInteger(step) && step > 0) details.push(`Запрос № ${step}`);
  status(qwenStages.get(stage) || job.phase, details.join(". "), job.status);
}

async function poll(job) {
  // A rejected retry never reaches poll. Once the server accepts it, the old
  // result and its download URLs are no longer available for this job ID.
  if (["queued", "running", "failed"].includes(job.status)) discardResult();
  let interruptions = 0;
  while (job.status === "queued" || job.status === "running") {
    showProgress(job);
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
        const type = typesByKey.get(entry.select.value);
        const name = Array.from(entry.file.name);
        const suffix = entry.file.name.slice(entry.file.name.lastIndexOf("."));
        const displayName = name.length > 230 ? name.slice(0, 230 - suffix.length).join("") + suffix : entry.file.name;
        const prefix = typeLabel(type) + " «" + displayName + "». ";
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
  discardResult();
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
  const pair = (ownFiles ? upload : example).querySelector(".pair-mode input");
  if (body.get("mode") === "qwen" && pair?.checked) body.set("mode", "pairs");
  jobMode = ["qwen", "pairs"].includes(body.get("mode")) ? "qwen" : body.has("ocr") ? "ocr" : "rules";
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
  { key: "application", label: "Заявка" },
  { key: "specification", label: "Техническое задание", aliases: ["тз", "техзадание", "тех задание"] },
  { key: "budget", label: "Калькуляция", aliases: ["смета"] },
  { key: "contract", label: "Договор", aliases: ["контракт"] },
  { key: "financial", label: "Финансовый отчёт",
    aliases: ["фин отчет", "фин отч", "финотчет", "отчет финансовый", "отчет о расходах", "финансовыйотчет"] },
  { key: "report", label: "Итоговый отчёт", archiveLabel: "Содержательный отчёт",
    aliases: ["содерж отчет", "сод отчет", "сод отч", "содерж отч", "отчет содержательный", "содержательныйотчет"] },
  { key: "act", label: "Акт", optional: true },
  { key: "invoice", label: "Счёт", optional: true },
  { key: "upd", label: "УПД", optional: true },
  { key: "payment", label: "Платёжное поручение", aliases: ["платежка"], optional: true },
];
const typesByKey = new Map(fileTypes.map((type) => [type.key, type]));
const packages = {
  standard: ["application", "specification", "budget", "report"],
  archive: ["contract", "financial", "report"],
};
const packagePicker = upload.elements.package;
let canAutoSelect = true;
const maxFile = 20 * 1024 ** 2;
const maxUpload = 96 * 1024 ** 2;

function typeLabel(type) {
  return packagePicker.value === "archive" && type.archiveLabel ? type.archiveLabel : type.label;
}

function normalizeName(name) {
  return name.normalize("NFC").replace(/([a-zа-яё])([A-ZА-ЯЁ])/g, "$1 $2")
    .toLowerCase().replaceAll("ё", "е").replace(/[^a-zа-я]+/g, " ").trim();
}

function matchType(name) {
  const stem = " " + normalizeName(name.slice(0, name.lastIndexOf("."))) + " ";
  const hasUpd = stem.includes(" упд ") || stem.includes(" upd ");
  const effective = hasUpd ? stem.replace(/(?<= )счет[а-я]* фактур[а-я]*(?= )/g, "") : stem;
  const matches = fileTypes.filter((type) =>
    [type.key !== "report" && type.key, type.label, type.archiveLabel, ...(type.aliases || [])].some((alias) =>
      alias && effective.includes(" " + normalizeName(alias) + " ")));
  if (matches.length) return matches.length === 1 ? matches[0].key : "";
  return stem.includes(" отчет ") || stem.includes(" report ") ? "report" : "";
}

function addFile(file, folder = false) {
  const ext = /^.+\.(pdf|docx|xlsx)$/i.exec(file.name)?.[1];
  let error = "";
  if (folder) error = "Откройте папку и добавьте файлы из неё.";
  else if (!ext) error = "Нужен DOCX, XLSX или PDF. Уберите этот файл и добавьте документ в подходящем формате.";
  else if (!file.size) error = "Файл пуст. Уберите его и добавьте копию с данными.";
  else if (file.size > maxFile) error = "Размер больше 20 МиБ. Уберите файл и добавьте копию меньшего размера.";

  const row = $("#file-row").content.firstElementChild.cloneNode(true);
  const title = row.querySelector(".file-name");
  title.textContent = file.name;
  title.title = file.name;
  row.querySelector(".file-format").textContent = folder ? "Папка" : ext ? ext.toUpperCase() : "Файл";
  const select = row.querySelector("select");
  const hint = row.querySelector(".file-error");
  hint.id = "file-error-" + nextFileId++;
  select.setAttribute("aria-label", "Тип документа для «" + file.name + "»");
  select.setAttribute("aria-describedby", hint.id);
  select.hidden = Boolean(error);
  for (const type of fileTypes) select.append(new Option(typeLabel(type), type.key));
  select.value = error ? "" : matchType(file.name);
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
  const archive = packagePicker.value === "archive";
  const required = packages[packagePicker.value];
  $("#archive-note").hidden = !archive;
  if (archive) upload.elements.mode.checked = false;
  upload.elements.mode.disabled = busy || archive;
  $("#use-qwen").hidden = archive || !modelAvailable;
  $("#advanced").hidden = $("#use-qwen").hidden && $("#use-local-ocr").hidden;
  const hasFiles = selectedFiles.length > 0;
  upload.classList.toggle("has-files", hasFiles);
  $("#selection").hidden = !hasFiles;
  $("#upload-actions").hidden = !hasFiles;
  $("#pick-label").textContent = hasFiles ? "Добавить файлы" : "Выбрать файлы";
  const counts = new Map();
  let total = 0;
  for (const { file, select, error } of selectedFiles) {
    total += file.size;
    if (!error && select.value) counts.set(select.value, (counts.get(select.value) || 0) + 1);
  }
  let issues = 0;
  for (const { row, select, hint, error } of selectedFiles) {
    select.querySelector('[value="report"]').text = typeLabel(typesByKey.get("report"));
    const type = typesByKey.get(select.value);
    const duplicate = counts.get(select.value) > 1;
    const other = archive ? "Заявка и ТЗ" : "Договор и отчёты";
    const message = error || (!type ? "Выберите тип документа." :
      !type.optional && !required.includes(type.key) ? `Выберите комплект «${other}» или измените тип документа.` :
      duplicate ? "Этот тип уже выбран. Измените тип или уберите лишний файл." : "");
    hint.textContent = message;
    hint.hidden = !message;
    row.classList.toggle("invalid", Boolean(message));
    select.setAttribute("aria-invalid", String(Boolean(message)));
    if (message) issues++;
  }
  const missing = [];
  const requirements = $("#requirements");
  requirements.replaceChildren();
  for (const key of required) {
    const type = typesByKey.get(key);
    const done = counts.get(type.key) === 1;
    const item = $("#required-item").content.firstElementChild.cloneNode(true);
    item.dataset.type = type.key;
    item.querySelector(".doc-name").textContent = typeLabel(type);
    item.classList.toggle("complete", done);
    item.querySelector(".visually-hidden").textContent = !hasFiles ? "" : done ? "Добавлен" : "Нужно добавить или уточнить";
    requirements.append(item);
    if (!done) missing.push(typeLabel(type));
  }
  const complete = !missing.length;
  requirements.hidden = complete;
  $("#upload-count").hidden = complete;
  const count = `${required.length - missing.length} из ${required.length}`;
  $("#upload-count").textContent = `Обязательные документы (${count})`;
  const conflicts = [];
  const qwen = upload.elements.mode.checked;
  if (qwen && fileTypes.some((type) => type.optional && counts.has(type.key))) {
    conflicts.push("Отключите Qwen в настройках или уберите первичные документы. С моделью можно проверить только четыре обязательных файла.");
  }
  if (qwen && upload.elements.ocr.checked) conflicts.push("Отключите Qwen или локальный сервис OCR. С Qwen сканы читает Tesseract.");
  if (conflicts.length) $("#advanced").open = true;
  if (total > maxUpload) conflicts.push("Общий размер файлов превышает 96 МиБ. Уберите лишние файлы или добавьте копии меньшего размера.");
  $("#form-conflict").textContent = conflicts.join(" ");
  $("#form-conflict").hidden = !conflicts.length;
  const detail = total > maxUpload ? "Уменьшите комплект до 96 МиБ." :
    issues ? "Уточните данные в отмеченных строках." :
    missing.length ? "Осталось добавить - " + missing.join(", ") + "." :
    conflicts.length ? "Проверьте настройки." : `Обязательные - ${count}`;
  $("#selection-status").textContent = `Всего файлов - ${selectedFiles.length}. ${detail}`;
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
  if (canAutoSelect) {
    canAutoSelect = false;
    const keys = selectedFiles.map(({ select }) => select.value);
    if (packages.archive.every((key) => keys.includes(key)) && new Set(keys).size === keys.length &&
        keys.every((key) => packages.archive.includes(key) || typesByKey.get(key)?.optional)) {
      packagePicker.value = "archive";
    }
  }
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
// A click on the already selected radio still expresses a manual choice.
for (const option of packagePicker) {
  option.addEventListener("click", () => { canAutoSelect = false; });
}
upload.addEventListener("change", (event) => {
  if (event.target.name === "package" || event.target.type === "checkbox") {
    canAutoSelect = false;
    if (event.target.name === "package") selectionChanged();
    else updateSelection();
  }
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
  body.delete("package");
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
function addPairChoice(form, note) {
  const box = element("label", undefined, "pair-mode");
  const check = element("input");
  check.type = "checkbox";
  check.setAttribute("aria-describedby", note.id);
  box.append(check, "Сравнить фрагменты отчёта (эксперимент)");
  note.before(box);
  const refresh = () => { box.hidden = !form.elements.mode.checked; };
  form.addEventListener("change", refresh);
  refresh();
}
request("/api/options").then(({ qwen, local_ocr, demo, pair_review }) => {
  if (pair_review) {
    addPairChoice(upload, $("#qwen-note"));
    addPairChoice(example, $("#example-qwen-note"));
  }
  modelAvailable = qwen;
  $("#use-local-ocr").hidden = !local_ocr;
  for (const option of example.querySelectorAll("input[name=example]")) {
    if (["05", "06"].includes(option.value)) option.closest("label").hidden = !demo.includes(option.value);
  }
  updateExample();
  updateSelection();
}).catch(() => {});
updateSelection();
examples.addEventListener("close", updateMode);
switchView.addEventListener("click", () => {
  if (!switchView.hidden) showResult(results.hidden);
});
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
  } else {
    link.textContent = ref.label ? `${name} · ${ref.label}` : name;
    if (name !== ref.doc.name || ref.label) link.setAttribute("aria-label", link.textContent);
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
  const doc = documents.get(scope?.document);
  if (doc && Number.isInteger(scope.fragments) && scope.fragments >= 0) {
    const total = scope.indexed ?? doc.fragments;
    const limited = scope.fragments < total;
    const range = !doc.pages || !scope.pages || limited ? ""
      : scope.pages === 1 ? "страница 1, " : `страницы с 1 по ${scope.pages}, `;
    const count = limited ? `${scope.fragments} из ${total}` : scope.fragments;
    const label = `Поиск в отчёте, ${range}фрагментов - ${count}`;
    list.append(evidenceLink({ doc, label }));
  }
  return list;
}

function quotedText(tag, text, quote, className) {
  const node = element(tag, text, className);
  const start = typeof quote === "string" && quote.trim() ? text.indexOf(quote) : -1;
  if (start >= 0) {
    node.replaceChildren(text.slice(0, start), element("mark", quote), text.slice(start + quote.length));
  }
  return node;
}

function openSource({ doc, part, quote, label }) {
  const ocrSource = ocrLabels[doc.ocr_sources?.[part?.page]];
  $("#source-title").textContent = sourceName(doc);
  $("#source-location").textContent = part
    ? `${part.location}${part.ocr ? ` · ${ocrSource || "Tesseract (русский и английский)"}` : ""}`
    : label ? label + ". Открыт весь документ."
      : `${doc.role} · фрагментов - ${doc.fragments}${doc.pages ? ` · страниц - ${doc.pages}` : ""}`;
  $("#download").href = `${jobPath()}/documents/${doc.id}`;
  const content = $("#source-body");
  content.replaceChildren();
  const shown = part ? [part] : doc.content;
  const scans = new Set();
  for (const item of shown) {
    if (doc.ocr_pages.includes(item.page)) scans.add(item.page);
    if (!part && doc.pages && item.cells?.length) continue;
    if (!part) content.append(element("p", item.location, "hint"));
    if (item.text && !item.cells?.length) content.append(quotedText("blockquote", item.text, quote, "quote"));
    for (const cell of item.cells || []) {
      content.append(element("p", `${cell.location} · ${cell.text}`, "hint"));
    }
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

function renderRuleComparisons(comparisons) {
  $("#comparisons").replaceChildren(...(comparisons.length ? comparisons.map((item) => {
    const row = element("div", undefined, "detail-item");
    row.append(element("h3", labels[item.verdict]), element("p", keepAmountsTogether(item.explanation)));
    row.append(sourceLinks([item.source, ...item.evidence]));
    return row;
  }) : [element("p", "Для этих документов нет сравнений.", "detail-item")]));
}

function consistentCoverage(semantic, decisions, pending, complete) {
  const expected = new Set(["application", "specification"].flatMap(role =>
    documents.get(role)?.content.map(part => part.id) || []));
  const manual = decisions.filter(item => item.verdict === "manual").length;
  const covered = decisions.filter(item => item.verdict === "covered").length;
  if (!Array.isArray(semantic?.unreviewed) || (complete && pending.length) ||
      semantic.required !== expected.size || semantic.processed !== decisions.length ||
      (semantic.manual !== undefined && semantic.manual !== manual) ||
      (semantic.reviewed !== undefined && semantic.reviewed !== decisions.length - manual) ||
      (semantic.covered !== undefined && semantic.covered !== covered)) return false;
  // Every requirement must occur exactly once, either as a decision or as pending.
  for (const item of decisions) if (!expected.delete(item.source)) return false;
  for (const id of pending) if (!expected.delete(id)) return false;
  return !expected.size;
}

function uniqueReferences(ids, available) {
  return Array.isArray(ids) && new Set(ids).size === ids.length && ids.every(id => typeof id === "string" && available.has(id));
}

function reportProgress(execution) {
  const parts = documents.get("report")?.content || [];
  const total = parts.length;
  const readable = new Set(parts.map(part => part.id));
  // Native and older results do not carry page coverage.
  if (!Object.hasOwn(execution, "report_coverage")) return { readable, total, unchecked: [] };
  const { indexed, presented, read, checked, unread = [], unchecked = [] } = execution.report_coverage || {};
  const gaps = new Set(Array.isArray(unchecked) ? unchecked.filter(id => readable.has(id)) : []);
  if (readable.size !== total || indexed !== total || !uniqueReferences(unchecked, readable) ||
      !uniqueReferences(unread, gaps) || checked !== total - unchecked.length || read !== total - unread.length ||
      (presented !== undefined && (!Number.isSafeInteger(presented) || presented < read || presented > total))) {
    return { invalid: true, unchecked: [...gaps] };
  }
  // The aggregate unchecked list can include pages already read for this requirement.
  for (const id of unread) readable.delete(id);
  return { readable, total, checked, unchecked };
}

function validPageLinks({ bindings, evidence }, sources, readable) {
  if (evidence !== undefined && !uniqueReferences(evidence, readable)) return false;
  if (bindings === undefined) return true;
  if (!Array.isArray(bindings) || bindings.length !== sources.length) return false;
  const expected = new Set(sources);
  const cited = new Set();
  for (const item of bindings) {
    if (!expected.delete(item?.source) || !uniqueReferences(item.evidence, readable) ||
        (item.verdict === "covered" && !item.evidence.length)) return false;
    for (const id of item.evidence) cited.add(id);
  }
  return evidence === undefined || (evidence.length === cited.size && evidence.every(id => cited.has(id)));
}

// A partial batch lists only the accepted sources. An empty provisional list
// alone cannot account for a gap in report coverage.
function validPageComparison(event, sources, report, steps) {
  const { provisional, remaining_pages: remaining, rejected, step } = event;
  const accepted = event.status === "accepted" && (rejected === undefined || rejected === 0);
  const partial = event.status === "partial" && Number.isSafeInteger(rejected) && rejected > 0;
  if ((!accepted && !partial) || Object.hasOwn(event, "phase")) return false;
  if (step !== undefined && (!Number.isSafeInteger(step) || step < 1 ||
      (steps !== undefined && (!Number.isSafeInteger(steps) || step > steps)))) return false;
  if (!report.unchecked.length && provisional === undefined && remaining === undefined) return true;
  if (!Array.isArray(provisional) || (remaining !== undefined && remaining !== provisional.length)) return false;
  if (report.unchecked.length && !provisional.length && remaining !== 0) return false;
  const ids = provisional.map(item => item?.source);
  return uniqueReferences(ids, new Set(sources)) && provisional.every(item => item.checked === undefined ||
    (Number.isSafeInteger(item.checked) && item.checked >= 0 && item.checked < report.total));
}

function awaitingReport({ trace, steps }, report, decisions, pending) {
  // Unchecked pages have no source ID. Require completion for each decision.
  const gaps = report.invalid || report.unchecked.length;
  const waiting = new Set(gaps ? decisions.filter(item => item.verdict !== "context").map(item => item.source) : []);
  if (report.invalid) return waiting;
  const requirements = new Set([...pending, ...decisions.map(item => item.source)]);
  const brokenLinks = new Set();
  for (const event of Array.isArray(trace) ? trace : []) {
    const sources = Array.isArray(event?.sources) ? event.sources : [];
    if (event?.action === "compare") {
      const linked = uniqueReferences(sources, requirements) && validPageLinks(event, sources, report.readable);
      if (linked && validPageComparison(event, sources, report, steps)) {
        for (const id of sources) waiting.delete(id);
      } else {
        // A later page can finish a search, but cannot repair an earlier page's citations.
        const affected = !linked && event.status !== "rejected" ? brokenLinks : waiting;
        for (const id of sources) affected.add(id);
        if (Array.isArray(event.bindings)) for (const item of event.bindings) affected.add(item?.source);
      }
      if (Array.isArray(event.provisional)) {
        for (const item of event.provisional) waiting.add(item?.source);
      }
    } else if (event?.action === "read" && event.status === "next") {
      for (const id of sources) waiting.add(id);
    }
  }
  for (const item of decisions) {
    if (brokenLinks.has(item.source) || (Array.isArray(item.evidence) && !uniqueReferences(item.evidence, report.readable))) {
      waiting.add(item.source);
    }
  }
  return waiting;
}

function reviewData(job) {
  const { execution, comparisons, coverage } = job.result;
  const qwen = execution.source === "qwen";
  const rules = [];
  const decisions = [];
  let issue = "";
  for (const item of comparisons) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      issue = "Некорректное сопоставление. Сверьте результат вручную.";
    } else if (qwen && !Object.hasOwn(item, "code")) {
      decisions.push(item);
    } else if (typeof item.code === "string" && item.code && item.code === item.code.trim() &&
        Array.isArray(item.evidence) && typeof item.explanation === "string" &&
        !["source_quote", "evidence_quotes", "evidence_quote", "assessment"].some(key => Object.hasOwn(item, key))) {
      rules.push(item);
    } else {
      issue = "Некорректный признак сравнения по правилам. Сверьте результат вручную.";
    }
  }
  const semantic = coverage.semantic;
  const pending = Array.isArray(semantic?.unreviewed) ? semantic.unreviewed : [];
  const report = qwen ? reportProgress(execution) : { unchecked: [] };
  const { unchecked } = report;
  const unreviewed = new Set([...(coverage.unreviewed || []), ...pending, ...unchecked]);
  const provisional = new Set();
  let reportNote = "";
  if (qwen) {
    const complete = job.status === "done";
    if (Object.hasOwn(execution, "status") && execution.status !== (complete ? "complete" : "partial")) {
      issue ||= "Статусы задания и сверки Qwen не совпадают.";
    }
    if (!consistentCoverage(semantic, decisions, pending, complete)) {
      issue ||= "Покрытие Qwen не совпадает со списком сопоставлений. Нужна ручная сверка.";
    }
    if (unchecked.length && !report.invalid) {
      reportNote = `Сверено ${report.checked} из ${report.total} фрагментов отчёта.`;
    }
    const waiting = awaitingReport(execution, report, decisions, pending);
    for (const item of decisions) {
      if (waiting.has(item.source) || (complete && unchecked.length && item.verdict !== "context")) provisional.add(item.source);
    }
  }
  const warning = report.invalid ? "Данные о проверке отчёта не согласуются с его фрагментами."
    : "Сопоставление с отчётом предварительное.";
  return {
    rules, decisions, unreviewed, pending, unchecked, reportNote,
    issue: issue || (report.invalid || provisional.size ? warning : ""),
    matchIssue: item => issue || (provisional.has(item.source) ? warning : ""),
  };
}

function render(job) {
  const { findings, coverage, execution, calculations } = job.result;
  fragments.clear();
  documents.clear();
  const archive = job.documents.some((doc) => doc.id === "contract");
  for (const original of job.documents) {
    const doc = archive && original.id === "report"
      ? { ...original, role: typesByKey.get("report").archiveLabel } : original;
    documents.set(doc.id, doc);
    for (const part of doc.content) {
      for (const fragment of [part, ...(part.cells || [])]) {
        fragments.set(fragment.id, { doc, part: fragment });
      }
    }
  }
  const isQwen = execution.source === "qwen";
  const paired = job.result.retrieval?.review;
  if (isQwen || paired) jobMode = "qwen";
  const review = reviewData(job);
  const canRetry = job.status === "partial";
  const partial = canRetry || Boolean(review.issue);
  const semantic = coverage.semantic;
  const processed = isQwen && !review.issue && Number.isInteger(semantic?.processed) && Number.isInteger(semantic.required)
    ? `${semantic.processed} из ${semantic.required} фрагментов заявки и ТЗ` : "";
  $("#result-title").textContent = partial ? "Частичный отчёт" : "Результат проверки";
  $("#partial-retry").hidden = !canRetry;
  const partialNote = $("#partial-note");
  const reason = typeof execution.reason === "string" ? execution.reason.trim() : "";
  const message = canRetry ? reason.replace(/\s*Повторите проверку\.$/, "") : reason;
  partialNote.textContent = partial ? [
    review.issue, message || (!review.issue && "Qwen не завершила сверку."), processed && `Обработано ${processed}.`, review.reportNote,
  ].filter(Boolean).join(" ") : "";
  partialNote.hidden = !partial;
  $("#download-result").href = `${jobPath()}/result.json`;
  $("#result-action-error").hidden = true;
  $("#result-source").textContent = !isQwen ? "Проверка по правилам на этом компьютере (CPU)"
    : partial && !review.decisions.length ? "Только результаты по правилам" : "Локальные правила и Qwen";
  if (paired) {
    $("#result-source").textContent = paired.status === "complete"
      ? "Локальные правила и сравнение фрагментов с Qwen"
      : "Локальные правила · сравнение с Qwen не завершено";
  }
  const metrics = [];
  if (Number.isInteger(execution.steps)) metrics.push("Шагов Qwen - " + execution.steps);
  if (Number.isInteger(execution.tool_calls)) metrics.push("Вызовов инструментов - " + execution.tool_calls);
  $("#execution").hidden = isQwen && !metrics.length;
  $("#execution").textContent = isQwen
    ? metrics.join(" · ")
    : "Правила учитывают только явно указанные данные. Если в разделе «Ручная сверка» есть замечания, откройте ссылки и сравните фрагменты с оригиналами. Отдельно проверьте, выполнены ли работы и имеют ли документы юридическую силу.";
  const sorted = [...findings].sort((a, b) => ["high", "medium", "low"].indexOf(a.severity) -
    ["high", "medium", "low"].indexOf(b.severity));
  const manual = sorted.filter((item) => item.type === "manual");
  const confirmed = sorted.filter((item) => item.type !== "manual");
  const { unreviewed } = review;
  const summary = [`Найдено расхождений - ${confirmed.length}`, `Замечаний для ручной сверки - ${manual.length}`];
  if (unreviewed.size) summary.push(`Фрагментов с неполной сверкой - ${unreviewed.size}`);
  if (review.reportNote) summary.push(review.reportNote);
  if (processed) {
    const manualNote = Number.isInteger(semantic.manual) ? `, из них для ручной сверки - ${semantic.manual}` : "";
    summary.push("Qwen обработала " + processed + manualNote);
  }
  $("#result-summary").textContent = summary.join(" · ");
  $("#findings").replaceChildren(
    findingsGroup("Расхождения", confirmed, "Аудитор не нашёл расхождений в проверенных данных."),
    findingsGroup("Ручная сверка", manual, "Замечаний нет. Это не значит, что аудитор проверил все фрагменты."),
  );
  $("#calculations").replaceChildren(...(calculations.length ? calculations.map((item) => {
    const row = element("div", undefined, "detail-item");
    row.append(element("h3", calculationTitle(item)), calculation(item), sourceLinks(item.sources));
    return row;
  }) : [element("p", "Аудитор не нашёл сумм, которые можно пересчитать.", "detail-item")]));
  $("#documents").replaceChildren(...Array.from(documents.values(), (doc) => {
    const row = element("div", undefined, "detail-item");
    row.append(evidenceLink({ doc }), element("p", `${doc.role} · фрагментов - ${doc.fragments}` +
      (doc.ocr_pages.length ? ` · распознавание на стр. ${doc.ocr_pages.join(", ")}` : ""), "hint"));
    if (doc.unverified_raster_pages?.length) {
      row.append(element("p", `Сверьте изображения в оригинале на стр. ${doc.unverified_raster_pages.join(", ")}.`));
    }
    return row;
  }));
  $("#unreviewed-section").hidden = !unreviewed.size;
  $("#unreviewed").replaceChildren(
    element("p", "По этим фрагментам не все проверки дали результат. Откройте ссылки и сверьте текст с оригиналами.", "hint"),
    sourceLinks(unreviewed),
  );
  window.renderReview(job, review);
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
