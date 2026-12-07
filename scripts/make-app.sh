#!/usr/bin/env bash
# Datum как обычное приложение macOS: /Applications/Datum.app.
#
# Зачем. Запуск из терминала (`datum`) — для разработки; каждый день так не
# работают. .app даёт то, что от приложения ждут: значок в Dock, запуск из
# Spotlight и Launchpad, «Открыть» для проекта .datum, перетаскивание папки
# проекта на значок.
#
# Почему не electron-builder: он тянет ещё 200 МБ зависимостей и собирает
# установщик, а нужна только обёртка вокруг уже скачанного Electron.
#
# Что внутри .app:
#   Contents/MacOS/Electron      — наш скрипт (имя ОБЯЗАТЕЛЬНО Electron: по нему
#                                  Electron узнаёт себя; с другим именем он
#                                  запускается как обычный Node)
#   Contents/MacOS/Electron.real — настоящий бинарник Electron
#   Contents/Resources/apps/…    — оболочка и бандл окна
#   Contents/Resources/apps/shell/node_modules -> ссылка в репозиторий
#
# Почему ссылки, а не копии: node_modules (555 МБ) и .venv (393 МБ) нужны
# только на чтение и не меняются. Копия дала бы +950 МБ на диске при каждом
# обновлении приложения. Цена: .app живёт, пока жив репозиторий в $ROOT.
#
#   scripts/make-app.sh            собрать /Applications/Datum.app
#   scripts/make-app.sh --local    собрать ~/Applications/Datum.app
#   scripts/make-app.sh --remove   убрать приложение
set -euo pipefail
cd "$(dirname "$0")/.."

ROOT="$(pwd)"
DEST="/Applications"
case "${1:-}" in
  --local) DEST="$HOME/Applications" ;;
  --remove)
    for app in "$HOME/Applications/Datum.app" "/Applications/Datum.app"; do
      [[ -d "$app" ]] && rm -rf "$app" && echo "убрано: $app"
    done
    exit 0 ;;
esac

[[ "$(uname)" == "Darwin" ]] || { echo "только для macOS" >&2; exit 1; }
ELECTRON_APP="node_modules/electron/dist/Electron.app"
[[ -d "$ELECTRON_APP" ]] || { echo "нет Electron: запустите scripts/bootstrap.sh" >&2; exit 1; }
[[ -f apps/shell/dist/main/main.js ]] || { echo "окно не собрано: npm run build" >&2; exit 1; }
[[ -x .venv/bin/python ]] || { echo "нет окружения Python: см. README" >&2; exit 1; }

APP="$DEST/Datum.app"
echo "→ собираю $APP"
rm -rf "$APP"
mkdir -p "$DEST"
cp -R "$ELECTRON_APP" "$APP"

# Имя, идентификатор и иконка — только в Info.plist.
cp assets/macos/datum.icns "$APP/Contents/Resources/datum.icns"
Plist="$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleName Datum" "$Plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName Datum" "$Plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier ru.virprom.datum" "$Plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleIconFile datum.icns" "$Plist" 2>/dev/null \
  || /usr/libexec/PlistBuddy -c "Add :CFBundleIconFile string datum.icns" "$Plist"

# Ассоциации: .datum — архив проекта, папка с datum.toml — проект. Без них
# двойной клик в Finder не знает, чем открывать, а «Открыть в…» не предлагает
# Datum.
/usr/libexec/PlistBuddy -c "Delete :CFBundleDocumentTypes" "$Plist" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes array" "$Plist"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0 dict" "$Plist"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0:CFBundleTypeName string 'Проект Datum'" "$Plist"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0:CFBundleTypeRole string Editor" "$Plist"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0:LSHandlerRank string Owner" "$Plist"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0:LSItemContentTypes array" "$Plist"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0:LSItemContentTypes:0 string ru.virprom.datum.project" "$Plist"
# Объявление самого типа: расширение .datum и папка проекта.
/usr/libexec/PlistBuddy -c "Delete :UTExportedTypeDeclarations" "$Plist" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :UTExportedTypeDeclarations array" "$Plist"
/usr/libexec/PlistBuddy -c "Add :UTExportedTypeDeclarations:0 dict" "$Plist"
/usr/libexec/PlistBuddy -c "Add :UTExportedTypeDeclarations:0:UTTypeIdentifier string ru.virprom.datum.project" "$Plist"
/usr/libexec/PlistBuddy -c "Add :UTExportedTypeDeclarations:0:UTTypeDescription string 'Проект Datum'" "$Plist"
/usr/libexec/PlistBuddy -c "Add :UTExportedTypeDeclarations:0:UTTypeConformsTo array" "$Plist"
/usr/libexec/PlistBuddy -c "Add :UTExportedTypeDeclarations:0:UTTypeConformsTo:0 string public.data" "$Plist"
/usr/libexec/PlistBuddy -c "Add :UTExportedTypeDeclarations:0:UTTypeConformsTo:1 string public.folder" "$Plist"
/usr/libexec/PlistBuddy -c "Add :UTExportedTypeDeclarations:0:UTTypeTagSpecification dict" "$Plist"
/usr/libexec/PlistBuddy -c "Add :UTExportedTypeDeclarations:0:UTTypeTagSpecification:public.filename-extension array" "$Plist"
/usr/libexec/PlistBuddy -c "Add :UTExportedTypeDeclarations:0:UTTypeTagSpecification:public.filename-extension:0 string datum" "$Plist"

