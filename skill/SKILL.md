---
name: transcribe
description: Транскрипция аудио/видео собеседований локально через mlx-whisper + Claude (~3 мин на час, default) или через Fireflies.ai (--cloud, fallback). Из Google Drive или Telegram. Разметка спикеров через Claude по содержанию + анализ кандидата с timestamps. Сохранение в Google Drive.
---

Транскрибируешь и анализируешь собеседования. Два backend'а:
- **`local` (default)** — mlx-whisper на M-чипе + Claude разметка/анализ. ~3 мин на час, без upload, бесплатно, privacy
- **`--cloud`** — Fireflies.ai (старый pipeline). ~10-15 мин на час, в облаке. Используется как fallback или явно по запросу

## Режим работы

Default: **local**. Если пользователь сказал "через Fireflies" / "в облаке" / "--cloud" / "через FF" — использовать cloud.

Если задача нестандартная (3+ говорящих, plain monologue без интервьюера, не русский) — local может справиться хуже acoustic diarization. Тогда явно предложить cloud.

## Где ты запущен — на host или в Alice (Docker)?

```bash
test -f /.dockerenv && echo "DOCKER" || echo "HOST"
```

- **HOST** (обычная Claude Code сессия): запускай orchestrator.py напрямую через subprocess (см. ниже)
- **DOCKER** (вызвана из Alice / openclaw container): MLX внутри Docker не работает (Apple Metal недоступен). Делай **HTTP call на host bridge** — тогда orchestrator выполнится на хосте.

Bridge URL:
- из Docker: `http://host.docker.internal:9999/transcribe`
- с host: `http://127.0.0.1:9999/transcribe`

Если bridge не отвечает (`curl /healthz` !== `{"ok":true}`) — поднять:
```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kuznetsov.transcribe-server.plist 2>/dev/null
sleep 2
curl -s http://host.docker.internal:9999/healthz || curl -s http://127.0.0.1:9999/healthz
```

### Bridge API

```bash
curl -X POST http://host.docker.internal:9999/transcribe \
  -H 'Content-Type: application/json' \
  -d '{"audio_path": "$HOME/.openclaw/media/inbound/X.m4a",
       "candidate_name": "Иванов",
       "folder_id": "YOUR_DRIVE_FOLDER_ID"}'
```

Ответ:
```json
{"url": "https://docs.google.com/document/d/.../edit?usp=drivesdk",
 "elapsed_seconds": 195.4,
 "candidate": "Иванов"}
```

`audio_path` — это **путь на host** (внутри Docker `/root/.openclaw/media/inbound/X.m4a` ↔ host `$HOME/.openclaw/media/inbound/X.m4a` — bridge принимает host пути).

## Определение источника

### Источник A: Медиа из Telegram
Пользователь отправил m4a/mp3/ogg/mp4 в чат, или дал ссылку `t.me/c/<id>/<msg>`.

### Источник B: Медиа из Google Drive
Пользователь дал URL или ID папки/файла. Default папка: `YOUR_DRIVE_FOLDER_ID` (Записи собесов с Заказчиками).

### Источник C: Локальный путь
Пользователь дал прямой путь к файлу (например `~/Projects/iDev/записи собесов/X.m4a`). Это уже готовый local путь — переходить сразу к транскрипции.

## Креды

- **Google Drive OAuth токен**: `$HOME/Projects/secrets/idev.json` (Drive + Gmail scopes)
- **Fireflies API Key**: `${FIREFLIES_API_KEY}` (только для --cloud)
- **Telegram API**: `~/.openclaw/user.session` + `api_id`/`api_hash` из `~/Projects/secrets/secrets.md`
- **Claude CLI**: `claude -p` (Max покрывает, не использовать API)

## Зависимости (проверить при первом запуске)

- `mlx_whisper` CLI — `which mlx_whisper` (если нет: `uv tool install mlx-whisper`)
- `ffmpeg` — `which ffmpeg`
- `claude` CLI — `which claude`

---

## Шаг 1: Получить локальный файл

### Если источник A (Telegram)

Файлы из бота сохраняются в `~/.openclaw/media/inbound/`. Найти свежий:
```bash
ls -lt ~/.openclaw/media/inbound/ | grep -iE '\.(m4a|mp3|ogg|opus|wav|aac|flac|mp4|mov|mkv|webm|avi)' | head -5
```

Если файл >20MB — он не мог прийти через Bot API. Качать через Telethon User API (см. шаг 2 в старой версии файла, всё ещё применимо):
```python
# Use ~/.openclaw/user.session, api_id/api_hash from secrets.md
# Save to ~/.openclaw/media/inbound/
```

