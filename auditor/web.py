import io
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import uuid4

from flask import Flask, abort, jsonify, request, send_file

from .agent import AuditError, Qwen, run_audit
from .documents import MAX_FILE, ROLES, Document, DocumentError, load_document
from .reference import run_reference

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
EXAMPLE_NAMES = {
    "application": "Заявка.docx",
    "specification": "Техническое задание.docx",
    "budget": "Калькуляция.xlsx",
    "report": "Итоговый отчёт.pdf",
}
SESSION_TTL = 3600
MAX_JOBS = 6
ARCHIVE_HINT = (
    "Для сверки по архиву МЭЦ подготовьте заявку и ТЗ в DOCX, "
    "калькуляцию в XLSX и один отчёт в PDF."
)


@dataclass
class Job:
    files: dict[str, tuple[str, bytes]]
    example: str | None = None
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
        if self.status == "done":
            value.update(
                result=self.result,
                documents=[doc.public() for doc in self.documents.values()],
            )
        if self.status == "failed":
            value["error"] = self.error
        return value


def create_app(model_factory=Qwen.from_env):
    app = Flask(__name__)
    app.config.update(
        MAX_CONTENT_LENGTH=4 * MAX_FILE + 256 * 1024,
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
            job.status in {"done", "failed"} and monotonic() - job.changed > SESSION_TTL
        ):
            jobs.pop(job_id, None)
            abort(404, "Проверка больше недоступна.")
        return job

    def execute(job):
        with lock:
            job.status = "running"
        try:
            docs = {}
            for role, (name, data) in job.files.items():
                with lock:
                    job.phase = f"Чтение документа · {ROLES[role][0]}"
                try:
                    docs[role] = load_document(role, name, data)
                except DocumentError as error:
                    raise DocumentError(f"{ROLES[role][0]} «{name}». {error}") from error

            def progress(step):
                with lock:
                    job.phase = "Проверка документов с Qwen"
                    job.progress = step

            if job.example is None:
                result = run_audit(docs, model_factory(), progress, app.logger.warning)
            else:
                with lock:
                    job.phase = "Проверка локального сценария"
                result = run_reference(docs, job.example)
            with lock:
                job.documents = docs
                job.result = result
                job.phase = "Проверка завершена"
                job.status = "done"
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

    @app.post("/api/jobs")
    def start():
        variant = request.form.get("example")
        if variant is not None:
            if variant not in {"sample", "corrected"} or request.files:
                abort(400, "Выберите один синтетический комплект.")
            files = {
                role: (name, (EXAMPLES / variant / name).read_bytes())
                for role, name in EXAMPLE_NAMES.items()
            }
        else:
            files = {}
            if set(request.files) != set(ROLES):
                abort(400, f"Загрузите ровно четыре файла. {ARCHIVE_HINT}")
            for role, (label, suffix) in ROLES.items():
                entries = request.files.getlist(role)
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
        job = Job(files, example=variant)
        with lock:
            for job_id, item in list(jobs.items()):
                if (
                    item.status in {"done", "failed"}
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

    @app.post("/api/jobs/<job_id>/release")
    def release(job_id):
        with lock:
            job = get_job(job_id)
            if job.status not in {"done", "failed"}:
                abort(409, "Место можно освободить после завершения проверки.")
            del jobs[job_id]
            return "", 204

    @app.post("/api/jobs/<job_id>/retry")
    def retry(job_id):
        with lock:
            job = get_job(job_id)
            if job.status != "failed":
                abort(409, "Повтор доступен после прерванной проверки.")
            schedule(job)
            return jsonify(job.state()), 202

    @app.get("/api/jobs/<job_id>/documents/<role>")
    def original(job_id, role):
        with lock:
            job = get_job(job_id)
            if job.status != "done" or role not in job.files:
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
                job.status != "done"
                or role not in job.documents
                or page not in job.documents[role].scans
            ):
                abort(404, "Изображение страницы недоступно.")
            data = job.documents[role].scans[page]
        return send_file(io.BytesIO(data), mimetype="image/png")

    return app
