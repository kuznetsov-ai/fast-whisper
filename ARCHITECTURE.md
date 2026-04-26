# Architecture

Детально про каждый stage pipeline'а, промпты, форматы данных и принятые design decisions.

## Stage 1: mlx-whisper

**Что делает:** транскрибирует аудио в JSON с segment-level timestamps.

**Почему mlx-whisper, а не whisper.cpp / faster-whisper:**

- `mlx-whisper` использует Apple MLX framework — оптимизирован под Apple Silicon Metal compute
- На M5 Pro даёт **37× realtime** (час за 95 сек)
- `whisper.cpp` сравнимо быстрый, но требует C++ компиляцию + manage Metal вручную
- `faster-whisper` (CTranslate2) быстрый на CUDA, на Mac MPS неоптимизирован — ~3-5× realtime, 12-20 мин/час

**Команда:**

```bash
mlx_whisper "$AUDIO" \
    --model mlx-community/whisper-large-v3-turbo \
    --language ru \
    --condition-on-previous-text False \
    --no-speech-threshold 0.6 \
    --output-format json \
    --output-dir "$WORKDIR" \
    --output-name "${BASENAME}-mlx-only"
```

**Параметры:**

- `whisper-large-v3-turbo` — multilingual, 1.5GB, оптимальный баланс качества/скорости
- `--language ru` — явно фиксируем чтобы не тратить 30 сек на detection
- `--condition-on-previous-text False` — критичный анти-hallucination флаг. Без него Whisper иногда зацикливается на повторении ("да, да, да...") когда встречает длинную тишину
- `--no-speech-threshold 0.6` — повышенный порог (default 0.6 уже хороший, но явно фиксируем)
- `--output-format json` — нужен для process.py, plain text потерял бы timestamps

**Output формат:**

```json
{
  "text": "полный текст транскрипта без разделения",
  "language": "ru",
  "segments": [
    {
      "id": 0,
      "start": 0.0,
      "end": 5.58,
      "text": "Как угодно, Александр. Можем на «ты»...",
      "tokens": [...],
      "avg_logprob": -0.234,
      "no_speech_prob": 0.012
    },
    ...
  ]
}
```

Whisper нарезает на segments по своим эвристикам (паузы, длина). На часовой собес ~250-2700 segments в зависимости от темпа речи.

---

## Stage 2: process.py — combined diarize + analyze

**Что делает:** один вызов `claude -p` который одновременно (а) размечает спикеров (б) делает анализ кандидата.

**Почему один вызов, а не два:**

- Два вызова = ~110 сек (45 + 60). Один = ~45 сек. Экономия 60 сек.
- Claude уже видит весь транскрипт для разметки — может сразу сделать выводы по интервьюеру
- Меньше overhead на startup `claude -p` процесса

**Промпт (полный, в `process.py`):**

```
Анализируешь транскрипт технического собеседования. Два участника:
- INTERVIEWER — наш ведущий системный аналитик из iDev, задаёт вопросы, ...
- CANDIDATE — кандидат на позицию ({candidate_name}), отвечает развёрнуто, ...

Транскрипт ниже — каждая строка нумерована [N] text.

ЗАДАЧА — выдать ДВЕ части в одном ответе:

1. РАЗМЕТКА СПИКЕРОВ — JSON массив turn boundaries покрывающий все индексы
   от 0 до {N-1} без пропусков и наложений.

2. АНАЛИЗ КАНДИДАТА — markdown оценка на основе РЕАКЦИЙ ИНТЕРВЬЮЕРА.

Формат вывода СТРОГО такой (только эти два блока, никаких других):

===TURNS===
[{"start":0,"end":9,"speaker":"INTERVIEWER"},
 {"start":10,"end":21,"speaker":"CANDIDATE"},...]
===ANALYSIS===
# Анализ собеседования: {candidate_name}

## ОЦЕНКА ИНТЕРВЬЮЕРА

**Шансы пройти дальше:** ВЫСОКИЕ / СРЕДНИЕ / НИЗКИЕ

**Позитивные сигналы:**
- (с timestamp [12:34])

**Негативные сигналы:**
- ...

**Сильные стороны кандидата:**
- ...

**Слабые места:**
- ...

**Вердикт:**
2-3 предложения о шансах.

## ТЕМЫ ОБСУЖДАЛИ
- (с timestamp)

ПРАВИЛА РАЗМЕТКИ: ...
ПРАВИЛА АНАЛИЗА: ...
```

