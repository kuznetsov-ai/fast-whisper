#!/usr/bin/env python3
"""Combined diarization + analysis in a single claude -p call.

Input: mlx-whisper JSON (segments array with timing).
Output:
  - <basename>-diarized.txt   — plain text with [SPEAKER] [mm:ss] markers
  - <basename>-diarized.srt   — subtitle file
  - <basename>-diarized.json  — full structured data (segments + turns + analysis)
  - <basename>-analysis.md    — candidate assessment (the user-facing report)

Why combined: Claude returns both turn boundaries AND analysis in one shot,
saving ~60s vs sequential diarize→analyze pipeline.

Output format from Claude:
  ===TURNS===
  [{"start":0,"end":5,"speaker":"INTERVIEWER"}, ...]
  ===ANALYSIS===
  # Анализ собеседования: <name>
  ...
"""
import json, sys, subprocess, time, re, os
from pathlib import Path

mlx_json = Path(sys.argv[1])
output_dir = Path(sys.argv[2])
candidate_name = sys.argv[3] if len(sys.argv) > 3 else "Кандидат"
output_dir.mkdir(parents=True, exist_ok=True)
basename = mlx_json.stem.replace("-mlx-only", "")

t0 = time.time()
data = json.loads(mlx_json.read_text())
segments = data["segments"]
print(f"loaded {len(segments)} segments", flush=True)

numbered_text = "\n".join(f"[{i}] {s['text'].strip()}" for i, s in enumerate(segments))
print(f"transcript: {len(numbered_text)} chars (~{len(numbered_text)//4} tokens)", flush=True)

PROMPT = f"""Анализируешь транскрипт технического собеседования. Два участника:
- INTERVIEWER — наш ведущий системный аналитик из iDev, задаёт вопросы, направляет беседу, прерывает, говорит "хорошо", "окей", "супер"
- CANDIDATE — кандидат на позицию ({candidate_name}), отвечает развёрнуто, рассказывает об опыте

Транскрипт ниже — каждая строка нумерована [N] text.

ЗАДАЧА — выдать ДВЕ части в одном ответе:

1. **РАЗМЕТКА СПИКЕРОВ** — JSON массив turn boundaries покрывающий все индексы от 0 до {len(segments)-1} без пропусков и наложений.

2. **АНАЛИЗ КАНДИДАТА** — markdown оценка на основе РЕАКЦИЙ ИНТЕРВЬЮЕРА.

Формат вывода СТРОГО такой (только эти два блока, никаких других):

===TURNS===
[{{"start":0,"end":9,"speaker":"INTERVIEWER"}},{{"start":10,"end":21,"speaker":"CANDIDATE"}},...]
===ANALYSIS===
# Анализ собеседования: {candidate_name}

## ОЦЕНКА ИНТЕРВЬЮЕРА

**Шансы пройти дальше:** ВЫСОКИЕ / СРЕДНИЕ / НИЗКИЕ — выбери одно, занять позицию.

**Позитивные сигналы:**
- (с timestamp типа [12:34] из транскрипта если возможно)

**Негативные сигналы:**
- (с timestamp)

**Сильные стороны кандидата:**
- (конкретные темы)

**Слабые места:**
- (конкретные темы где кандидат плавал)

**Вердикт:**
2-3 предложения о шансах. От чего зависит исход.

## ТЕМЫ ОБСУЖДАЛИ
- (с timestamp)

ПРАВИЛА РАЗМЕТКИ:
- Вопрос/команда/направление обсуждения → INTERVIEWER
- Развёрнутый ответ, рассказ опыта, объяснение → CANDIDATE
- Короткие подтверждения ("да", "угу", "ага") принадлежат тому, кто слушает
- Покрытие должно быть полным: первый turn с 0, последний заканчивается {len(segments)-1}

ПРАВИЛА АНАЛИЗА:
- «Супер»/«Отлично»/«Хорошо» интервьюера после ответа = позитив
- Подробный рассказ интервьюера о проекте в финале = продаёт позицию = очень позитивно
- Доп. задание = второй шанс
- Перебивания «я услышал достаточно» = либо позитив (хочет покрыть больше) либо негатив — суди по контексту
- Поправки кандидата = негативный сигнал
- «Это был вопрос с подвохом» = тест, проверь прошёл ли кандидат
- НЕ используй markdown синтаксис вне указанных мест в шаблоне (никаких ```)
- Весь анализ только на русском

Транскрипт ({len(segments)} строк):
{numbered_text}"""

