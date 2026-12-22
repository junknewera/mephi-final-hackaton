#!/usr/bin/env bash
# Запуск локального поиска. Загрузка весов требуется только при первой установке.
set -euo pipefail
cd "$(dirname "$0")"
model=${1:-pplx}
build=0
qwen=0
tables=0
for flag in "${@:2}"; do
  case "$flag" in
    --build) build=1 ;;
    --qwen) qwen=1 ;;
    --tables) tables=1 ;;
    *) echo "Неизвестный параметр $flag" >&2; exit 2 ;;
  esac
done
grid_semantics=${AUDIT_GRID_SEMANTICS-1}
grid_recheck=${AUDIT_GRID_RECHECK-1}
if [[ $grid_semantics != [01] || $grid_recheck != [01] ]]; then
  echo 'AUDIT_GRID_SEMANTICS и AUDIT_GRID_RECHECK принимают только 0 или 1.' >&2
  exit 2
fi
case "$model" in
  pplx)
    repo=tss-deposium/pplx-embed-v1-0.6b-onnx-int8-standard
    revision=4efb5a7b7ca171b619fadb33ed1f978e4b367689
    weights=b514c342c20aec2431ea213bde1a03083e117ac3b6e77ba6eee57cac8b79cd29
    tokenizer=db86c3db621fcbcb43e5dd8981d46a9b30b715a41ce8994a9420ec5c8c3797d3 ;;
  multilingual-e5-small)
    repo=Xenova/multilingual-e5-small
    revision=761b726dd34fb83930e26aab4e9ac3899aa1fa78
    weights=f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193
    tokenizer=0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39 ;;
  *) echo 'Выберите pplx или multilingual-e5-small' >&2; exit 2 ;;
esac
cache="${XDG_CACHE_HOME:-$HOME/.cache}/mephi-audit/$model"
mkdir -p "$cache"
download_weight() {
  local source=${3:-$repo} commit=${4:-$revision} dir=${5:-$cache}
  mkdir -p "$dir"
  local url="https://huggingface.co/$source/resolve/$commit/$1"
  if [[ $source == https://* ]]; then url="$source/$commit/$1";fi
  local file="$dir/${1##*/}"
  if [[ -f "$file" ]] && echo "$2  $file" |sha256sum --quiet -c -;then return;fi
  curl -fsSL --retry 2 "$url" -o "$file.part"
  echo "$2  $file.part" |sha256sum --quiet -c -
  mv "$file.part" "$file"
}
download_weight tokenizer.json "$tokenizer"
download_weight onnx/model_quantized.onnx "$weights"
extra=()
weights_dir="/weights/$model"
tag=mephi-final-auditor:search-127
if ((tables)); then
  root="${cache%/*}/tables"
  download_weight onnx/model.onnx 5be82ec9d157814ea8616588398d7baec17aed0780b870f7adf24b280ee1b5aa \
    Xenova/table-transformer-detection 187ac355617c8fee3d69c00d461ecf8eb8a4a5b7 "$root/detection"
  download_weight onnx/model.onnx 2c90a63298df61006a45267932f47b345a8b104ce53fd504eacf11aee3c05a41 \
    Xenova/table-transformer-structure-recognition 5387550de655512721e1b88e4e42117001ba4813 "$root/structure-recognition"
  download_weight onnx/PP-OCRv5/rec/eslav_PP-OCRv5_rec_mobile.onnx \
    08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab \
    https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve v3.10.0 "$root"
  extra=(-e AUDIT_TABLES_DIR=/models -e AUDIT_NUMERIC_OCR=/models/eslav_PP-OCRv5_rec_mobile.onnx -v "$root:/models:ro")
  if [[ "$model" == multilingual-e5-small ]]; then
    extra+=(-e "AUDIT_GRID_ENCODER=$weights_dir")
  fi
  tag=mephi-final-auditor:tables-127
fi
if ! docker image inspect "$tag" >/dev/null 2>&1 || ((build));then
    docker build --pull=false -t mephi-final-auditor:search-base-127 .
    docker build --pull=false -t "$tag" - <<'DOCKER'
FROM mephi-final-auditor:search-base-127
USER root
RUN uv pip install --system --no-cache --only-binary :all: onnxruntime==1.32.0 tokenizers==0.23.3 numpy==2.5.3
USER 10001:10001
DOCKER
fi
port=18194
if ((tables)); then port=18199;fi
network=(-p "127.0.0.1:$port:8080")
command=()
if ((qwen)); then
  network=(--network host -e "QWEN_BASE_URL=${QWEN_BASE_URL:-http://127.0.0.1:8080/v1}"
           -e "QWEN_MODEL=${QWEN_MODEL:-Qwen3.5-4B-Q4_K_M}")
  command=(gunicorn 'auditor.web:create_app()' --bind 127.0.0.1:18195 --workers 1
           --threads 4 --worker-tmp-dir /tmp --no-control-socket)
  echo 'Откройте http://127.0.0.1:18195/'
else
  echo "Откройте http://127.0.0.1:$port/"
fi
docker run --rm --pull=never --user "$(id -u):$(id -g)" "${network[@]}" "${extra[@]}" \
  -v "$cache:$weights_dir:ro" -e "AUDIT_EMBEDDINGS_DIR=$weights_dir" \
  -e "AUDIT_GRID_SEMANTICS=$grid_semantics" -e "AUDIT_GRID_RECHECK=$grid_recheck" \
  -e TOKENIZERS_PARALLELISM=false -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=3 "$tag" "${command[@]}"
