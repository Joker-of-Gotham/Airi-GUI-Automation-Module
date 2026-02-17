"""Run all tasks from gui-test.txt through normalize -> plan -> execute.

Usage:
    cd F:\\local-gui && python -m tests.test_tasks           # run all
    cd F:\\local-gui && python -m tests.test_tasks --task 4   # run only task 4
    cd F:\\local-gui && python -m tests.test_tasks --from 5   # run tasks 5-18
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import get_settings
from src.llm import OllamaClient
from src.planner import Planner
from src.executor import Executor
import src.tools as tools

# Suppress noisy logs
for name in ("trafilatura", "trafilatura.xml", "trafilatura.core",
             "trafilatura.utils", "trafilatura.readability_lxml",
             "courlan", "htmldate", "justext", "httpx"):
    logging.getLogger(name).setLevel(logging.ERROR)
logging.basicConfig(level=logging.WARNING, format="%(name)s %(message)s")
logging.getLogger("localvision.tools").setLevel(logging.INFO)
logging.getLogger("localvision.planner").setLevel(logging.INFO)

DESKTOP = Path(os.path.expanduser("~/Desktop"))

# Tasks that require VLM/GUI interaction and cannot work programmatically
SKIP_TASKS: set[int] = {
    9,   # Notepad dialog popup
    16,  # Bilibili video player GUI
}


def load_tasks(path: str) -> list[str]:
    """Load non-empty lines from gui-test.txt."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [l.strip() for l in lines if l.strip()]


async def run_one(idx: int, instruction: str, planner: Planner,
                  settings) -> dict:
    """Run a single task: normalize -> plan -> execute."""
    t0 = time.time()

    # 1) Normalize
    print(f"    [normalize] ...")
    try:
        task_spec = await planner.normalize(instruction)
    except Exception as exc:
        return {"ok": False, "phase": "normalize", "error": str(exc),
                "elapsed": round(time.time() - t0, 1)}
    goal = task_spec.get("goal", "")
    print(f"    [normalize] OK: {goal[:80]}")

    # 2) Plan
    print(f"    [plan] ...")
    try:
        phases = await planner.plan(task_spec)
    except Exception as exc:
        return {"ok": False, "phase": "plan", "error": str(exc),
                "elapsed": round(time.time() - t0, 1)}
    if not phases:
        return {"ok": False, "phase": "plan", "error": "empty plan",
                "elapsed": round(time.time() - t0, 1)}

    total_actions = sum(
        len(s.get("actions", []))
        for p in phases for s in p.get("steps", [])
    )
    print(f"    [plan] OK: {len(phases)} phases, {total_actions} actions")
    for pi, ph in enumerate(phases):
        print(f"      Phase {pi+1}: {ph.get('title','?')}")
        for si, st in enumerate(ph.get("steps", [])):
            for ai, act in enumerate(st.get("actions", [])):
                tool = act.get("tool", "?")
                args_s = json.dumps(act.get("args", {}), ensure_ascii=False)
                if len(args_s) > 80:
                    args_s = args_s[:77] + "..."
                print(f"        {pi+1}.{si+1}.{ai+1} {tool}({args_s})")

    # 3) Execute
    print(f"    [execute] ...")

    def on_event(etype: str, detail: str, data=None):
        if etype in ("action_ok", "action_fail", "step_done", "step_fail",
                      "phase_start", "phase_skip", "task_done"):
            tag = "OK" if "ok" in etype or "done" in etype else "!!"
            print(f"      [{tag}] {etype}: {detail[:100]}")

    executor = Executor(planner=planner, on_event=on_event)
    try:
        result = await executor.execute_plan(instruction, phases,
                                              task_spec=task_spec)
    except Exception as exc:
        return {"ok": False, "phase": "execute", "error": str(exc),
                "elapsed": round(time.time() - t0, 1)}

    elapsed = round(time.time() - t0, 1)
    ok = result.get("ok", False)
    completed = result.get("completed", 0)
    total = result.get("total", 0)
    return {"ok": ok, "phase": "done", "completed": completed,
            "total": total, "elapsed": elapsed}


async def main():
    task_file = str(Path(__file__).resolve().parent.parent.parent / "gui-test.txt")
    tasks = load_tasks(task_file)
    print(f"Loaded {len(tasks)} tasks from gui-test.txt\n")

    # Parse args
    only_task = None
    from_task = 1
    if "--task" in sys.argv:
        i = sys.argv.index("--task")
        if i + 1 < len(sys.argv):
            only_task = int(sys.argv[i + 1])
    if "--from" in sys.argv:
        i = sys.argv.index("--from")
        if i + 1 < len(sys.argv):
            from_task = int(sys.argv[i + 1])

    # Initialize
    settings = get_settings()
    tools.register_all()
    print(f"Tools registered: {len(tools.list_tools())}")

    ollama = OllamaClient(
        base_url=settings.ollama_base_url,
        model=settings.ollama_model,
        timeout=settings.ollama_timeout,
        keep_alive=settings.ollama_keep_alive,
    )

    if not await ollama.health():
        print("ERROR: Ollama not available")
        return 1

    print(f"Ollama OK, model={settings.ollama_model}\n")

    planner = Planner(ollama, desktop_path=settings.desktop_path,
                      username=settings.username)

    results: list[dict] = []
    passed = 0
    failed = 0
    skipped = 0

    for i, task in enumerate(tasks, 1):
        if only_task and i != only_task:
            continue
        if i < from_task:
            continue

        short = task[:70] + ("..." if len(task) > 70 else "")
        print(f"\n{'='*72}")
        print(f"  Task {i}/{len(tasks)}: {short}")
        print(f"{'='*72}")

        if i in SKIP_TASKS:
            print(f"  SKIP (requires GUI/VLM)\n")
            skipped += 1
            results.append({"task": i, "status": "skip"})
            continue

        r = await run_one(i, task, planner, settings)
        if r["ok"]:
            print(f"\n  >>> PASS  {r['completed']}/{r['total']} actions  ({r['elapsed']}s)")
            passed += 1
            results.append({"task": i, "status": "pass", **r})
        else:
            phase = r.get("phase", "?")
            error = r.get("error", "")[:150]
            completed = r.get("completed", 0)
            total = r.get("total", 0)
            print(f"\n  >>> FAIL  phase={phase}  {completed}/{total}  ({r['elapsed']}s)")
            print(f"           {error}")
            failed += 1
            results.append({"task": i, "status": "fail", **r})

    # Summary
    total_run = passed + failed
    print(f"\n\n{'='*72}")
    print(f"  SUMMARY: {passed}/{total_run} passed, {failed} failed, {skipped} skipped")
    print(f"{'='*72}")
    if failed:
        print("\n  Failed tasks:")
        for r in results:
            if r["status"] == "fail":
                print(f"    Task {r['task']}: phase={r.get('phase','?')} - "
                      f"{r.get('error','')[:100]}")
    print()

    # Save results to JSON for later review
    out_path = Path(__file__).resolve().parent / "task_results.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"Results saved to {out_path}")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