print(f"calling claude -p (combined diarize + analyze)...", flush=True)
t_call = time.time()
proc = subprocess.run(
    ["claude", "-p", "--output-format", "text"],
    input=PROMPT,
    capture_output=True,
    text=True,
    timeout=900,
)
elapsed = time.time() - t_call
print(f"claude -p returned in {elapsed:.1f}s, exit={proc.returncode}", flush=True)

if proc.returncode != 0:
    print(f"FAILED: {proc.stderr[:500]}", flush=True)
    sys.exit(1)

out = proc.stdout.strip()
print(f"output size: {len(out)} chars", flush=True)

m_turns = re.search(r"===TURNS===\s*(\[.*?\])\s*===ANALYSIS===", out, re.DOTALL)
if not m_turns:
    print(f"no TURNS section found in output. First 1000 chars:\n{out[:1000]}", flush=True)
    sys.exit(1)

m_analysis = re.search(r"===ANALYSIS===\s*(.+)$", out, re.DOTALL)
if not m_analysis:
    print(f"no ANALYSIS section", flush=True)
    sys.exit(1)

try:
    turns = json.loads(m_turns.group(1))
except Exception as e:
    print(f"JSON parse error in turns: {e}\nRaw: {m_turns.group(1)[:500]}", flush=True)
    sys.exit(1)

analysis_md = m_analysis.group(1).strip()
print(f"got {len(turns)} turns + {len(analysis_md)} chars analysis", flush=True)

last_end = -1
for t in turns:
    if last_end != -1 and t["start"] != last_end + 1:
        print(f"  WARN: gap between turn ending at {last_end} and next at {t['start']}", flush=True)
    last_end = t["end"]
if last_end != len(segments) - 1:
    print(f"  WARN: coverage ends at {last_end}, expected {len(segments)-1}", flush=True)

for seg in segments:
    seg["speaker"] = "UNKNOWN"
for t in turns:
    for i in range(t["start"], t["end"] + 1):
        if 0 <= i < len(segments):
            segments[i]["speaker"] = t["speaker"]

unknown = sum(1 for s in segments if s["speaker"] == "UNKNOWN")
print(f"UNKNOWN segments: {unknown}/{len(segments)}", flush=True)

groups = []
current = None
for seg in segments:
    if current and current["speaker"] == seg["speaker"]:
        current["text"] += " " + seg["text"].strip()
        current["end"] = seg["end"]
    else:
        if current:
            groups.append(current)
        current = {"start": seg["start"], "end": seg["end"], "speaker": seg["speaker"], "text": seg["text"].strip()}
if current:
    groups.append(current)
print(f"merged into {len(groups)} speaker turns", flush=True)

txt = output_dir / f"{basename}-diarized.txt"
with txt.open("w") as f:
    for g in groups:
        ms = int(g["start"] // 60); ss = int(g["start"] % 60)
        f.write(f"[{ms:02d}:{ss:02d}] {g['speaker']}: {g['text']}\n\n")

def srt_ts(s):
    h = int(s // 3600); m = int((s % 3600) // 60); sec = int(s % 60); ms = int((s - int(s)) * 1000)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"

srt = output_dir / f"{basename}-diarized.srt"
with srt.open("w") as f:
    for i, g in enumerate(groups, 1):
        f.write(f"{i}\n{srt_ts(g['start'])} --> {srt_ts(g['end'])}\n[{g['speaker']}] {g['text']}\n\n")

js = output_dir / f"{basename}-diarized.json"
with js.open("w") as f:
    json.dump({"segments": segments, "turns": turns, "groups": groups, "analysis": analysis_md}, f, ensure_ascii=False, indent=2)

analysis_path = output_dir / f"{basename}-analysis.md"
analysis_path.write_text(analysis_md, encoding="utf-8")

t_end = time.time()
print(f"\n=== TOTAL: {t_end - t0:.1f}s ===", flush=True)
print(f"diarized text: {txt}", flush=True)
print(f"analysis: {analysis_path}", flush=True)