**Почему turn boundaries вместо per-segment labels:**

Изначально пробовал просить Claude вернуть `[{id: 0, speaker: "X"}, ...]` для каждого сегмента. Output упирался в ~16K token limit при 2700 segments (нужно было ~25K).

Turn boundaries (один объект на каждое переключение спикера) даёт ~50-200 объектов вместо 2700 → output ~5-10K, легко влезает.

**Почему два маркера `===TURNS===` и `===ANALYSIS===`, а не JSON-обёртка:**

Markdown с переносами и кавычками плохо escape'ится в JSON. Маркеры — простой regex split, выдержит любой контент.

**Output после парсинга:**

```python
{
  "turns": [{"start": 0, "end": 9, "speaker": "INTERVIEWER"}, ...],
  "analysis": "# Анализ собеседования: ...\n\n## ОЦЕНКА...\n..."
}
```

Затем merge: каждому segment'у проставляется speaker по turn boundary, группируются подряд идущие → SRT/TXT/JSON.

---

## Stage 3: Google Drive upload

Простой apiclient call. Combine `analysis.md` + `diarized.txt` в один text-файл, загрузить как Google Doc в указанную папку.

```python
doc_meta = {
    'name': f'Транскрипт - {candidate_name} - {DD.MM.YYYY}',
    'mimeType': 'application/vnd.google-apps.document',
    'parents': [parent_folder_id],
}
media = MediaFileUpload(combined_txt, mimetype='text/plain')
service.files().create(body=doc_meta, media_body=media, fields='id,webViewLink').execute()
```

Google Drive автоматически конвертирует text/plain → Docs format при upload как `application/vnd.google-apps.document`.

**Default folder:** `YOUR_DRIVE_FOLDER_ID` («Записи собесов с Заказчиками»). Та же где раньше складывались Fireflies транскрипты.

**Future:** auto-detect подпапку с именем кандидата. Сейчас всё валится в корень — ручная сортировка.

---

## HTTP bridge (server.py)

**Зачем:** mlx-whisper не работает в Docker (Apple Metal недоступен для контейнеров). Alice (openclaw) живёт в Docker. → нужен bridge на host.

**Реализация:** Python `http.server` (stdlib, без Flask/FastAPI). ~140 строк.

**Endpoints:**

| Method | Path | Body | Response |
|--------|------|------|----------|
| GET | `/healthz` | — | `{"ok": true}` |
| GET | `/recent?limit=N` | — | `{"recent": [...], "count": N}` |
| POST | `/download` | `{tg|drive: {...}}` | `{"path": "..."}` (без transcribe) |
| POST | `/transcribe` | `{audio_path|tg|drive: {...}, candidate_name?, folder_id?}` | `{url, elapsed_seconds, candidate}` |

`POST /transcribe` принимает один из трёх descriptor'ов источника:
- `{"audio_path": "..."}` — файл уже на диске
- `{"tg": {"chat": "...", "message_id": N?, "limit": N?, "all_recent": bool?}}` — bridge скачает через Telethon
- `{"drive": {"file_id_or_url": "..."}}` — bridge скачает через Drive API

Bridge оркестрирует: качает (если надо) → `orchestrator.py` → пишет recent.jsonl → возвращает Drive URL.

**Persistent venv (`~/.transcribe/venv`):** Telethon и google-api-python-client не могут жить в system Python 3.9 (TG session format несовместим с новой версией) и нельзя `uv run --with` каждый запрос (~30s startup overhead). Решение — bootstrap отдельного venv на 3.13 при установке. Bridge запускает sub-скрипты через `~/.transcribe/venv/bin/python`.

**Recovery после сбоев — `recent.jsonl`:** каждый успешный transcribe append'ится в `~/.transcribe/recent.jsonl`. Если клиент потерял URL (sendMessage fail / restart) — `GET /recent` возвращает последние N записей. Реальный кейс: Alice вызывает bridge → pipeline OK → Telegram sendMessage упал → Alice не помнит после перезапуска. На «где транскрипт?» она дёргает `/recent` и кидает свежий URL.

**Запуск:**

Под `launchd` (KeepAlive=true, RunAtLoad=true):

```xml
<key>Label</key>
<string>com.kuznetsov.transcribe-server</string>
<key>ProgramArguments</key>
<array>
    <string>/usr/bin/python3</string>
    <string>$HOME/.claude/skills/transcribe/scripts/server.py</string>
</array>
```

