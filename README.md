# fast-whisper

Локальный pipeline для **транскрипции часовых интервью за ~2.5 минуты** на M5 Pro. Вместо облака Fireflies (~10-15 мин) — `mlx-whisper` + `claude -p` напрямую на маке.

## TL;DR

- 1 час аудио → ~2.5 минуты обработки
- Полностью локально (mlx-whisper использует Apple Metal)
- Разметка спикеров (interviewer/candidate) семантически через Claude — без `pyannote` (тот ~15 мин/час)
- Готовый Google Doc с анализом кандидата + полным транскриптом
- Бесплатно: Claude Max покрывает все вызовы через `claude -p`
- Privacy: аудио не уходит в облако

## Когда использовать

- Записи технических собеседований (интервьюер vs кандидат)
- Запись далеко от компа: форвард в Telegram → @MyAssistWork_Bot → Drive URL приходит обратно
- Bulk обработка ночью (десяток интервью × 2.5 мин = 25 мин total)

## Когда НЕ использовать

- 3+ говорящих (LLM diarize начнёт путаться) → fallback на Fireflies (`/transcribe --cloud`)
- Не русский язык (prompt'ы заточены под русский)
- Когда нужен summary для рассылки заказчику (Fireflies даёт structured summary с шерингом)

---

## Архитектура

```
┌──────────────────────────────────────────────────────────────┐
│  Source                                                       │
│  ├── Telegram chat (forward audio → @MyAssistWork_Bot)       │
│  ├── Google Drive folder/file ID                              │
│  └── Local path (~/Projects/iDev/записи собесов/X.m4a)       │
└──────────────┬───────────────────────────────────────────────┘
               ▼
┌──────────────────────────────────────────────────────────────┐
│  Alice (openclaw в Docker)                                    │
│  ├── Получает audio через TG                                  │
│  ├── Сохраняет в ~/.openclaw/media/inbound/                  │
│  └── Парсит /transcribe → curl host bridge                    │
└──────────────┬───────────────────────────────────────────────┘
               ▼ HTTP POST host.docker.internal:9999/transcribe
┌──────────────────────────────────────────────────────────────┐
│  Host bridge (server.py под launchd)                          │
│  Принимает: {audio_path, candidate_name, folder_id}          │
│  Возвращает: {url, elapsed_seconds, candidate}               │
└──────────────┬───────────────────────────────────────────────┘
               ▼ subprocess
┌──────────────────────────────────────────────────────────────┐
│  orchestrator.py                                              │
│  ├── Stage 1: mlx-whisper                       ~95 сек/час   │
│  │   Apple Metal accelerated, 37× realtime                   │
│  │   Output: JSON с segment-level timestamps                 │
│  ├── Stage 2: process.py (claude -p, один вызов) ~45 сек     │
│  │   Промпт: разметить speakers + сделать анализ             │
│  │   Output: ===TURNS=== JSON + ===ANALYSIS=== markdown      │
│  └── Stage 3: Google Drive upload               ~5 сек        │
│      Combine analysis.md + diarized.txt → Google Doc         │
└──────────────┬───────────────────────────────────────────────┘
               ▼
       Drive URL → Alice → Telegram reply
```

## Скорость на 1 час аудио

| Pipeline | Время | Speakers | Cost | Privacy |
|----------|-------|----------|------|---------|
| **fast-whisper** | **~2.5 мин** | ✅ semantic | $0 | local |
| Fireflies.ai | ~10-15 мин | ✅ acoustic | $$ | cloud |
| pyannote (whisperx CPU+int8) | ~25 мин | ✅ acoustic | $0 | local |
| mlx-whisper только (без speakers) | ~1.5 мин | ❌ flat | $0 | local |

**Bottleneck:** mlx-whisper (~92 сек на час). Дальше срезать можно только переходом на M-чип следующего поколения или GPU-сервер.

## Технологический стек

| Слой | Что | Зачем |
|------|-----|-------|
| Транскрипция | `mlx-whisper` + `mlx-community/whisper-large-v3-turbo` | Apple Metal, 37× realtime |
| LLM (diarize + analyze) | Claude Max через `claude -p` subprocess | Бесплатно (Max покрывает), один вызов на оба |
| Bridge | Python `http.server` (stdlib) | Без зависимостей, ~140 строк |
| Auto-start | `launchd` (`com.kuznetsov.transcribe-server`) | KeepAlive=true, запуск при boot |
| Storage | Google Drive (через OAuth `~/.transcribe/idev.json`) | Та же папка что у Fireflies workflow |
| Frontend | Alice (openclaw в Docker) с `customCommand: /transcribe` | Уже есть TG-бот |
| Anti-hallucination | `--condition-on-previous-text False`, `--no-speech-threshold 0.6` | Убирает "да, да, да..." на конце |

## Файлы проекта

Все рабочие артефакты живут в `~/.claude/skills/transcribe/` (часть Claude Code skill). Здесь — симлинки + документация.

```
fast-whisper/
├── README.md                       # этот файл
├── ARCHITECTURE.md                 # детально про каждую стадию + промпты
├── INSTALL.md                      # как развернуть на новом маке
├── BENCHMARKS.md                   # реальные замеры (Павленко, sample, конкуренция)
├── scripts/                        # копии актуальных скриптов
│   ├── orchestrator.py             # E2E pipeline, stdout = Drive URL
│   ├── process.py                  # combined diarize+analyze (один claude -p)
│   ├── server.py                   # HTTP bridge :9999 (3 источника + /recent)
│   ├── tg_download.py              # скачивание audio из любого Telegram чата
│   ├── drive_download.py           # скачивание из Google Drive по file_id/URL
│   ├── diarize.py                  # standalone diarize (legacy)
│   └── analyze.py                  # standalone analyze (legacy)
├── launchd/
│   └── com.kuznetsov.transcribe-server.plist  # симлинк на ~/Library/LaunchAgents/
└── skill/
    └── SKILL.md                    # симлинк на ~/.claude/skills/transcribe/SKILL.md
```

## Использование

### Через REST bridge — три источника аудио

Bridge принимает один из трёх descriptor'ов в `POST /transcribe`:

**1) Локальный файл:**
```bash
curl -X POST http://127.0.0.1:9999/transcribe \
  -H 'Content-Type: application/json' \
  -d '{"audio_path": "/path/to/audio.m4a", "candidate_name": "Иванов"}'
```

