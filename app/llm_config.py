"""Read server-side API credentials from the environment or the Windows user's profile."""

import base64
import ctypes
import json
import os
import re
import tempfile
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path


KEY_VARS = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY"}
DEFAULT_MODELS = {
    "openai": "gpt-4.1-mini",
    "anthropic": "claude-haiku-5-5",
    "gemini": "gemini-3.5-flash-lite",
}


class ConfigError(Exception):
    """Safe to display. Messages must never interpolate unvalidated input."""


class MissingConfig(ConfigError):
    """No cloud key, provider selection, or saved profile was found."""


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model: str
    api_key: str = field(repr=False)


def _provider(value):
    if not isinstance(value, str) or value.strip().lower() not in KEY_VARS:
        raise ConfigError("Выберите провайдера openai, anthropic или gemini.")
    return value.strip().lower()


def _model(provider, value):
    if value is None or value == "":
        return DEFAULT_MODELS[provider]
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,150}", value):
        raise ConfigError("Проверьте идентификатор модели выбранного провайдера.")
    if value.lower().startswith(("sk-", "aiza")):
        raise ConfigError("В поле модели требуется идентификатор модели.")
    return value


def _key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,4096}", value):
        raise ConfigError("Проверьте серверный ключ API. Ожидается одна строка без пробелов.")
    return value


def _profile_path():
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        raise ConfigError("Настройте серверный ключ через переменную окружения провайдера.")
    return Path(os.environ["LOCALAPPDATA"]) / "HackathonAgreement" / "llm.json"


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(data, provider, *, encrypt):
    """Protect or unprotect a key using current-user DPAPI and a provider-specific purpose."""
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    transform = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    blob_ptr = ctypes.POINTER(_Blob)
    transform.argtypes = [blob_ptr, ctypes.c_void_p, blob_ptr, ctypes.c_void_p,
                          ctypes.c_void_p, wintypes.DWORD, blob_ptr]
    transform.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p

    source_data = ctypes.create_string_buffer(data)
    entropy = ("HackathonAgreement/llm/" + provider).encode("ascii")
    purpose_data = ctypes.create_string_buffer(entropy)
    source = _Blob(len(data), ctypes.addressof(source_data))
    purpose = _Blob(len(entropy), ctypes.addressof(purpose_data))
    output = _Blob()
    try:
        if not transform(ctypes.byref(source), None, ctypes.byref(purpose), None, None, 1, ctypes.byref(output)):
            raise ConfigError("Windows не удалось обработать сохранённый ключ. Запустите настройку под пользователем сервера.")
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.memset(source.data, 0, source.size)
        if output.data:
            ctypes.memset(output.data, 0, output.size)
            kernel.LocalFree(output.data)


def save_profile(provider, model, api_key):
    """Atomically replace the user's selected provider, model and protected key."""
    provider = _provider(provider)
    model = _model(provider, model)
    key = _key(api_key)
    path = _profile_path().resolve()
    private_roots = [Path(__file__).resolve().parents[1]]
    private_roots.extend(Path(os.environ[name]).resolve() for name in
                         ("OneDrive", "OneDriveCommercial", "OneDriveConsumer") if os.environ.get(name))
    if any(path.is_relative_to(root) for root in private_roots):
        raise ConfigError("Для профиля ключа требуется локальная папка данных Windows вне проекта и OneDrive.")
    profile = {"provider": provider, "model": model,
               "protected_key": base64.b64encode(_dpapi(key.encode("ascii"), provider, encrypt=True)).decode("ascii")}
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            json.dump(profile, out)
        os.replace(temporary, path)
    except OSError:
        raise ConfigError("Не удалось записать профиль в локальную папку данных Windows.") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def resolve_config():
    """Explicit provider first, then a single environment key, then the saved profile."""
    choice = os.environ.get("AI_PROVIDER", "").strip()
    provider = _provider(choice) if choice else None
    if provider is None:
        configured = [name for name, var in KEY_VARS.items() if os.environ.get(var)]
        if len(configured) > 1:
            raise ConfigError("Настроено несколько ключей. Укажите AI_PROVIDER для выбора провайдера.")
        provider = configured[0] if configured else None
    model_override = os.environ.get("AI_MODEL", "").strip()
    if provider and os.environ.get(KEY_VARS[provider]):
        return ModelConfig(provider, _model(provider, model_override), _key(os.environ[KEY_VARS[provider]]))
    missing = (f"Задайте {KEY_VARS[provider]} или сохраните профиль этого провайдера."
               if provider else "На сервере ещё не настроен ключ API для AI-менеджера.")
    missing_error = ConfigError if provider else MissingConfig
    if os.name != "nt":
        raise missing_error(missing)
    try:
        path = _profile_path()
        profile = json.loads(path.read_text(encoding="utf-8"))
        saved = _provider(profile["provider"])
        if provider and provider != saved:
            raise ConfigError(missing)
        model = _model(saved, model_override or profile["model"])
        sealed = base64.b64decode(profile["protected_key"], validate=True)
        key = _key(_dpapi(sealed, saved, encrypt=False).decode("ascii"))
        return ModelConfig(saved, model, key)
    except FileNotFoundError:
        raise missing_error(missing) from None
    except (KeyError, TypeError, ValueError, OSError):
        raise ConfigError("Не удалось прочитать профиль API. Выполните настройку ключа повторно.") from None