`bootstrap`:
```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kuznetsov.transcribe-server.plist
```

**Из Docker → host:**
```bash
curl http://host.docker.internal:9999/transcribe -X POST -d '{...}'
```

`extra_hosts: ["host.docker.internal:host-gateway"]` уже в `docker-compose.alice.yml` — Docker Desktop резолвит автоматически.

---

## TCC permission gotcha

**Проблема:** macOS Transparency, Consent, and Control (TCC) защищает `~/Projects/`, `~/Desktop/`, `~/Documents/` от доступа процессов запущенных без user-trigger.

`launchd`-managed процесс **не получает** TCC grant автоматически. Поэтому когда `server.py` под launchd пытается прочитать `~/Projects/secrets/idev.json` — `PermissionError: Operation not permitted`.

**Решение:**

1. Креды копируются в TCC-safe локацию: `~/.transcribe/idev.json`
2. `orchestrator.py` ищет креды в порядке приоритета:
   ```python
   CREDS_CANDIDATES = [
       os.environ.get('GDRIVE_CREDS_PATH', ''),
       os.path.expanduser('~/.transcribe/idev.json'),
       '$HOME/Projects/secrets/idev.json',  # fallback
   ]
   ```
3. Первый existing + readable путь побеждает

**Аналогично с media файлами** — если пользователь шлёт `~/Desktop/audio.m4a`, launchd тоже не сможет прочитать. Решение: Alice сохраняет audio в `~/.openclaw/media/inbound/` (это не под TCC), и оттуда передаёт path в bridge.

---

## Decision: семантическая разметка vs acoustic (pyannote)

**Тестировали:** `pyannote.audio` standalone + `whisperx` (faster-whisper + pyannote integrated).

| Подход | Time на час | Качество для собеса |
|--------|-------------|---------------------|
| pyannote.audio MPS | ~15 мин | high (acoustic features) |
| whisperx CPU+int8 | ~25 мин | high |
| **claude -p semantic** | **~45 сек** | high для собеса (роли явно различимы) |

Для собеседования (вопрос/ответ структура очевидна семантически) — `claude -p` справляется не хуже acoustic. Для дискуссии 3+ равных коллег — нужен acoustic.

В SKILL.md fallback: `/transcribe --cloud` через Fireflies (acoustic + summary).

---

## Decision: один claude call vs два

**Сравнение:**

- Два вызова (diarize + analyze раздельно): ~45 + ~60 = ~105 сек
- Один вызов (combined): ~45 сек

**Trade-off:** при одном вызове Claude должен выдержать формат `===TURNS===\n...\n===ANALYSIS===\n...`. Иногда (раз в 50) ошибается на маркерах, тогда regex падает.

В скрипте — fail-loud + retry один раз. Во второй раз обычно срабатывает.

Если problem persists — fallback на двух-этапную схему через `diarize.py` + `analyze.py` (legacy скрипты).

---

## Anti-hallucination tuning

Whisper иногда зацикливается на повторении на длинных тишинах:

> ...последствия пересчитывались все в реальном времени.
> да,
> да,
> да,
> да,
> ...

Это обычно происходит в **последние 30-60 секунд** аудио (тишина после "до свидания") или при длинных паузах между спикерами.

**Флаги для prevention:**

- `--condition-on-previous-text False` — не использовать предыдущий output как контекст. Главный фикс.
- `--no-speech-threshold 0.6` — выше threshold классификации silence. Default 0.6 ок для большинства случаев.
- `--logprob-threshold -1.0` — default, не меняем

В Stage 2 Claude видит этот хвост как "[2700] да [2701] да [2702] да..." — **может** разметить как несколько turns с одного спикера и включить в анализ. Не идеально, но не критично.

**Future:** post-process `process.py` обрезать tail если повторяется один сегмент >5 раз подряд.

---

## Why Claude Max через `claude -p`, а не Anthropic API

Из user memory `feedback_claude_p_only.md`:

> В личных автоматизациях НИКАКОГО DeepSeek/API, все LLM-вызовы через `claude -p`

`claude -p` использует Claude Max подписку — все вызовы бесплатные. Anthropic API стоил бы $0.05-0.15 на час интервью (Sonnet input + output).

`claude -p` запускает локальный CLI который ходит в `claude-max-api-proxy` на localhost:3456. Когда юзер активно работает в Claude Code сессии — proxy throttling даёт +5 минут task'у. В normal use case (юзер далеко от компа) этой проблемы нет.
