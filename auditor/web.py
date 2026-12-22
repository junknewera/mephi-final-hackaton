import io
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import uuid4

from flask import Flask, abort, jsonify, request, send_file

from .agent import AuditError, Qwen, qwen_endpoint, run_audit
from .documents import (
    ALLOWED_SUFFIXES,
    ARCHIVE_ROLES,
    MAX_FILE,
    PRIMARY_ROLES,
    REQUIRED_ROLES,
    ROLES,
    Document,
    DocumentError,
    load_document,
)
from .page_ocr import OCRSession, local_address

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
EXAMPLE_NAMES = {
    "application": "Заявка.docx",
    "specification": "Техническое задание.docx",
    "budget": "Калькуляция.xlsx",
    "report": "Итоговый отчёт.pdf",
}
DEMO_IDS = ("05", "06")
RESULT_STATUSES = {"done", "partial"}
TERMINAL_STATUSES = {*RESULT_STATUSES, "failed"}
DEMO_ROOT = EXAMPLES / "benchmark" / "demo"
DEMO_NAMES = {role: role + ROLES[role][1] for role in (*REQUIRED_ROLES, *PRIMARY_ROLES)}
SESSION_TTL = 3600
MAX_JOBS = 6
MAX_UPLOAD = 96 * 1024**2


def role_label(role, archive):
    if archive and role == "report":
        return "Содержательный отчёт"
    return ROLES[role][0]


def read_upload(mode):
    roles = set(request.files)
    if not roles <= ROLES.keys():
        abort(400, "Неизвестный тип документа. Проверьте названия полей загрузки.")
    required = roles.difference(PRIMARY_ROLES)
    if required == set(ARCHIVE_ROLES):
        if mode != "rules":
            abort(400, "Для сверки договора и отчётов отключите Qwen.")
        order = ARCHIVE_ROLES
    elif required == set(REQUIRED_ROLES):
        order = REQUIRED_ROLES
    else:
        abort(
            400,
            "Выберите один комплект. Нужны заявка, ТЗ, калькуляция и итоговый отчёт "
            "либо договор, финансовый и содержательный отчёты.",
        )

    files = {}
    total = 0
    for role in (*order, *PRIMARY_ROLES):
        if role not in roles:
            continue
        label = role_label(role, order == ARCHIVE_ROLES)
        entries = request.files.getlist(role)
        if len(entries) != 1:
            abort(400, f"{label}. Выберите только один файл этого типа.")
        entry = entries[0]
        if role in PRIMARY_ROLES:
            if entry.filename == "" and not entry.stream.read(1):
                continue
            if mode != "rules":
                abort(400, "Для проверки первичных документов отключите Qwen.")
        name = re.split(r"[/\\]", entry.filename or "")[-1]
        suffix = Path(name).suffix
        if suffix.lower() not in ALLOWED_SUFFIXES[role]:
            formats = ", ".join(ALLOWED_SUFFIXES[role])
            abort(400, f"{label}. Выберите файл одного из форматов {formats}.")
        if len(name) > 230:
            name = name[: 230 - len(suffix)] + suffix
        data = entry.stream.read(MAX_FILE + 1)
        if not data:
            abort(400, f"{label} «{name}» пуст.")
        if len(data) > MAX_FILE:
            abort(413, f"{label} «{name}» превышает 20 МиБ.")
        total += len(data)
        if total > MAX_UPLOAD:
            abort(413, "Общий размер файлов превышает 96 МиБ.")
        files[role] = name, data
    return files


@dataclass
class Job:
    files: dict[str, tuple[str, bytes]]
    mode: str = "rules"
    local_ocr: bool = False
    id: str = field(default_factory=lambda: uuid4().hex)
    status: str = "queued"
    changed: float = field(default_factory=monotonic)
    phase: str = "В очереди"
    progress: dict = field(default_factory=dict)
    error: str | None = None
    result: dict | None = None
    documents: dict[str, Document] = field(default_factory=dict)

    def state(self):
        value = {
            "id": self.id,
            "status": self.status,
            "phase": self.phase,
            "progress": self.progress,
        }
        if self.status in RESULT_STATUSES:
            value.update(
                result=self.result,
                documents=[doc.public() for doc in self.documents.values()],
            )
        if self.status == "failed":
            value["error"] = self.error
        return value


