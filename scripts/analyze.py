#!/usr/bin/env python3
"""Stage 3: candidate analysis based on diarized transcript.

Same prompt structure as the current transcribe skill — focus on the
INTERVIEWER's reactions to assess the candidate's chances.
"""
import json, sys, subprocess, time
from pathlib import Path

diar_txt = Path(sys.argv[1])
output_dir = Path(sys.argv[2])
output_dir.mkdir(parents=True, exist_ok=True)
basename = diar_txt.stem.replace("-llm-diarized", "-analysis")

t0 = time.time()
transcript = diar_txt.read_text()
print(f"loaded transcript: {len(transcript)} chars (~{len(transcript)//4} tokens)", flush=True)

PROMPT = f"""Ты опытный технический рекрутер из аутстаффинговой компании iDev. Перед тобой транскрипт собеседования с кандидатом, размеченный по спикерам ([INTERVIEWER] — наш ведущий системный аналитик, [CANDIDATE] — кандидат, Александр Павленко).

Твоя задача — оценить шансы кандидата пройти дальше, основываясь на **РЕАКЦИЯХ ИНТЕРВЬЮЕРА**.

Сделай строго в этом формате (только русский, никакого markdown синтаксиса вне указанных мест):

# Анализ собеседования: Александр Павленко

## ОЦЕНКА ИНТЕРВЬЮЕРА

**Шансы пройти дальше:** ВЫСОКИЕ / СРЕДНИЕ / НИЗКИЕ (выбери одно — занять позицию, не размывать)

**Позитивные сигналы:**
- (всё что говорил интервьюер: «супер», «окей», «хорошо», «правильно», похвала, пройденные вопросы с подвохом, подробный рассказ о проекте в конце означает что продаёт позицию)

**Негативные сигналы:**
- (исправления, перебивания, «не совсем», прямая негативная оценка, темы пропущенные из-за слабых ответов)

**Сильные стороны кандидата:**
- (конкретные темы где интервьюер был впечатлён)

**Слабые места:**
- (конкретные темы где кандидат плавал)

**Вердикт:**
2-3 предложения о шансах кандидата. От чего зависит исход.

## ТЕМЫ ОБСУЖДАЛИ
- (список тем с короткими timestamp ссылками если есть)

Правила анализа:
- Интервьюер говорит «Супер»/«Отлично»/«Хорошо» после ответа = позитив
- Интервьюер подробно рассказывает о проекте в конце = продаёт позицию = очень позитивно
- Интервьюер предлагает доп. задание = даёт второй шанс
- Интервьюер перебивает и идёт дальше = может быть позитив (хочет покрыть больше) или негатив (услышал достаточно) — суди по контексту
- Интервьюер поправляет кандидата = негативный сигнал
- «Это был вопрос с подвохом» = тест, проверь прошёл ли кандидат

ТРАНСКРИПТ:
{transcript}"""

print(f"calling claude -p for analysis...", flush=True)
t_call = time.time()
proc = subprocess.run(
    ["claude", "-p", "--output-format", "text"],
    input=PROMPT,
    capture_output=True,
    text=True,
    timeout=600,
)
elapsed = time.time() - t_call
print(f"claude -p returned in {elapsed:.1f}s, exit={proc.returncode}", flush=True)

if proc.returncode != 0:
    print(f"FAILED: {proc.stderr[:500]}", flush=True)
    sys.exit(1)

analysis = proc.stdout.strip()
print(f"output size: {len(analysis)} chars", flush=True)

out_md = output_dir / f"{basename}.md"
out_md.write_text(analysis, encoding="utf-8")
print(f"wrote {out_md}", flush=True)

t_end = time.time()
print(f"\n=== ANALYSIS DONE: {t_end - t0:.1f}s ===", flush=True)
print(f"\n--- ANALYSIS PREVIEW ---", flush=True)
print(analysis[:2500], flush=True)
print("...", flush=True)
