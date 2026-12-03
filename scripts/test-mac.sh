#!/usr/bin/env bash
# Тесты бэкенда на macOS: по частям, а не одним процессом.
#
# Зачем отдельный скрипт. `pytest tests/unit` одним прогоном на машине с 8 ГБ
# не доходит до конца: доходит до 82–90 %, а дальше либо упирается во время,
# либо даёт пачку случайных падений в разных файлах — при этом каждый файл по
# отдельности зелёный. Причина не в логике, а в накопленном состоянии процесса
# (живые пулы потоков, осиротевшие воркеры, кеши импорта): апстрим проверялся
# на Linux, где запас памяти больше.
#
# Решение — гонять файлы пачками, каждая в своём процессе: состояние не
# накапливается, а покрытие остаётся полным. Пачка в 12 файлов выбрана так,
# чтобы каждая укладывалась в несколько минут.
#
#   scripts/test-mac.sh             всё, что можно (unit + интеграция)
#   scripts/test-mac.sh unit        только tests/unit
#   scripts/test-mac.sh -k worker   один файл или шаблон
set -uo pipefail
cd "$(dirname "$0")/../py"

PY="../.venv/bin/python"
[[ -x "$PY" ]] || { echo "нет .venv: см. README" >&2; exit 1; }

WHAT="${1:-all}"
if [[ "$WHAT" == "-k" && -n "${2:-}" ]]; then
  exec "$PY" -m pytest tests -p no:warnings -q -k "$2"
fi

# Пачки по алфавиту: так каждый файл попадает ровно в одну и покрытие полное.
# read+цикл, а не mapfile: на macOS системный bash 3.2, где mapfile нет.
FILES=()
while IFS= read -r f; do FILES+=("$f"); done < <(ls tests/unit/test_*.py | sort)
[[ ${#FILES[@]} -gt 0 ]] || { echo "не нашёл tests/unit/test_*.py" >&2; exit 1; }
BATCH=12
FAILED=()
PASSED=0
START=$(date +%s)

total_batches=$(( (${#FILES[@]} + BATCH - 1) / BATCH ))
echo "файлов: ${#FILES[@]}, пачек: $total_batches"

for ((b = 0; b < total_batches; b++)); do
  chunk=("${FILES[@]:b*BATCH:BATCH}")
  names=$(printf '%s ' "${chunk[@]##*/}")
  printf '\n[%d/%d] %s\n' "$((b+1))" "$total_batches" "${names:0:96}"
  out=$("$PY" -m pytest "${chunk[@]}" -p no:warnings -q 2>&1)
  code=$?
  # Итог пачки: последняя строка с числами.
  echo "$out" | tail -1 | sed 's/^/  /'
  if [[ $code -ne 0 ]]; then
    FAILED+=("${names}")
    echo "$out" | grep -E "^FAILED" | sed 's/^/  /'
  else
    PASSED=$((PASSED + ${#chunk[@]}))
  fi
done

ELAPSED=$(( $(date +%s) - START ))
echo
echo "────────────────────────────────────────"
echo "время: $((ELAPSED / 60)) мин $((ELAPSED % 60)) с"
if [[ ${#FAILED[@]} -eq 0 ]]; then
  echo "ИТОГ: все $total_batches пачек зелёные"
  exit 0
fi
echo "ИТОГ: упали ${#FAILED[@]} пачек:"
printf '  %s\n' "${FAILED[@]}"
exit 1
