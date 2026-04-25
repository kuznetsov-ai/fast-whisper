#!/usr/bin/env python3
"""LLM diarize v3 — turn boundaries instead of per-segment labels.

Instead of asking Claude to label each of 2691 segments (output too big),
we ask for turn boundaries: "segments 0-15: INTERVIEWER, 16-23: CANDIDATE, ..."
This output is ~50× smaller and fits easily in Claude's output budget.
"""
import json, sys, subprocess, time, re
from pathlib import Path

mlx_json = Path(sys.argv[1])
output_dir = Path(sys.argv[2])
output_dir.mkdir(parents=True, exist_ok=True)
basename = mlx_json.stem.replace("-mlx-only", "-llm-diarized")

t0 = time.time()
data = json.loads(mlx_json.read_text())
segments = data["segments"]
print(f"loaded {len(segments)} segments", flush=True)

numbered_text = "\n".join(f"[{i}] {s['text'].strip()}" for i, s in enumerate(segments))
print(f"prompt size: {len(numbered_text)} chars (~{len(numbered_text)//4} tokens)", flush=True)

PROMPT = f"""Размечаешь спикеров в транскрипте технического собеседования.

Контекст: два участника
- INTERVIEWER — ведущий системный аналитик, задаёт вопросы, направляет беседу, прерывает, говорит "хорошо", "окей", "супер", "давай дальше"
- CANDIDATE — кандидат на позицию (Александр), отвечает развёрнуто, рассказывает об опыте

Тебе передаётся транскрипт где каждая строка пронумерована [N] text.

Верни JSON-массив **переходов между спикерами** (turn boundaries):
[
  {{"start": 0, "end": 5, "speaker": "INTERVIEWER"}},
  {{"start": 6, "end": 28, "speaker": "CANDIDATE"}},
  {{"start": 29, "end": 31, "speaker": "INTERVIEWER"}},
  ...
]

Где start и end — это включающие индексы [N]. Покрой все индексы от 0 до {len(segments)-1} без пропусков и наложений. Идущие подряд индексы одного спикера — один turn.

Правила:
- Вопрос/команда/направление обсуждения → INTERVIEWER
- Развёрнутый ответ, рассказ опыта, объяснение → CANDIDATE
- Короткие подтверждения ("да", "угу", "ага") принадлежат тому, кто слушает в данный момент
- В диалоге может быть несколько обменов очень короткими репликами — это норм, отдельные turns

Выведи ТОЛЬКО JSON-массив. Никакого markdown, никаких объяснений, никаких ```. Покрытие должно быть полным: первый turn начинается с 0, последний заканчивается {len(segments)-1}.

Транскрипт:
{numbered_text}"""

print(f"calling claude -p (one big call, expecting ~50-200 turns)...", flush=True)
t_call = time.time()
proc = subprocess.run(
    ["claude", "-p", "--output-format", "text"],
    input=PROMPT,
    capture_output=True,
    text=True,
    timeout=900,
)
elapsed_call = time.time() - t_call
print(f"claude -p returned in {elapsed_call:.1f}s, exit={proc.returncode}", flush=True)

if proc.returncode != 0:
    print(f"FAILED: {proc.stderr[:500]}", flush=True)
    sys.exit(1)

out = proc.stdout.strip()
print(f"output size: {len(out)} chars", flush=True)
print(f"first 500 chars: {out[:500]}", flush=True)

m = re.search(r"\[.*\]", out, re.DOTALL)
if not m:
    print(f"no JSON array in output", flush=True)
    sys.exit(1)

try:
    turns = json.loads(m.group())
except Exception as e:
    print(f"JSON parse error: {e}", flush=True)
    sys.exit(1)

print(f"got {len(turns)} turns", flush=True)

last_end = -1
for t in turns:
    if t["start"] != last_end + 1 and last_end != -1:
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

print(f"merged into {len(groups)} speaker turns (final)", flush=True)

txt = output_dir / f"{basename}.txt"
with txt.open("w") as f:
    for g in groups:
        ms = int(g["start"] // 60); ss = int(g["start"] % 60)
        f.write(f"[{ms:02d}:{ss:02d}] {g['speaker']}: {g['text']}\n\n")

def srt_ts(s):
    h = int(s // 3600); m = int((s % 3600) // 60); sec = int(s % 60); ms = int((s - int(s)) * 1000)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"

srt = output_dir / f"{basename}.srt"
with srt.open("w") as f:
    for i, g in enumerate(groups, 1):
        f.write(f"{i}\n{srt_ts(g['start'])} --> {srt_ts(g['end'])}\n[{g['speaker']}] {g['text']}\n\n")

js = output_dir / f"{basename}.json"
with js.open("w") as f:
    json.dump({"segments": segments, "turns": turns, "groups": groups}, f, ensure_ascii=False, indent=2)

t_end = time.time()
print(f"\n=== TOTAL: {t_end - t0:.1f}s ===", flush=True)
print(f"output: {txt}", flush=True)
