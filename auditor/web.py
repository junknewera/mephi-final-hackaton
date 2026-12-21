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
    MAX_FILE,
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
DEMO_NAMES = {role: role + suffix for role, (_, suffix) in ROLES.items()}
SESSION_TTL = 3600
MAX_JOBS = 6
ARCHIVE_HINT = (
    "Для сверки по архиву МЭЦ подготовьте заявку и ТЗ в DOCX, "
    "калькуляцию в XLSX и один отчёт в PDF."
)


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
        MAX_CONTENT_LENGTH=len(ROLES) * MAX_FILE + 256 * 1024,
        MAX_FORM_PARTS=12,
        MAX_FORM_MEMORY_SIZE=256 * 1024,
        TRUSTED_HOSTS=["127.0.0.1", "localhost"],
    )
    jobs = {}
    lock = Lock()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audit")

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
            for role, (name, data) in job.files.items():
                with lock:
                    job.phase = f"Чтение документа · {ROLES[role][0]}"
                try:
                    docs[role] = load_document(role, name, data, page_ocr=page_ocr)
                except DocumentError as error:
                    raise DocumentError(
                        f"{ROLES[role][0]} «{name}». {error}"
                    ) from error

            def progress(step):
                with lock:
                    job.phase = "Проверка документов с Qwen"
                    job.progress = step

            if job.mode == "qwen":
                result = run_audit(docs, model_factory(), progress, app.logger.warning)
            else:
                from .rules import run_rules

                with lock:
                    job.phase = "Сверка по локальным правилам"
                result = run_rules(docs)
            with lock:
                job.documents = docs
                job.result = result
                partial = result["execution"].get("status") == "partial"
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
            "Слишком большой комплект или запрос."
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
        return jsonify(qwen=qwen_enabled, local_ocr=ocr_address is not None, demo=demo)

    @app.post("/api/jobs")
    def start():
        variant = request.form.get("example")
        mode = request.form.get("mode", "rules")
        ocr = request.form.get("ocr", "tesseract")
        if mode not in {"rules", "qwen"}:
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
            files = {}
            if not set(REQUIRED_ROLES) <= set(request.files) <= ROLES.keys():
                abort(400, f"Загрузите четыре обязательных файла. {ARCHIVE_HINT}")
            for role, (label, suffix) in ROLES.items():
                entries = request.files.getlist(role)
                if role not in REQUIRED_ROLES and (
                    not entries or (len(entries) == 1 and entries[0].filename == "")
                ):
                    continue
                if role not in REQUIRED_ROLES and mode != "rules":
                    abort(
                        400,
                        "Первичные документы проверяются в режиме локальных правил.",
                    )
                filename = entries[0].filename if len(entries) == 1 else None
                if not filename or not filename.lower().endswith(suffix):
                    abort(400, f"{label}. Выберите один файл {suffix}. {ARCHIVE_HINT}")
                name = re.split(r"[/\\]", filename)[-1][:230]
                data = entries[0].stream.read(MAX_FILE + 1)
                if len(data) > MAX_FILE:
                    abort(413, f"{label} «{name}» превышает 12 МиБ.")
                if not data:
                    abort(400, f"{label} «{name}» пуст.")
                files[role] = name, data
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