### Если источник B (Drive)

```python
import warnings; warnings.filterwarnings('ignore')
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload
import io, os

creds = Credentials.from_authorized_user_file('$HOME/Projects/secrets/idev.json', ['https://www.googleapis.com/auth/drive'])
service = build('drive', 'v3', credentials=creds)

FILE_ID = 'REPLACE'
LOCAL_PATH = f'/tmp/transcribe-cache/{FILE_ID}.m4a'
os.makedirs('/tmp/transcribe-cache', exist_ok=True)
request = service.files().get_media(fileId=FILE_ID)
with open(LOCAL_PATH, 'wb') as f:
    downloader = MediaIoBaseDownload(f, request, chunksize=10*1024*1024)
    done = False
    while not done:
        _, done = downloader.next_chunk()
print(f'downloaded to {LOCAL_PATH}')
```

Папка → перебрать `files().list(q=f"'{FOLDER_ID}' in parents")`, рекурсивно собрать аудио/видео, спросить пользователя какие транскрибировать.

### Если источник C (Local path)

Сразу к шагу 2.

---

## Шаг 2: Локальный backend (default)

### 2.1 — Транскрипция через mlx-whisper

```bash
FILE="/path/to/audio"
OUTDIR="/path/to/output"  # обычно `dirname($FILE)/transcripts/`
NAME="basename-without-ext"

mlx_whisper "$FILE" \
    --model mlx-community/whisper-large-v3-turbo \
    --language ru \
    --condition-on-previous-text False \
    --no-speech-threshold 0.6 \
    --output-format json \
    --output-dir "$OUTDIR" \
    --output-name "${NAME}-mlx-only"
```

**Скорость:** ~92 сек на час аудио на M5 Pro (37× realtime).

**Анти-hallucination флаги:**
- `--condition-on-previous-text False` — не повторяет предыдущий контекст (предотвращает зацикливание)
- `--no-speech-threshold 0.6` — выше порог для тишины (предотвращает "да, да, да..." на конце)

Output: `${OUTDIR}/${NAME}-mlx-only.json` (а также .txt, .srt, .vtt, .tsv для удобства).

### 2.2 — Разметка спикеров + анализ (один claude -p call)

```bash
python3 ~/.claude/skills/transcribe/scripts/process.py \
    "${OUTDIR}/${NAME}-mlx-only.json" \
    "$OUTDIR" \
    "${CANDIDATE_NAME}"
```

**Скорость:** ~60 сек на час аудио (один большой Claude call).

Скрипт делает:
1. Читает mlx-whisper JSON (segments с timestamps)
2. Один `claude -p` call с промптом: разметить speakers (turn boundaries) И сделать анализ кандидата
3. Парсит ответ по маркерам `===TURNS===` и `===ANALYSIS===`
4. Пишет:
   - `${NAME}-diarized.txt` — текст с метками `[mm:ss] INTERVIEWER: ...`
   - `${NAME}-diarized.srt` — субтитры
   - `${NAME}-diarized.json` — структурированный полный output
   - `${NAME}-analysis.md` — markdown анализ кандидата

Если после прогона много `UNKNOWN` segments или warnings про "gap" — что-то пошло не так с output формой. Перезапустить, или fallback на cloud backend.

### Финальный замер для часового файла

```
mlx-whisper:        ~92 сек
process.py (Claude): ~60 сек
─────────────────────
Total:              ~2.5 минуты
```

---

## Шаг 2-cloud: Fireflies backend (`--cloud` флаг)

Если пользователь явно указал `--cloud`/"через Fireflies"/"через FF" — старый pipeline. Шаги:

### 2c.1 — Загрузить файл в Fireflies

Если файл локальный — сначала на Drive (временно публично), потом передать URL в Fireflies:

```python
import warnings; warnings.filterwarnings('ignore')
import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

creds = Credentials.from_authorized_user_file('$HOME/Projects/secrets/idev.json', ['https://www.googleapis.com/auth/drive'])
service = build('drive', 'v3', credentials=creds)

LOCAL_FILE = 'REPLACE'
FILE_NAME = 'REPLACE'

file_metadata = {'name': FILE_NAME}
media = MediaFileUpload(LOCAL_FILE, resumable=True)
uploaded = service.files().create(body=file_metadata, media_body=media, fields='id').execute()
file_id = uploaded['id']
service.permissions().create(
    fileId=file_id,
    body={'type': 'anyone', 'role': 'reader'},
    fields='id'
).execute()
download_url = f'https://drive.google.com/uc?export=download&id={file_id}'

FF_KEY = os.environ['FIREFLIES_API_KEY']
mutation = '''mutation($input: AudioUploadInput) { uploadAudio(input: $input) { success title message } }'''
variables = {'input': {'url': download_url, 'title': FILE_NAME}}
resp = requests.post(
    'https://api.fireflies.ai/graphql',
    json={'query': mutation, 'variables': variables},
    headers={'Authorization': f'Bearer {FF_KEY}', 'Content-Type': 'application/json'}
)
print(resp.json())
service.files().delete(fileId=file_id).execute()
```

