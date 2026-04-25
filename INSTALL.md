# Install

Развёртывание fast-whisper на новом Mac (Apple Silicon).

## Требования

- macOS на Apple Silicon (M1/M2/M3/M4/M5 или новее) — для MLX
- Claude Code установлен (`/opt/homebrew/bin/claude`)
- Claude Max подписка (для бесплатных `claude -p` вызовов)
- Google Drive API access (OAuth credentials JSON)
- ~5GB свободного места (модели Whisper)

## Шаг 1: System dependencies

```bash
brew install ffmpeg
brew install uv      # если не стоит
```

## Шаг 2: mlx-whisper

```bash
uv tool install mlx-whisper
which mlx_whisper    # должно показать ~/.local/bin/mlx_whisper

# Прогрей модель (скачает ~1.5GB)
mlx_whisper --model mlx-community/whisper-large-v3-turbo --help >/dev/null
```

## Шаг 3: Google API клиент

```bash
pip3 install --user --break-system-packages google-api-python-client google-auth google-auth-oauthlib
# или через uv:
# uv tool install --with google-api-python-client --with google-auth google-api-python-client
```

## Шаг 4: Drive OAuth credentials

Получить `credentials.json` через Google Cloud Console:

1. console.cloud.google.com → APIs & Services → Credentials
2. Create OAuth 2.0 Client ID (Desktop app)
3. Download JSON
4. Запустить first-time auth flow (через любой Python скрипт с `from_authorized_user_file` + initial `flow.run_local_server()`)
5. После first auth, токен сохранится — копировать в TCC-safe локацию:

```bash
mkdir -p ~/.transcribe
cp /path/to/your/credentials.json ~/.transcribe/idev.json
chmod 600 ~/.transcribe/idev.json
```

`~/.transcribe/` — TCC-safe (macOS не блокирует доступ launchd процессам).

## Шаг 5: Клонировать проект

```bash
mkdir -p ~/Projects/Personal\ projects
cd ~/Projects/Personal\ projects
git clone https://github.com/kuznetsov-ai/fast-whisper.git
cd fast-whisper
```

## Шаг 6: Установить scripts

Копируем в `~/.claude/skills/transcribe/` чтобы skill подхватил:

```bash
mkdir -p ~/.claude/skills/transcribe/scripts
cp scripts/*.py ~/.claude/skills/transcribe/scripts/
cp skill/SKILL.md ~/.claude/skills/transcribe/SKILL.md
```

## Шаг 7: Установить bridge как launchd сервис

```bash
cp launchd/com.kuznetsov.transcribe-server.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kuznetsov.transcribe-server.plist

# Проверка
sleep 3
curl -s http://127.0.0.1:9999/healthz
# {"ok": true}
```

## Шаг 8: Конфиг через env vars (опционально)

Чтобы не хардкодить folder ID, можно установить через launchd plist (`EnvironmentVariables`):

```xml
<key>EnvironmentVariables</key>
<dict>
    <key>GDRIVE_CREDS_PATH</key>
    <string>$HOME/.transcribe/idev.json</string>
    <key>GDRIVE_DEFAULT_FOLDER_ID</key>
    <string>YOUR_DRIVE_FOLDER_ID</string>
</dict>
```

## Шаг 9: Тест

```bash
# Подготовь тестовый аудиофайл (любой mp3/m4a, лучше короткий ~1 мин)
TEST_AUDIO=~/path/to/test.m4a

# Прямой запуск orchestrator
python3 scripts/orchestrator.py "$TEST_AUDIO" "ТестовыйКандидат" "YOUR_DRIVE_FOLDER_ID"
# stdout: Drive URL

# Через bridge
curl -X POST http://127.0.0.1:9999/transcribe \
  -H 'Content-Type: application/json' \
  -d "{\"audio_path\": \"$TEST_AUDIO\", \"candidate_name\": \"Тест\", \"folder_id\": \"YOUR_DRIVE_FOLDER_ID\"}"
```

Если оба возвращают URL — всё работает.

## Шаг 10: Интеграция с Telegram-ботом (опционально)

Если у тебя есть openclaw-based бот на Mac:

1. Зарегистрируй кастомную команду `/transcribe` в `~/.openclaw/openclaw.json`:
   ```json
   {"command": "transcribe", "description": "Transcribe audio/video"}
   ```
2. Перезапусти контейнер: `docker restart <openclaw-container>`
3. В docker-compose добавь `extra_hosts: ["host.docker.internal:host-gateway"]` (если нет)
4. SKILL.md уже содержит инструкции для Alice — она подхватит автоматически

## Troubleshooting

### `PermissionError` при чтении creds под launchd

TCC permission. Положи creds в `~/.transcribe/` (не `~/Documents/`, `~/Desktop/`, `~/Projects/`):

```bash
mkdir -p ~/.transcribe
cp /path/to/idev.json ~/.transcribe/
```

### `mlx-whisper` не запускается

```bash
# Проверь что не x86 emulation
arch         # должно быть arm64
python3 -c "import mlx; print(mlx.__version__)"
```

### `claude -p` висит

Конкуренция с активной Claude Code сессией. Закрой сессию или подожди — запросы стоят в очереди. В normal use случае (cron / Alice / удалённо) этого не происходит.

### Healthz отвечает но `/transcribe` падает

Проверь логи:
```bash
tail -f /tmp/transcribe-server.err.log
```

Чаще всего — проблема с Drive creds (TCC) или с путём к audio (тоже TCC).

### Drive upload timeout

Большие файлы (>100MB) и медленный uplink. Подними `TIMEOUT` в `server.py` (default 1800 = 30 мин).
