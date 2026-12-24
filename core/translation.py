"""Translation service with provider fallback, caching and safe batching.

Providers are selected from environment variables. MyMemory remains the
zero-configuration fallback. Google, Azure and DeepL are used automatically
when their credentials are configured.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from typing import Iterable

from django.core.cache import cache
from django.utils import timezone

from .models import TranslationCache

logger = logging.getLogger(__name__)

MAX_TEXT_LENGTH = 2000
MAX_BATCH_SIZE = 100
DEFAULT_TIMEOUT = int(os.environ.get('TRANSLATION_TIMEOUT') or '8')
TRANSLATION_DEADLINE = float(os.environ.get('TRANSLATION_DEADLINE') or '20')
MYMEMORY_MAX_WORKERS = max(1, int(os.environ.get('MYMEMORY_WORKERS') or '8'))
LANG_RE = re.compile(r'^[a-z]{2,3}(?:-[a-z]{2,4})?$')
PROVIDER_NAMES = {'google', 'azure', 'deepl', 'mymemory'}


class TranslationError(Exception):
    """User-safe translation failure."""


def _clean_lang(value: str | None, fallback: str = 'en') -> str:
    value = (value or '').strip().lower()
    if value == 'auto' or LANG_RE.fullmatch(value):
        return value
    return fallback


def _provider_order() -> list[str]:
    configured = os.environ.get('TRANSLATION_PROVIDER', '').strip().lower()
    if configured:
        requested = [item.strip() for item in configured.split(',') if item.strip()]
        order = [item for item in requested if item in PROVIDER_NAMES]
        if order:
            return order

    providers: list[str] = []
    if os.environ.get('GOOGLE_TRANSLATE_API_KEY'):
        providers.append('google')
    if os.environ.get('AZURE_TRANSLATOR_KEY'):
        providers.append('azure')
    if os.environ.get('DEEPL_API_KEY'):
        providers.append('deepl')
    providers.append('mymemory')
    return providers


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _read_json(request: urllib.request.Request) -> dict | list:
    with urllib.request.urlopen(request, timeout=DEFAULT_TIMEOUT) as response:
        return json.loads(response.read().decode('utf-8'))


def _google_translate(texts: list[str], source: str, target: str) -> list[str]:
    api_key = os.environ.get('GOOGLE_TRANSLATE_API_KEY')
    if not api_key:
        raise TranslationError('Google Translate konfiqurasiya edilməyib.')
    params: list[tuple[str, str]] = [('key', api_key), ('target', target), ('format', 'text')]
    if source != 'auto':
        params.append(('source', source))
    params.extend(('q', text) for text in texts)
    request = urllib.request.Request(
        'https://translation.googleapis.com/language/translate/v2',
        data=urllib.parse.urlencode(params).encode('utf-8'),
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
    )
    payload = _read_json(request)
    translations = payload.get('data', {}).get('translations', [])
    if len(translations) != len(texts):
        raise TranslationError('Google Translate natamam cavab qaytardı.')
    return [item.get('translatedText', '') for item in translations]


def _azure_translate(texts: list[str], source: str, target: str) -> list[str]:
    api_key = os.environ.get('AZURE_TRANSLATOR_KEY')
    if not api_key:
        raise TranslationError('Azure Translator konfiqurasiya edilməyib.')
    endpoint = os.environ.get('AZURE_TRANSLATOR_ENDPOINT', 'https://api.cognitive.microsofttranslator.com').rstrip('/')
    params = {'api-version': '3.0', 'to': target}
    if source != 'auto':
        params['from'] = source
    url = f"{endpoint}/translate?{urllib.parse.urlencode(params)}"
    headers = {
        'Content-Type': 'application/json',
        'Ocp-Apim-Subscription-Key': api_key,
    }
    region = os.environ.get('AZURE_TRANSLATOR_REGION')
    if region:
        headers['Ocp-Apim-Subscription-Region'] = region
    request = urllib.request.Request(
        url,
        data=json.dumps([{'Text': text} for text in texts]).encode('utf-8'),
        headers=headers,
    )
    payload = _read_json(request)
    if len(payload) != len(texts):
        raise TranslationError('Azure Translator natamam cavab qaytardı.')
    return [item['translations'][0]['text'] for item in payload]


def _deepl_translate(texts: list[str], source: str, target: str) -> list[str]:
    api_key = os.environ.get('DEEPL_API_KEY')
    if not api_key:
        raise TranslationError('DeepL konfiqurasiya edilməyib.')
    endpoint = os.environ.get('DEEPL_API_URL')
    if not endpoint:
        endpoint = 'https://api-free.deepl.com/v2/translate' if api_key.endswith(':fx') else 'https://api.deepl.com/v2/translate'
    data: list[tuple[str, str]] = [('target_lang', target.upper())]
    if source != 'auto':
        data.append(('source_lang', source.upper()))
    data.extend(('text', text) for text in texts)
    request = urllib.request.Request(
        endpoint,
        data=urllib.parse.urlencode(data).encode('utf-8'),
        headers={'Authorization': f'DeepL-Auth-Key {api_key}'},
    )
    payload = _read_json(request)
    translations = payload.get('translations', [])
    if len(translations) != len(texts):
        raise TranslationError('DeepL natamam cavab qaytardı.')
    return [item.get('text', '') for item in translations]


def _mymemory_one(text: str, source: str, target: str) -> str:
    params = {'q': text, 'langpair': f'{source}|{target}'}
    email = os.environ.get('MYMEMORY_EMAIL')
    if email:
        params['de'] = email
    request = urllib.request.Request(
        'https://api.mymemory.translated.net/get?' + urllib.parse.urlencode(params),
        headers={'User-Agent': 'LI-Caards/1.0'},
    )
    payload = _read_json(request)
    translated = (payload.get('responseData') or {}).get('translatedText', '')
    if not translated or 'MYMEMORY WARNING' in translated.upper():
        raise TranslationError('MyMemory tərcümə limiti dolub və ya cavab boşdur.')
    return translated


def _mymemory_translate(texts: list[str], source: str, target: str) -> list[str]:
    """MyMemory sorğularını məhdud paralelliklə və ümumi deadline ilə yerinə yetirir."""
    results = [''] * len(texts)
    last_error = ''
    deadline = time.monotonic() + TRANSLATION_DEADLINE
    workers = max(1, min(MYMEMORY_MAX_WORKERS, len(texts)))
    executor = ThreadPoolExecutor(max_workers=workers)
    futures = {
        executor.submit(_mymemory_one, text, source, target): index
        for index, text in enumerate(texts)
    }
    succeeded = 0
    try:
        remaining = max(0.0, deadline - time.monotonic())
        for future in as_completed(futures, timeout=remaining):
            index = futures[future]
            try:
                results[index] = future.result()
                succeeded += 1
            except (TranslationError, urllib.error.URLError, TimeoutError, ValueError, KeyError, OSError) as exc:
                last_error = str(exc)
    except FuturesTimeoutError:
        last_error = last_error or 'MyMemory tərcümə xidməti vaxtında cavab vermədi.'
    finally:
        for future in futures:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
    if succeeded == 0:
        raise TranslationError(last_error or 'MyMemory tərcümə xidməti cavab vermədi.')
    return results


_PROVIDERS = {
    'google': _google_translate,
    'azure': _azure_translate,
    'deepl': _deepl_translate,
    'mymemory': _mymemory_translate,
}


def _check_throttle(user, count: int) -> None:
    if not user or not user.is_authenticated:
        return
    limit = int(os.environ.get('TRANSLATION_HOURLY_LIMIT') or '500')
    if limit <= 0:
        return
    key = f'translation:usage:{user.pk}:{timezone.now():%Y%m%d%H}'
    used = int(cache.get(key, 0) or 0)
    if used + count > limit:
        raise TranslationError('Saatlıq tərcümə limitinə çatmısınız. Bir az sonra yenidən cəhd edin.')
    cache.set(key, used + count, 3700)


def _normalise_inputs(texts: Iterable[str]) -> list[str]:
    cleaned = []
    for text in texts:
        if not isinstance(text, str):
            raise TranslationError('Tərcümə mətni düzgün formatda deyil.')
        value = text.strip()
        if not value:
            continue
        if len(value) > MAX_TEXT_LENGTH:
            raise TranslationError(f'Bir mətn {MAX_TEXT_LENGTH} simvoldan uzun ola bilməz.')
        cleaned.append(value)
    if len(cleaned) > MAX_BATCH_SIZE:
        raise TranslationError(f'Bir dəfə ən çoxu {MAX_BATCH_SIZE} mətn tərcümə etmək olar.')
    return cleaned


def translate_batch(texts: Iterable[str], source: str = 'en', target: str = 'az', user=None) -> list[dict]:
    """Translate texts and return one result per input, in the same order."""
    source = _clean_lang(source, 'en')
    target = _clean_lang(target, 'az')
    cleaned = _normalise_inputs(texts)
    if not cleaned:
        return []
    _check_throttle(user, len(cleaned))

    if source == target:
        return [
            {'source': text, 'translated_text': text, 'provider': 'same', 'cached': True, 'error': ''}
            for text in cleaned
        ]

    unique_texts = list(dict.fromkeys(cleaned))
    results: dict[str, dict] = {}
    missing: list[str] = []
    hashes = {text: _hash_text(text) for text in unique_texts}
    cached_rows = {
        row.source_hash: row
        for row in TranslationCache.objects.filter(
            source_lang=source,
            target_lang=target,
            source_hash__in=list(hashes.values()),
        )
    }

    for text in unique_texts:
        cached = cached_rows.get(hashes[text])
        if cached:
            results[text] = {
                'source': text,
                'translated_text': cached.translated_text,
                'provider': cached.provider,
                'cached': True,
                'error': '',
            }
        else:
            missing.append(text)

    provider_errors: list[str] = []
    for provider in _provider_order():
        if not missing:
            break
        translator = _PROVIDERS.get(provider)
        if not translator:
            continue
        try:
            translated = translator(missing, source, target)
            if len(translated) != len(missing):
                raise TranslationError('Provayder natamam cavab qaytardı.')
            translated_missing = []
            for text, value in zip(missing, translated):
                value = (value or '').strip()
                if not value:
                    translated_missing.append(text)
                    continue
                TranslationCache.objects.update_or_create(
                    source_lang=source,
                    target_lang=target,
                    source_hash=_hash_text(text),
                    defaults={
                        'source_text': text,
                        'translated_text': value,
                        'provider': provider,
                    },
                )
                results[text] = {
                    'source': text,
                    'translated_text': value,
                    'provider': provider,
                    'cached': False,
                    'error': '',
                }
            missing = translated_missing
        except (TranslationError, urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, KeyError) as exc:
            logger.warning('Translation provider %s failed: %s', provider, exc)
            provider_errors.append(str(exc))
        except Exception as exc:  # pragma: no cover - defensive isolation
            logger.exception('Unexpected translation provider failure: %s', provider)
            provider_errors.append(str(exc))

    for text in missing:
        results[text] = {
            'source': text,
            'translated_text': '',
            'provider': 'none',
            'cached': False,
            'error': 'Tərcümə xidməti hazırda əlçatan deyil.',
        }

    if unique_texts and not any(item.get('translated_text') for item in results.values()):
        raise TranslationError(
            'Tərcümə xidməti hazırda əlçatan deyil. '
            + (' '.join(provider_errors[-2:]) if provider_errors else '')
        )

    return [
        results.get(text) or {
            'source': text,
            'translated_text': '',
            'provider': 'none',
            'cached': False,
            'error': 'Tərcümə alınmadı.',
        }
        for text in cleaned
    ]
