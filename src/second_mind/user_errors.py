"""Short user-facing recovery instructions. Never interpolate exception text."""

import httpx

TIMEOUT = "Время ожидания истекло. Проверьте результат в журнале перед повтором."
OFFLINE = "LM Studio недоступен. Запустите локальный сервер в LM Studio и проверьте адрес и порт."
NO_MODEL = "Модель не загружена. Выберите и загрузите языковую модель в LM Studio."
TELEGRAM = "Telegram недоступен. Проверьте интернет, токен бота и настройки прокси."
WHISPER = "Whisper не смог обработать запись. Проверьте загрузку модели и формат аудио."
EMBEDDINGS = "Смысловой поиск недоступен. Выберите модель embeddings и запустите сервер модели."
INTEGRATION = "Интеграция недоступна. Проверьте подключение и разрешения в разделе «Интеграции»."


def explain(exc, component):
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)) or isinstance(
        exc.__cause__, (TimeoutError, httpx.TimeoutException)
    ):
        return TIMEOUT
    if component == "llm":
        reason = str(exc).casefold()
        if any(
            s in reason
            for s in (
                "no language model",
                "configured model",
                "configured language model",
                "no model",
                "model not loaded",
                "model load failed",
            )
        ):
            return NO_MODEL
        if "inference failed" in reason:
            return "Модель не ответила. Проверьте её загрузку в LM Studio и результат в журнале."
        return OFFLINE
    return {
        "telegram": TELEGRAM,
        "speech": WHISPER,
        "embeddings": EMBEDDINGS,
        "integration": INTEGRATION,
    }.get(component, "Не удалось выполнить запрос. Проверьте журнал событий.")
