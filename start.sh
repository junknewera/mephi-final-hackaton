#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
port=${PORT:-18203}
if [[ ! "$port" =~ ^[0-9]{1,5}$ ]] || ((10#$port < 1 || 10#$port > 65535)); then
  echo 'Укажите свободный TCP-порт от 1 до 65535.' >&2
  exit 2
fi
docker version --format '{{.Server.Version}}' >/dev/null
profile=${1:-auto}
arch=$(docker version --format '{{.Server.Arch}}')
if [[ "$profile" = auto ]]; then
  profile=basic
  if [[ "$arch" = arm64 && -f offline/auditor.tar ]]; then profile=offline; fi
fi
args=()
case "$profile" in
  basic)
    image=mephi-final-auditor:cpu
    docker build --pull=false -t "$image" .
    ;;
  full)
    echo 'Установка и запуск моделей для таблиц. После установки откройте http://127.0.0.1:18199/'
    exec bash search.sh multilingual-e5-small --tables --build
    ;;
  offline)
    if [[ "$arch" != arm64 || ! -f offline/auditor.tar ]]; then
      echo 'Нужны Docker Linux ARM64 и полный архив. Для сборки из исходников выполните bash start.sh basic.' >&2
      exit 2
    fi
    (cd offline && sha256sum --quiet -c weights.sha256)
    image=mephi-final-auditor:audit129-rc3
    if ! docker image inspect "$image" >/dev/null 2>&1; then
      docker image load --input offline/auditor.tar
    fi
    actual=$(docker image inspect --format '{{.Id}}' "$image")
    if [[ "$actual" != "$(cat validation/scans/image.txt)" && "$actual" != sha256:d639ef791344f71512891c7590b3252f546ec4701a35e87d319af49e77b4ad5a ]]; then
      echo 'Под этим тегом установлен другой образ. Используйте отдельное окружение Docker.' >&2
      exit 1
    fi
    args=(--user "$(id -u):$(id -g)" -v "$PWD/offline/models:/models:ro" -v "$PWD/offline/e5:/vectors/multilingual-e5-small:ro"
      -e AUDIT_TABLES_DIR=/models -e AUDIT_NUMERIC_OCR=/models/eslav.onnx
      -e AUDIT_GRID_ENCODER=/vectors/multilingual-e5-small -e AUDIT_EMBEDDINGS_DIR=/vectors/multilingual-e5-small
      -e AUDIT_GRID_SEMANTICS=1 -e AUDIT_GRID_RECHECK=1 -e TOKENIZERS_PARALLELISM=false
      -e OMP_NUM_THREADS=3 -e OPENBLAS_NUM_THREADS=1)
    ;;
  *) echo 'Доступные варианты запуска - basic, full, offline.' >&2; exit 2 ;;
esac
echo "Откройте http://127.0.0.1:$port/ после запуска Gunicorn. Для остановки нажмите Ctrl+C."
exec docker run --rm --pull=never -p "127.0.0.1:$port:8080" "${args[@]}" "$image"
