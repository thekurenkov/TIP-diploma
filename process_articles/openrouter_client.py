from __future__ import annotations


import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple


import requests


from pipeline.config import get_pipeline_settings
from .prompts import BASE_PROMPT


logger = logging.getLogger(__name__)


class OpenRouterError(Exception):
    pass


class OpenRouterTransportError(OpenRouterError):
    """Сетевые/HTTP/транспортные ошибки при вызове OpenRouter."""


class OpenRouterInvalidJSON(OpenRouterError):
    """Модель вернула невалидный JSON."""


class OpenRouterTimeoutError(OpenRouterTransportError):
    """Жёсткий таймаут через threading."""


_JSON_SCHEMA = {
    "name": "apt_ioc_profile_extraction",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["apt_groups"],
        "properties": {
            "apt_groups": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "apt_name",
                        "ioc_hash",
                        "ioc_ip",
                        "ioc_domain",
                        "ioc_email",
                        "ioc_url",
                        "cve_ids",
                        "malware_tools",
                        "countries",
                        "organizations",
                        "industries",
                    ],
                    "properties": {
                        "apt_name":      {"type": "string"},
                        "ioc_hash":      {"type": "array", "items": {"type": "string"}},
                        "ioc_ip":        {"type": "array", "items": {"type": "string"}},
                        "ioc_domain":    {"type": "array", "items": {"type": "string"}},
                        "ioc_email":     {"type": "array", "items": {"type": "string"}},
                        "ioc_url":       {"type": "array", "items": {"type": "string"}},
                        "cve_ids":       {"type": "array", "items": {"type": "string"}},
                        "malware_tools": {"type": "array", "items": {"type": "string"}},
                        "countries":     {"type": "array", "items": {"type": "string"}},
                        "organizations": {"type": "array", "items": {"type": "string"}},
                        "industries":    {"type": "array", "items": {"type": "string"}},
                    },
                },
            }
        },
    },
}


def _is_retryable_status(status_code: int) -> bool:
    return status_code in {408, 409, 425, 429} or 500 <= status_code <= 599


def _response_preview(resp: requests.Response, limit: int = 500) -> str:
    body = (resp.text or "").replace("\r", " ").replace("\n", " ")
    if len(body) > limit:
        body = body[:limit] + "..."
    content_type = resp.headers.get("Content-Type", "")
    return f"status={resp.status_code} content_type={content_type!r} body={body!r}"


def _extract_text_from_content_blocks(content: Any) -> str:
    if not isinstance(content, list):
        raise TypeError(f"Ожидался список блоков content, получено: {type(content).__name__}")

    parts: List[str] = []
    for block in content:
        if isinstance(block, str):
            value = block.strip()
            if value:
                parts.append(value)
            continue

        if not isinstance(block, dict):
            continue

        text_value = block.get("text")
        if isinstance(text_value, str):
            value = text_value.strip()
            if value:
                parts.append(value)
            continue

        if isinstance(text_value, dict):
            nested = text_value.get("value")
            if isinstance(nested, str) and nested.strip():
                parts.append(nested.strip())
                continue

        alt_value = block.get("content")
        if isinstance(alt_value, str) and alt_value.strip():
            parts.append(alt_value.strip())

    joined = "\n".join(parts).strip()
    if not joined:
        raise ValueError("Поле content не содержит текстовых блоков")
    return joined


def _extract_message_content(data: Any) -> str:
    if not isinstance(data, dict):
        raise TypeError("Ответ OpenRouter не является JSON-объектом")

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("В ответе OpenRouter отсутствует непустой массив choices")

    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        raise TypeError("Элемент choices[0] не является объектом")

    message = first_choice.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, str):
            value = content.strip()
            if not value:
                raise ValueError("Поле message.content пустое")
            return value
        if isinstance(content, list):
            return _extract_text_from_content_blocks(content)
        if content is None:
            raise ValueError("Поле message.content равно null")
        raise TypeError(f"Неподдерживаемый тип message.content: {type(content).__name__}")

    fallback_text = first_choice.get("text")
    if isinstance(fallback_text, str) and fallback_text.strip():
        return fallback_text.strip()

    raise ValueError("В ответе OpenRouter не найдено текстовое поле message.content")