# Бинарник Electron НЕ трогаем: по имени файла он узнаёт себя (с другим именем
# запускается как обычный Node), а имя в Dock берётся из CFBundleName. Вместо
# подмены бинарника кладём приложение туда, где Electron ищет его сам —
# Contents/Resources/app. Так `open -a Datum` работает без обёрток.
mkdir -p "$APP/Contents/Resources/app"

# Содержимое приложения. Оболочка находит корень репозитория как
# apps/shell/dist/main/../../../.. — поэтому раскладка внутри Resources/app
# повторяет репозиторий, и uiDist/pythonExe сходятся сами.
RES="$APP/Contents/Resources/app"
mkdir -p "$RES/apps/shell/dist" "$RES/apps/ui"
# Оболочка целиком: main/ и preload/. Без preload окно открывается, но не
# получает токен сервера — и молча висит на пустой странице.
cp -R apps/shell/dist/. "$RES/apps/shell/dist/"
cp -R apps/ui/dist "$RES/apps/ui/dist"
# package.json приложения: main.js — CommonJS, без этого Electron берёт его за
# ES-модуль и падает на «exports is not defined».
printf '{ "name": "datum", "version": "0.1.0", "private": true, "main": "apps/shell/dist/main/main.js" }\n' \
  > "$RES/package.json"

# Плагин Claude Code: навык конструирования, критик, аудит. Без него агент
# отказывается запускаться — и правильно: без навыка он не знает правил
# проекта. Оболочка ищет его как <корень>/plugin, а корень здесь — Resources/app.
cp -R plugin "$RES/plugin"

# Зависимости: симлинк внутри .app ломает подпись («invalid destination for
# symbolic link in bundle»), а без подписи macOS не запускает приложение через
# LaunchServices. Поэтому нужное КОПИРУЕМ. Из node_modules оболочке нужен
# только node-pty (терминал агента): сам Electron уже внутри .app, остальные
# пакеты — инструменты сборки, в работе не участвуют.
mkdir -p "$RES/apps/shell/node_modules"
cp -al node_modules/node-pty "$RES/apps/shell/node_modules/"
# Python — ЖЁСТКИМИ ССЫЛКАМИ, а не копией: .venv весит 393 МБ, а ссылки на те
# же данные занимают 3 МБ и остаются обычными файлами для codesign. Замерено:
# cp -R давал +393 МБ, cp -al — +3 МБ, подпись в обоих случаях проходит.
# Цена: правка пакетов в репозитории видна и в .app (это те же файлы).
cp -al .venv "$RES/.venv"
# Внутри .venv есть симлинки (python → python3.11). Именно они ломают подпись
# («invalid destination for symbolic link in bundle»), поэтому разворачиваем
# их в обычные файлы: три штуки по ~5 МБ.
for link in "$RES/.venv"/bin/python "$RES/.venv"/bin/python3 "$RES/.venv"/bin/python3.11; do
  [[ -L "$link" ]] || continue
  target="$(readlink -f "$link")"
  rm -f "$link"
  cp "$target" "$link"
done

# Подпись: изменение Info.plist ломает исходную ad-hoc подпись Electron, а без
# подписи macOS не запускает приложение из Finder. Переподписываем ad-hoc.
codesign --force --deep --sign - "$APP" 2>&1 | grep -v "replacing existing" || true
codesign --verify --deep --strict "$APP" 2>/dev/null \
  && echo "  подпись: ок" \
  || echo "  подпись: НЕ прошла — проверьте симлинки внутри бандла" >&2

/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
  -f "$APP" 2>/dev/null || true

echo "готово: $APP"
echo "  open -a Datum              — пустой проект"
echo "  open -a Datum <проект>     — папка проекта или файл .datum"