**2) Telegram чат — bridge сам скачает (нужен Telethon session + `TG_API_ID`/`TG_API_HASH`):**
```bash
curl -X POST http://127.0.0.1:9999/transcribe \
  -H 'Content-Type: application/json' \
  -d '{"tg": {"chat": "Sales Department"}, "candidate_name": "Иванов"}'
# или конкретное сообщение: {"tg": {"chat": "...", "message_id": 12345}}
# или все audio за последние 24h: {"tg": {"chat": "...", "all_recent": true}}
```

**3) Google Drive ссылка/ID:**
```bash
curl -X POST http://127.0.0.1:9999/transcribe \
  -H 'Content-Type: application/json' \
  -d '{"drive": {"file_id_or_url": "https://drive.google.com/file/d/ABC/view"}, "candidate_name": "Иванов"}'
```

Ответ во всех случаях:
```json
{"url": "https://docs.google.com/document/d/.../edit", "elapsed_seconds": 145, "candidate": "Иванов"}
```

### Recent log — recovery после сбоев

Bridge ведёт `~/.transcribe/recent.jsonl` — каждый успешный transcribe появляется там. Если клиент потерял URL (sendMessage fail / restart / network glitch) — можно дёрнуть:

```bash
curl 'http://127.0.0.1:9999/recent?limit=5'
# {"recent": [{"ts": "...", "url": "...", "candidate": "...", "audio_basename": "..."}, ...]}
```

Решает реальный кейс: Alice вызвала bridge → pipeline отработал → sendMessage в Telegram упал с network error → Alice не помнит URL после restart. Теперь на любой «где транскрипт?» она сначала дёрнет `/recent` и кинет последний.

### Из Claude Code (разработчик)

```bash
# Прямой запуск orchestrator (без bridge)
python3 ~/.claude/skills/transcribe/scripts/orchestrator.py \
    "/path/to/audio.m4a" "Иванов" "<DRIVE_FOLDER_ID>"
# stdout: Drive URL
```

### Только скачать (без транскрипции)

`POST /download` принимает те же `tg`/`drive` дескрипторы, что `/transcribe` — но просто кладёт файл в `~/.openclaw/media/inbound/` и возвращает path. Полезно, например, когда хочешь сначала склеить два TG-голосовых через ffmpeg, потом transcribe одним файлом.

### Через Алису (рекомендуемый workflow)

1. Форвардни запись собеса в `@MyAssistWork_Bot`
2. Напиши `/transcribe` (или просто «протранскрибируй кандидата Иванова»)
3. Через ~2.5 минуты Алиса вернёт Drive URL

Под капотом: openclaw container получает audio → парсит /transcribe → curl host.docker.internal:9999 → orchestrator → Drive URL → reply.

### Fallback на Fireflies (для multi-speaker / нерусских / debug)

```bash
/transcribe --cloud
```

Старый pipeline через Fireflies API сохранён в SKILL.md (раздел «Cloud backend»).

## Зависимости (на host)

