#!/bin/bash
# Ставит панели на этот Мак. Можно запускать повторно: задачи и настройки сохранятся.
set -e
cd "$(dirname "$0")"
OPEN="${PANELI_OPEN:-/usr/bin/open}"
LABEL="${PANELI_LABEL:-local.ai-paneli}"
BASE="$HOME/.ai-paneli"
APP="$BASE/app"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY=/usr/bin/python3

if ! /usr/bin/xcode-select -p >/dev/null 2>&1 || ! "$PY" -c 1 >/dev/null 2>&1; then
  echo "Нужна бесплатная часть macOS от Apple. Сейчас появится окно: нажмите «Установить»."
  echo "Когда закончится, запустите эту установку ещё раз."
  /usr/bin/xcode-select --install >/dev/null 2>&1 || true
  exit 1
fi

mkdir -p "$APP" "$HOME/Library/LaunchAgents"
chmod 700 "$BASE"
rm -f "$APP"/*.html
cp yadro.py ./*.html "$APP/"
cp -R znachki "$APP/"
/usr/bin/xattr -dr com.apple.quarantine "$APP" 2>/dev/null || true

"$PY" - "$PLIST" "$LABEL" "$PY" "$APP/yadro.py" "$BASE" <<'PYEND'
import plistlib, sys
plist, label, py, core, base = sys.argv[1:]
with open(plist, "wb") as f:
    plistlib.dump({"Label": label, "ProgramArguments": [py, core], "RunAtLoad": True, "KeepAlive": True,
                   "EnvironmentVariables": {"AIP_HOME": base}, "WorkingDirectory": base, "ProcessType": "Interactive",
                   "StandardOutPath": base + "/zhurnal.txt", "StandardErrorPath": base + "/zhurnal.txt"}, f)
PYEND

/bin/launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
for i in 1 2 3 4 5 6 7 8 9 10; do
  /bin/launchctl print "gui/$UID/$LABEL" >/dev/null 2>&1 || break
  sleep 1
done
LINK="$(AIP_HOME="$BASE" "$PY" "$APP/yadro.py" --ssylka)"
/bin/launchctl bootstrap "gui/$UID" "$PLIST"

for i in $(seq 1 20); do
  if /usr/bin/curl -fs -o /dev/null "$LINK"; then
    echo "Готово. Панель открывается в браузере."
    echo "Она сама включается вместе с Маком."
    "$OPEN" "$LINK"
    exit 0
  fi
  sleep 1
done
echo "Панель не запустилась. Пришлите нам файл $BASE/zhurnal.txt"
exit 1
