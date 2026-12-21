#!/usr/bin/env bash
set -euo pipefail
umask 077

if (( $# < 3 || $# > 4 )); then
    echo "Использование: bash examples/benchmark/run-offline.sh КАТАЛОГ_КОМПЛЕКТОВ ОБРАЗ БАЗОВЫЙ_SHA [--extract-only]" >&2
    exit 2
fi
packs="$(realpath -e -- "$1")"
image="$(docker image inspect --format '{{.Id}}' "$2")"
base_sha="$3"
shift 3

snapshot="$(mktemp -d)"
trap 'rm -r -- "$snapshot"' EXIT
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
mkdir -p "$snapshot/examples/benchmark" "$snapshot/packs"
cp -- examples/benchmark/{corpus.py,evaluate.py,generate.py,expected.json} "$snapshot/examples/benchmark/"
while IFS= read -r -d '' file; do
    cp --parents -- "$file" "$snapshot/"
done < <(rg --files -0 auditor -g '*.py' -g '!.env' -g '!.env.*')

shopt -s nullglob
for folder in "$packs"/[0-9][0-9]; do
    [[ -d "$folder" && ! -L "$folder" ]] || continue
    target="$snapshot/packs/${folder##*/}"
    mkdir -- "$target"
    for filename in application.docx specification.docx budget.xlsx report.pdf act.pdf invoice.pdf upd.pdf payment.pdf; do
        src="$folder/$filename"
        if [[ -L "$src" ]]; then
            echo "Символическая ссылка вместо документа: ${folder##*/}/$filename" >&2
            exit 2
        fi
        if [[ -f "$src" ]]; then
            cp -- "$src" "$target/"
        fi
    done
done

docker run --rm --pull=never --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$snapshot,dst=/benchmark,readonly" \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m --workdir /benchmark \
    --env PYTHONDONTWRITEBYTECODE=1 --entrypoint python "$image" \
    -m examples.benchmark.evaluate run --packs /benchmark/packs --image "$image" \
    --base-sha "$base_sha" "$@"