| Что | Установка | Проверка |
|-----|-----------|----------|
| `mlx_whisper` | `uv tool install mlx-whisper` | `which mlx_whisper` |
| `ffmpeg` | `brew install ffmpeg` | `which ffmpeg` |
| `claude` (Claude Code CLI) | DMG с claude.com | `which claude && claude --version` |
| Google API | `pip install google-api-python-client google-auth` (через `--user` или uv) | `python3 -c "from googleapiclient.discovery import build"` |
| Drive OAuth token | копия из `~/Projects/secrets/idev.json` → `~/.transcribe/idev.json` | `ls ~/.transcribe/idev.json` |

Подробно про каждую — в `INSTALL.md`.

## Известные ограничения

1. **TCC permission на launchd процессе.** macOS блокирует доступ к `~/Projects/`, `~/Desktop/`, `~/Documents/` для процессов запущенных под launchd без явного user-trigger. Поэтому creds лежат в `~/.transcribe/` (TCC-safe).
2. **Конкуренция за `claude-max-api-proxy`.** Если параллельно идёт активная Claude Code сессия — `process.py` может ждать ~5 минут вместо 45 секунд (proxy throttling). В реальном use case с Алисой (когда юзер далеко от компа) этой проблемы нет.
3. **Hallucination на длинных тишинах.** Whisper иногда выдаёт повторение "да, да, да..." на хвосте если тишина >30 сек. Лечится флагами `--no-speech-threshold 0.6 --condition-on-previous-text False` (уже включены в orchestrator).
4. **3+ говорящих ломает LLM diarize.** Промпт заточен на 2 спикера (interviewer/candidate). Для дискуссии с 3+ — нужен pyannote или Fireflies.
5. **Только русский** в текущей версии. Промпты в process.py на русском, поменять — отредактировать `process.py` и перезапустить (без перезапуска server.py — он subprocess'ит каждый раз).
6. **Haiku-4 не справляется с tool-use по TOOLS.md.** Если интегрируешь с openclaw-based ботом — поставь Sonnet (`agents.defaults.model.primary` в openclaw.json). Haiku видит Groq STT в context и довольствуется кратким пересказом, не вызывая bridge. Sonnet корректно читает инструкции и делает Bash → curl bridge.
7. **Persistent venv в `~/.transcribe/venv`.** Telethon нельзя поставить в system Python (несовместим формат session с новой версией) и нельзя вызывать через `uv run --with` каждый раз (~30 sec startup). Решение — отдельный venv на 3.13 + pip install telethon + google-api-python-client. Bridge запускает скрипты через `~/.transcribe/venv/bin/python`.

## Метрики на реальных данных

| Файл | Длительность | Total | mlx | claude | upload |
|------|--------------|-------|-----|--------|--------|
| Павленко (без конкуренции) | 59 мин | ~145 сек est. | 92 сек | 45 сек | 5 сек |
| Павленко (с активной CC сессией) | 59 мин | 385 сек | 66 сек | 314 сек | 5 сек |
| Sample 8.4 мин (через bridge) | 8.4 мин | 40 сек | 8.7 сек | 25 сек | 5 сек |

Подробнее в `BENCHMARKS.md`.

## Будущие улучшения (не сделаны)

- [ ] Auto-detect candidate name из контекста TG чата (сейчас default «Кандидат»)
- [ ] Поддержка >2 спикеров через flag `--speakers 3` (хотя acoustic нужнее тогда)
- [ ] Кэширование mlx-whisper результата (если файл уже обрабатывался — не делать заново)
- [ ] Параллельный запуск mlx + pyannote standalone для случаев когда нужен acoustic
- [ ] Web UI для bulk обработки папки
- [ ] Auto-trigger на upload в watched Drive folder (вместо команды)
- [ ] Передавать `parent_folder_id` динамически — обнаруживать папку кандидата автоматически
- [ ] Auto-склейка нескольких TG-голосовых в одно (если юзер шлёт несколько частей одного интервью)
- [ ] Idempotency keys на bridge — не запускать повторный transcribe того же файла

## История

Создан 2026-04-25 после исследования что Fireflies даёт ~10-15 минут на час, а нам нужно ~2 минуты для удалённой работы (форварднул собес в Алису → Drive URL пришёл).

Базовая идея пришла из X-поста про `Insanely Fast Whisper` (8.8K stars, GPU-only через Flash Attention 2). На Mac не работает — Flash Attention CUDA-only. Заменили на `mlx-whisper` (Apple MLX framework), получили те же скорости.

Diarization через `pyannote.audio` оказалась медленной на CPU/MPS (~15-25 мин/час) — заменили на семантическую разметку через `claude -p`. Для собесов где роли явно различимы это работает не хуже acoustic.

## Связанные проекты

- `~/.claude/skills/transcribe/` — Claude Code skill (главный entry-point)
- `~/Projects/Personal projects/alice-assistant/` — НЕ TG бот, а 3D VRM визуализация на планшете
- `~/Projects/chat bots/Alice My assistant/` — настоящий код TG-бота Алисы (openclaw)
- `~/Projects/chat bots/BOTS.md` — реестр всех TG-ботов