Если файл уже в Drive — сделать публичным, передать download URL в Fireflies, после старта upload убрать публичный доступ.

### 2c.2 — Дождаться обработки

`mcp__claude_ai_Fireflies__fireflies_search` каждые 30 сек пока `summary_status` ≠ `processed`. Когда готов — `mcp__claude_ai_Fireflies__fireflies_get_transcript`.

**НЕ использовать FF summary** — он только перечисляет темы без оценки. Анализ делаем сами через Claude (Шаг 3 ниже).

В FF транскрипте спикеры идут как `1:` и `:` — определить кто интервьюер, кто кандидат по контексту.

### 2c.3 — Сформировать тот же вывод что local

Конвертировать FF transcript в формат diarized.txt (`[mm:ss] SPEAKER: text`) и пропустить через тот же `process.py` с флагом `--analyze-only` (анализ без повторной разметки).

---

## Шаг 3: Сохранение и отчёт (общее для обоих backend'ов)

### 3.1 — Загрузить как Google Doc

Документ загружается в **ту же папку** где лежит оригинал (для Drive) или в default папку `YOUR_DRIVE_FOLDER_ID` для TG/local медиа. Сначала проверить подпапку с именем кандидата — если есть, использовать её. Если нет — спросить пользователя.

```python
import warnings; warnings.filterwarnings('ignore')
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

creds = Credentials.from_authorized_user_file('$HOME/Projects/secrets/idev.json', ['https://www.googleapis.com/auth/drive'])
service = build('drive', 'v3', credentials=creds)

# Combine analysis.md + diarized.txt into single doc body
body = open(f'{OUTDIR}/{NAME}-analysis.md').read()
body += '\n\n---\n\n# ПОЛНЫЙ ТРАНСКРИПТ\n\n'
body += open(f'{OUTDIR}/{NAME}-diarized.txt').read()

with open('/tmp/transcript_output.txt', 'w') as f:
    f.write(body)

doc = {
    'name': f'Транскрипт - {CANDIDATE_NAME} - {COMPANY} {DATE}',
    'mimeType': 'application/vnd.google-apps.document',
    'parents': [PARENT_FOLDER_ID]
}
media = MediaFileUpload('/tmp/transcript_output.txt', mimetype='text/plain')
f = service.files().create(body=doc, media_body=media, fields='id,webViewLink').execute()
print(f"Загружено: {f['webViewLink']}")
```

### 3.2 — Compact отчёт в чат

Финальное сообщение строго в этом формате (без "Вот что я сделал", без пояснений процесса):

```
Транскрипт — [Компания] — [Дата]
🔗 [ссылка на Google Doc]

Pipeline: local (~3 мин) | cloud (~12 мин)

───

🎯 Шансы: ВЫСОКИЕ / СРЕДНИЕ / НИЗКИЕ

💪 СИЛЬНЫЕ СТОРОНЫ
──────────────────
• ...

⚠️ СЛАБЫЕ МЕСТА
───────────────
• ...

📋 ВЕРДИКТ
──────────
[2-3 предложения]
```

---

## Важные правила

- **Названия документов ТОЛЬКО на русском:** «Транскрипт - [ФИО] - [Компания] [Дата]»
- **НЕ ИСПОЛЬЗОВАТЬ FF auto-summary** — анализ делает Claude сам (одинаковый prompt и для local, и для cloud)
- **Весь Doc на русском**
- **Удалять временные файлы** после загрузки (`/tmp/transcribe-cache/`, `/tmp/transcript_output.txt`)
- **Public access на Drive файл** убирать сразу после старта Fireflies upload
- **Для файлов >500 МБ** в cloud — предупредить, загрузка будет долгой
- **Если local backend возвращает много UNKNOWN segments или warnings про gap** — диагностировать или fallback на cloud
- **Multi-speaker (3+ участников)** — local Claude diarize может путаться, лучше cloud
- **Если ffmpeg/mlx_whisper/claude отсутствует** — упасть с явной ошибкой и инструкцией установить (`uv tool install mlx-whisper`, `brew install ffmpeg`)
