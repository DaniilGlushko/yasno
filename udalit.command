#!/bin/bash
# Убирает панели. Файлы, которые сделали помощники, и история остаются.
LABEL="${PANELI_LABEL:-local.ai-paneli}"
/bin/launchctl bootout "gui/$UID/$LABEL" 2>/dev/null
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
rm -rf "$HOME/.ai-paneli/app"
echo "Панели убраны. История осталась в папке ~/.ai-paneli, готовые файлы в папке «AI-работа»."
