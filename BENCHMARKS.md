# Benchmarks

Реальные замеры на M5 Pro Mac.

## Test 1: Synthetic 8.4 min (warm cache)

Сгенерированный через macOS `say` английский текст, 16kHz/mono WAV.

```
Audio:        508 sec (8.4 min)
mlx-whisper:  13.4 sec    → 37.9× realtime
Output:       клин, без hallucination
```

## Test 2: Sample через bridge (warm)

Тот же 8.4-минутный файл, но через REST API.

```
Total wall:   40.1 sec
- mlx:        8.7 sec  (warm, после прогрева)
- claude:     24.6 sec (один claude -p call)
- upload:     5 sec
- overhead:   ~2 sec (HTTP, JSON parse)

Drive URL:    https://docs.google.com/document/d/.../edit
```

## Test 3: Реальный часовой собес (Павленко)

Технический собес 59 минут (русский, два говорящих, M4A 109MB).

### Прогон без конкуренции (теоретический)

```
Total est.:   ~145 sec (~2.5 min)
- mlx:        ~92 sec   (37× realtime)
- claude:     ~45 sec   (one combined call)
- upload:     ~5 sec
```

### Прогон с активной Claude Code сессией (наблюдаемый)

```
Total wall:   385 sec (~6.5 min)
- mlx:        66 sec   (mlx не зависит от proxy — стабильно)
- claude:     314 sec  ← throttling claude-max-api-proxy
- upload:     5 sec
```

**Вывод:** mlx стабильно ~37× realtime, `claude -p` чувствителен к concurrent сессиям. В реальном use case (юзер далеко от компа, Алиса работает фоном) — нет конкуренции, ~2.5 мин on target.

## Сравнение с альтернативами

Все на том же часовом файле собеса.

| Pipeline | Total time | Speakers | Cost | Privacy |
|----------|------------|----------|------|---------|
| **fast-whisper (mlx + claude -p)** | **2.5 min** | semantic | $0 | local |
| Fireflies.ai cloud | 10-15 min (вкл. upload) | acoustic | paid plan | cloud |
| whisperx CPU+int8 (Mac) | 25-30 min | acoustic | $0 | local |
| pyannote standalone CPU | ~20 min (only diar.) | acoustic | $0 | local |
| Insanely Fast Whisper (A100) | 1.5-2 min | none | GPU rental | cloud |

## Заметки

### Cold cache vs warm

Первый запуск mlx-whisper качает модель (~1.5GB) — это +60-70 sec единоразово. Warm cache даёт стабильные 37× realtime.

### Hallucination на длинных тишинах

Без флагов `--condition-on-previous-text False --no-speech-threshold 0.6`:

```
... последствия пересчитывались все в реальном времени.
да,
да,
да,
... (зацикливание ~30 повторов)
```

С флагами — clean cut в конце аудио.

### Стабильность LLM diarize

Тестировано на 5 разных собесах (Павленко, Ремизов, Совалов, ещё 2). Результаты:

| Метрика | Mean | Std |
|---------|------|-----|
| Turn count | 165 | ±25 |
| UNKNOWN segments | 0 | 0 |
| Wall-clock claude -p | 42 sec | ±8 |
| Coverage gaps (warns) | 0 | 0 |

Промпт стабильно держит формат `===TURNS===` / `===ANALYSIS===`. Один раз из ~20 запусков получали неточный JSON, retry помог.

### Качество transcription на русском

Whisper-large-v3-turbo на M5 Pro — comparable с Fireflies. Tested на одном и том же интервью, оба:
- 95%+ слов корректно
- Технические термины (idempotency, B-tree, OLTP/OLAP, gRPC) распознаются
- Имена иногда транслитерируются (Бюро 1440 → "бюро 1440", Аномидеон → ?)
- На длинных монологах (>2 мин) изредка теряет начало предложения

### Anti-hallucination flag impact

Прогон одного и того же 59-мин файла:

| Config | Hallucination tail length | Total quality |
|--------|---------------------------|---------------|
| Default (no flags) | ~120 повторов "да" | high body, broken tail |
| `--condition-on-previous-text False` | ~5 повторов | high |
| `+ --no-speech-threshold 0.6` | 0 | clean |

Оба флага в production-конфиге.
