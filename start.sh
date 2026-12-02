#!/usr/bin/env sh
# Запуск KepilDik на Linux и macOS. Нужны Python 3.12 и PostgreSQL, строка подключения в DATABASE_URL:
#   DATABASE_URL="postgresql://user:password@127.0.0.1:5432/kepildik" ./start.sh [порт]
set -e
cd "$(dirname "$0")"
PORT="${1:-8765}"

if [ -z "$DATABASE_URL" ]; then
  echo "Задайте DATABASE_URL, например: DATABASE_URL=\"postgresql://user:password@127.0.0.1:5432/kepildik\" ./start.sh" >&2
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  PY=$(command -v python3.12 || command -v python3)
  "$PY" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' || { echo "Нужен Python 3.12" >&2; exit 1; }
  "$PY" -m venv .venv
fi

HASH=$(cat requirements.txt | cksum)
if [ "$(cat .venv/.requirements.cksum 2>/dev/null)" != "$HASH" ]; then
  .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
  echo "$HASH" > .venv/.requirements.cksum
fi

if curl -s --max-time 2 http://127.0.0.1:11434/api/tags | grep -q 'qwen2.5:7b'; then
  echo "Ollama и qwen2.5:7b найдены: помощник отвечает с ИИ."
else
  echo "Ollama с qwen2.5:7b не найдена: помощник будет давать подсказки по правилам."
fi

echo "KepilDik: http://127.0.0.1:$PORT/  (остановить: Ctrl+C)"
exec .venv/bin/python app/server.py --port "$PORT"
