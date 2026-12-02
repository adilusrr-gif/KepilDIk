"""Configure the agreement manager's server-side model and Windows-protected API key."""

import argparse
import getpass
import os
from pathlib import Path
import sys
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from llm_config import ConfigError, DEFAULT_MODELS, KEY_VARS, save_profile


def main():
    parser = argparse.ArgumentParser(description="Настройка ключа API для AI-менеджера договора.")
    parser.add_argument("--provider", choices=KEY_VARS, help="Сервис для запросов AI-менеджера")
    parser.add_argument("--model", help="Идентификатор модели при использовании собственного выбора")
    args = parser.parse_args()
    if os.name != "nt":
        parser.exit(2, "Для этого сервера задайте AI_PROVIDER и ключ через OPENAI_API_KEY, "
                       "ANTHROPIC_API_KEY или GEMINI_API_KEY. AI_MODEL необязателен.\n")
    if not sys.stdin.isatty():
        parser.exit(2, "Откройте терминал и запустите настройку в интерактивном режиме для скрытого ввода ключа.\n")
    try:
        selected = args.provider
        if selected is None:
            selected = input("Провайдер: 1 — OpenAI, 2 — Anthropic, 3 — Google Gemini: ").strip().lower()
            selected = {"1": "openai", "2": "anthropic", "3": "gemini"}.get(selected, selected)
        if selected not in KEY_VARS:
            raise ConfigError("Выберите openai, anthropic или gemini.")
        model = args.model or DEFAULT_MODELS[selected]
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("Ключ API (скрытый ввод): ").strip()
        save_profile(selected, model, key)
        print(f"Профиль сохранён. Провайдер: {selected}. Модель: {model}.")
        if any(os.environ.get(name) for name in ("AI_PROVIDER", "AI_MODEL", *KEY_VARS.values())):
            print("Учтите при выборе профиля: переменные окружения сервера имеют приоритет.")
        else:
            print("При следующем запросе сервер под тем же пользователем Windows прочитает профиль.")
        return 0
    except (EOFError, KeyboardInterrupt):
        print("\nНастройка отменена.", file=sys.stderr)
    except getpass.GetPassWarning:
        print("Этот терминал не поддерживает скрытый ввод. Откройте PowerShell или Windows Terminal.", file=sys.stderr)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
