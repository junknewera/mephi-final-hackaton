#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -f "$tmp/run" "$tmp/p-matrix" "$tmp/p-metrics"; rmdir "$tmp"' EXIT
docker run --rm --pull=never --network none \
  -v "$PWD:/new:ro" -v "$PWD/verify.py:/app/verify.py:ro" \
  --entrypoint python "${1:-mephi-final-auditor:cpu}" -B verify.py std hold arc > "$tmp/run"
test "$(wc -l < "$tmp/run")" = 409
jq -c 'select(.case|startswith("archive")|not)' "$tmp/run" > "$tmp/p-matrix"
work="$tmp"
id=p
jq -s '
def test: .case[0:-5];
def packed: [.calc[]|select(.[0]=="budget_product" or .[0]=="budget_total")|[.[0],(.[1]|tonumber),(.[2]|tonumber)]];
def correct:
 if test=="standard-01" then .codes==[] and packed==[["budget_product",8700,8700],["budget_product",14400,14400],["budget_product",3600,3600],["budget_total",26700,26700]]
 elif test=="standard-02" then .codes==["budget_total"] and packed==[["budget_product",10000,10000],["budget_product",18000,18000],["budget_total",28000,28600]]
 elif test=="standard-03" then .codes==["budget_product"] and packed==[["budget_product",9000,9000],["budget_product",11550,11950],["budget_product",6000,6000],["budget_total",26950,26950]]
 elif test=="hold-01" then .codes==[] and packed==[["budget_product",11900,11900],["budget_product",6900,6900],["budget_total",18800,18800]]
 elif test=="hold-02" then .codes==["budget_product"] and packed==[["budget_product",5003,5003],["budget_product",10082.40,10802.40],["budget_product",3300.75,3300.75],["budget_total",19106.15,19106.15]]
 else false end;
group_by(test) |map({case:(.[0]|test),count:length,done:map(select(.status=="done"))|length,verified:map(select(correct))|length,manual:map(.manual|length)|add,links:map(.refs)|add,codes:map(.codes)|unique,failed_example:(map(select(correct|not))|map(.case)|first)})
' "$work/$id-matrix" > "$work/$id-metrics"
jq -c '.[]' "$work/$id-metrics"
jq -c 'select(.case|startswith("archive"))|{case,codes,manual,operations,reasons}' "$tmp/run"
jq -e 'length==5 and all(.[]; .count==81 and .done==81 and .verified==81)' "$tmp/p-metrics" >/dev/null
jq -es '[.[]|select(.case|startswith("archive"))|.codes] == [[],[],["contract_ref"],["act_financial"]]' "$tmp/run" >/dev/null