def create_app(model_factory=None):
    app = Flask(__name__)
    qwen_enabled = (
        model_factory is not None
        or qwen_endpoint(os.getenv("QWEN_BASE_URL", "").strip()) is not None
    )
    model_factory = model_factory or Qwen.from_env
    ocr_url = os.getenv("OCR_LOCAL_URL", "")
    ocr_address = local_address(ocr_url)
    if ocr_url and ocr_address is None:
        app.logger.warning("OCR_LOCAL_URL отклонён. Доступен Tesseract.")
    app.config.update(
        MAX_CONTENT_LENGTH=MAX_UPLOAD + 256 * 1024,  # multipart headers and fields
        MAX_FORM_PARTS=12,
        MAX_FORM_MEMORY_SIZE=256 * 1024,
        TRUSTED_HOSTS=["127.0.0.1", "localhost"],
    )
    jobs = {}
    lock = Lock()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audit")

    search_path = os.getenv("AUDIT_EMBEDDINGS_DIR", "").strip()
    can_compare = qwen_enabled and bool(search_path)
    encoder = None

    def get_encoder():
        nonlocal encoder
        if encoder is None:
            from .retrieval import Encoder

            encoder = Encoder(search_path)
        return encoder

    def get_job(job_id):
        job = jobs.get(job_id)
        if job is None or (
            job.status in TERMINAL_STATUSES and monotonic() - job.changed > SESSION_TTL
        ):
            jobs.pop(job_id, None)
            abort(404, "Проверка больше недоступна.")
        return job

    def execute(job):
        with lock:
            job.status = "running"
        try:
            page_ocr = (
                OCRSession(ocr_address) if job.local_ocr and ocr_address else None
            )
            docs = {}
            archive = job.mode == "rules" and set(ARCHIVE_ROLES) <= job.files.keys()
            for role, (name, data) in job.files.items():
                label = role_label(role, archive)
                with lock:
                    job.phase = f"Чтение документа · {label}"
                try:
                    if archive:
                        docs[role] = load_document(
                            role, name, data, page_ocr=page_ocr, archive=True
                        )
                    else:
                        docs[role] = load_document(role, name, data, page_ocr=page_ocr)
                except DocumentError as error:
                    raise DocumentError(f"{label} «{name}». {error}") from error

            def progress(step):
                with lock:
                    job.phase = "Проверка документов с Qwen"
                    job.progress = step

            if job.mode == "qwen":
                result = run_audit(
                    docs,
                    model_factory(),
                    progress,
                    app.logger.warning,
                    strategy="checklist",
                )
            elif archive:
                from .archive import run_archive

                with lock:
                    job.phase = "Сверка договора и отчётов"
                result = run_archive(docs)
            else:
                from .rules import run_rules

                with lock:
                    job.phase = "Сверка по локальным правилам"
                result = run_rules(docs)
            if search_path and not archive:
                with lock:
                    job.phase = "Поиск похожих фрагментов в отчёте"
                try:
                    from .retrieval import search_candidates

                    result["retrieval"] = search_candidates(docs, get_encoder)
                except Exception:  # noqa: BLE001 - optional native runtime errors must not discard the audit
                    app.logger.warning("Локальный поиск недоступен.")
                    result["retrieval"] = {"status": "unavailable", "rows": []}
            if job.mode == "pairs":
                from .pair_review import compare_candidates

                with lock:
                    job.phase = "Qwen сравнивает найденные фрагменты"
                search = result["retrieval"]
                search["review"] = compare_candidates(
                    docs, search, model_factory, progress
                )
            with lock:
                job.documents = docs
                job.result = result
                partial = result["execution"].get("status") == "partial"
                if (
                    job.mode == "pairs"
                    and result["retrieval"]["review"]["status"] != "complete"
                ):
                    partial = True
                    result["execution"]["reason"] = (
                        "Сравнение фрагментов с Qwen неполное. Результаты локальных правил сохранены."
                    )
                job.phase = "Частичный отчёт" if partial else "Проверка завершена"
                job.status = "partial" if partial else "done"
                job.changed = monotonic()
        except (AuditError, DocumentError, ValueError) as error:
            fail(job, str(error))
        except Exception:
            app.logger.exception("Audit job failed")
            fail(job, "Проверка прервалась. Попробуйте ещё раз.")

    def fail(job, message):
        with lock:
            job.error = message
            job.result = None
            job.documents = {}
            job.phase = "Проверка прервалась"
            job.status = "failed"
            job.changed = monotonic()

    def schedule(job):
        if sum(item.status in {"queued", "running"} for item in jobs.values()) >= 2:
            abort(429, "Очередь занята. Попробуйте после завершения текущей проверки.")
        job.status = "queued"
        job.phase = "В очереди"
        job.error = None
        job.progress = {}
        job.changed = monotonic()
        executor.submit(execute, job)

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.before_request
    def same_origin():
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"} or (
                origin and origin != request.host_url.rstrip("/")
            ):
                abort(403, "Запрос должен исходить из локальной страницы.")

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(409)
    @app.errorhandler(413)
    @app.errorhandler(429)
    def http_error(error):
        message = (
            "Слишком большой запрос. Загрузите до 96 МиБ за одну проверку."
            if error.code == 413 and error.description == type(error).description
            else error.description
        )
        return jsonify(error=message), error.code

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/options")
    def options():
        demo = [
            variant
            for variant in DEMO_IDS
            if all(
                (DEMO_ROOT / variant / DEMO_NAMES[role]).is_file()
                for role in REQUIRED_ROLES
            )
        ]
        return jsonify(
            qwen=qwen_enabled,
            local_ocr=ocr_address is not None,
            demo=demo,
            pair_review=can_compare,
        )

    @app.post("/api/jobs")
    def start():
        variant = request.form.get("example")
        mode = request.form.get("mode", "rules")
        ocr = request.form.get("ocr", "tesseract")
        if mode == "pairs" and not can_compare:
            abort(400, "Для сравнения фрагментов нужны локальный поиск и Qwen.")
        if mode not in {"rules", "qwen", "pairs"}:
            abort(400, "Выберите проверку по правилам или с Qwen.")
        if mode == "qwen" and not qwen_enabled:
            abort(400, "Аудит с Qwen выключен. Выберите локальную проверку.")
        if variant is not None:
            if (
                variant not in {"sample", "corrected", *DEMO_IDS}
                or request.files
                or (variant in DEMO_IDS and "mode" in request.form)
                or "ocr" in request.form
            ):
                abort(400, "Выберите один синтетический комплект.")
            root = (DEMO_ROOT if variant in DEMO_IDS else EXAMPLES) / variant
            names = DEMO_NAMES if variant in DEMO_IDS else EXAMPLE_NAMES
            files = {
                role: (name, (root / name).read_bytes())
                for role, name in names.items()
                if (root / name).is_file()
            }
            if not set(REQUIRED_ROLES) <= files.keys():
                abort(404, "Этот синтетический комплект отсутствует в поставке.")
        else:
            if ocr not in {"tesseract", "local"}:
                abort(400, "Выберите Tesseract или настроенный локальный OCR.")
            if ocr == "local" and (ocr_address is None or mode != "rules"):
                abort(
                    400,
                    "Локальный HTTP OCR доступен в режиме правил после настройки сервера.",
                )
            files = read_upload(mode)
        job = Job(files, mode=mode, local_ocr=ocr == "local")
        with lock:
            for job_id, item in list(jobs.items()):
                if (
                    item.status in TERMINAL_STATUSES
                    and monotonic() - item.changed > SESSION_TTL
                ):
                    del jobs[job_id]
            if len(jobs) >= MAX_JOBS:
                abort(
                    429,
                    "Хранилище результатов заполнено. Сохраните отчёт и освободите место "
                    "через POST /api/jobs/<id>/release. Порядок действий описан в README.",
                )
            schedule(job)
            jobs[job.id] = job
            return jsonify(job.state()), 202

    @app.get("/api/jobs/<job_id>")
    def status(job_id):
        with lock:
            return jsonify(get_job(job_id).state())

    @app.get("/api/jobs/<job_id>/result.json")
    def download_result(job_id):
        with lock:
            job = get_job(job_id)
            if job.status not in RESULT_STATUSES:
                abort(409, "Отчёт ещё недоступен.")
            state = job.state()
        response = jsonify(state)
        response.headers.set(
            "Content-Disposition", "attachment", filename=f"audit-{job_id}.json"
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/api/jobs/<job_id>/release")
    def release(job_id):
        with lock:
            job = get_job(job_id)
            if job.status not in TERMINAL_STATUSES:
                abort(409, "Место можно освободить после завершения проверки.")
            del jobs[job_id]
            return "", 204

    @app.post("/api/jobs/<job_id>/retry")
    def retry(job_id):
        with lock:
            job = get_job(job_id)
            if job.status not in {"failed", "partial"}:
                abort(409, "Повтор доступен после прерванной проверки.")
            schedule(job)
            return jsonify(job.state()), 202

    @app.get("/api/jobs/<job_id>/documents/<role>")
    def original(job_id, role):
        with lock:
            job = get_job(job_id)
            if job.status not in RESULT_STATUSES or role not in job.files:
                abort(404, "Документ недоступен.")
            name, data = job.files[role]
        return send_file(
            io.BytesIO(data),
            as_attachment=True,
            download_name=name,
            mimetype="application/octet-stream",
        )

    @app.get("/api/jobs/<job_id>/scan/<role>/<int:page>")
    def scan(job_id, role, page):
        with lock:
            job = get_job(job_id)
            if (
                job.status not in RESULT_STATUSES
                or role not in job.documents
                or page not in job.documents[role].scans
            ):
                abort(404, "Изображение страницы недоступно.")
            data = job.documents[role].scans[page]
        return send_file(io.BytesIO(data), mimetype="image/png")

    return app
