#!/usr/bin/env bash
# Обновление форка из апстрима — одной командой.
#
# Ветка main форка несёт правки под macOS, которых нет в HelpFreedom/Datum.
# Простой `git pull` из origin их перетрёт или даст конфликт в каждом файле,
# который правили обе стороны. Здесь обновление делается переносом коммитов
# (rebase): наши правки ложатся ПОВЕРХ нового апстрима, и конфликт бывает
# только там, где апстрим тронул те же строки.
#
# Что делать при конфликте: `git status` покажет файлы, правим, затем
# `git rebase --continue`. Отказаться совсем: `git rebase --abort`.
#
#   scripts/update-upstream.sh            обновить (с подтверждением)
#   scripts/update-upstream.sh --check    только показать, что нового
#   scripts/update-upstream.sh --yes      без вопроса
set -euo pipefail
cd "$(dirname "$0")/.."

UPSTREAM_URL="https://github.com/HelpFreedom/Datum.git"
MODE="${1:-}"

[[ -d .git ]] || { echo "это не репозиторий" >&2; exit 1; }
if ! git remote | grep -qx upstream; then
  git remote add upstream "$UPSTREAM_URL"
  echo "→ добавил remote upstream"
fi

git fetch --quiet upstream main
NEW=$(git log --oneline "HEAD..upstream/main" | wc -l | tr -d ' ')
if [[ "$NEW" == "0" ]]; then
  echo "нового в апстриме нет — форк свежий"
  exit 0
fi

echo "в апстриме $NEW новых коммитов:"
git log --oneline "HEAD..upstream/main" | head -20 | sed 's/^/  /'
if [[ "$MODE" == "--check" ]]; then
  echo
  echo "обновить: scripts/update-upstream.sh"
  exit 0
fi

if [[ "$MODE" != "--yes" ]]; then
  echo
  read -r -p "Перенести наши правки поверх апстрима? [y/N] " answer
  [[ "$answer" == "y" || "$answer" == "Y" ]] || { echo "отменено"; exit 0; }
fi

# Рабочее дерево должно быть чистым: иначе rebase утащит незакоммиченное.
if [[ -n "$(git status --porcelain)" ]]; then
  echo "есть незакоммиченные правки — сначала закоммитьте или уберите их" >&2
  git status --short >&2
  exit 1
fi

echo "→ переношу правки поверх upstream/main"
git rebase upstream/main

echo
echo "готово. Дальше:"
echo "  scripts/bootstrap.sh   — если менялся package-lock.json"
echo "  .venv/bin/pip install --require-hashes -r py/requirements.lock  — если менялся замок Python"
echo "  npm run build && scripts/make-app.sh   — пересобрать окно и .app"
echo "  git push fork main"