def _post_with_hard_timeout(
    url: str,
    headers: dict,
    payload: dict,
    connect_timeout: float,
    read_timeout: float,
    hard_timeout: float,
) -> requests.Response:
    """
    Выполняет requests.post в отдельном потоке.
    Если поток не завершается за hard_timeout секунд — бросает OpenRouterTimeoutError.
    """
    result: List[Optional[requests.Response]] = [None]
    error: List[Optional[Exception]] = [None]

    def _target():
        try:
            result[0] = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=(connect_timeout, read_timeout),
            )
        except Exception as e:
            error[0] = e

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    t.join(timeout=hard_timeout)

    if t.is_alive():
        raise OpenRouterTimeoutError(
            f"OpenRouter не ответил за {hard_timeout:.0f}с (жёсткий таймаут)"
        )
    if error[0] is not None:
        raise error[0]
    return result[0]


def call_openrouter(text: str) -> Tuple[List[Dict[str, Any]], float, str]:
    settings = get_pipeline_settings()

    url = settings.openrouter_base_url
    model = settings.openrouter_model
    api_key = settings.openrouter_api_key
    timeout = settings.openrouter_timeout_seconds
    max_retries = max(0, settings.openrouter_max_retries)
    retry_delay = max(0.0, settings.openrouter_retry_delay_seconds)
    attempts = max_retries + 1

    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://your-ti-platform.example",
        "X-Title": "TI APT extractor",
        "Content-Type": "application/json",
    }

    prompt = BASE_PROMPT + "\n\n" + text
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a precise threat intelligence extraction assistant."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.0,
        "max_tokens": 16000,
        "reasoning": {"effort": "minimal"},
        "stream": False,
        "response_format": {
            "type": "json_schema",
            "json_schema": _JSON_SCHEMA,
        },
        "provider": {
            "order": ["cerebras/fp16"],
            "allow_fallbacks": False,
            "require_parameters": True,
        },
    }

    start = time.monotonic()
    for attempt in range(1, attempts + 1):
        try:
            resp = _post_with_hard_timeout(
                url=url,
                headers=headers,
                payload=payload,
                connect_timeout=30,
                read_timeout=timeout,
                hard_timeout=timeout + 30,
            )
        except OpenRouterTimeoutError:
            if attempt < attempts:
                logger.warning(
                    "Жёсткий таймаут OpenRouter, повтор %s/%s",
                    attempt,
                    attempts,
                )
                if retry_delay > 0:
                    time.sleep(retry_delay * attempt)
                continue
            raise
        except requests.RequestException as e:
            if attempt < attempts:
                logger.warning(
                    "Ошибка запроса OpenRouter, повтор %s/%s: %s",
                    attempt,
                    attempts,
                    e,
                )
                if retry_delay > 0:
                    time.sleep(retry_delay * attempt)
                continue
            raise OpenRouterTransportError(
                f"Ошибка запроса OpenRouter после {attempts} попыток: {e}"
            ) from e

        if resp.status_code != 200:
            preview = _response_preview(resp)
            if attempt < attempts and _is_retryable_status(resp.status_code):
                logger.warning(
                    "OpenRouter вернул повторяемый HTTP (%s), повтор %s/%s: %s",
                    resp.status_code,
                    attempt,
                    attempts,
                    preview,
                )
                if retry_delay > 0:
                    time.sleep(retry_delay * attempt)
                continue
            raise OpenRouterTransportError(f"OpenRouter HTTP {resp.status_code}: {preview}")

        try:
            data = resp.json()
            content = _extract_message_content(data)
            break
        except Exception as e:
            preview = _response_preview(resp)
            if attempt < attempts:
                logger.warning(
                    "Невалидная структура ответа OpenRouter, повтор %s/%s: %s",
                    attempt,
                    attempts,
                    preview,
                )
                if retry_delay > 0:
                    time.sleep(retry_delay * attempt)
                continue
            raise OpenRouterTransportError(
                f"Невалидная структура ответа OpenRouter после {attempts} попыток: {preview}"
            ) from e
    else:
        raise OpenRouterTransportError("Не удалось получить ответ OpenRouter")

    try:
        parsed = json.loads(content)
    except (json.JSONDecodeError, TypeError) as e:
        raise OpenRouterInvalidJSON(str(e)) from e

    # Groq требует object на верхнем уровне — достаём список из обёртки
    if isinstance(parsed, dict) and "apt_groups" in parsed:
        parsed = parsed["apt_groups"]

    if not isinstance(parsed, list):
        raise OpenRouterInvalidJSON("Верхний уровень JSON должен быть массивом")

    elapsed = time.monotonic() - start
    return parsed, elapsed, content