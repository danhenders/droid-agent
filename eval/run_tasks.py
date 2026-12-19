"""Run AndroidWorld tasks with droid-agent on an emulator, record them, and check them.

Task set-up and checks are AndroidWorld's own (initialize_task / is_successful): same tasks and seeds every time
(1000 + the task's place in the suite), the phone's real clock kept (these tasks don't depend on the date).

  python eval/run_tasks.py --serial emulator-5556 --model deepseek/deepseek-v4.1-flash-1214 \
      --provider fireworks --label deepseek-flash MarkorCreateNote      # or "level1" for all five
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval import aw_setup as aw  # noqa: E402
from droidagent.agent import Agent, Limits, ModelConfig  # noqa: E402
from droidagent.phone import Phone  # noqa: E402
from droidagent.recorder import Recorder  # noqa: E402

SERIAL = ""  # set from --serial; every adb call is pinned to it
RUNS = ROOT / "runs"
CSV = ROOT / "results" / "runs.csv"
FIELDS = ["when", "label", "model", "provider", "mode", "reasoning", "task", "seed", "checker", "outcome", "actions",
          "seconds", "model_seconds", "phone_seconds", "prompt_tokens", "completion_tokens", "reasoning_tokens",
          "cost_usd", "tools_version", "run_dir"]
TOOLS_VERSION = "v0-musedive-copy"


def sh(*args):
    return subprocess.run(["adb", "-s", SERIAL, "shell", *args], capture_output=True, text=True).stdout


def prepare_device(offline: bool):
    if f"{SERIAL}\tdevice" not in subprocess.run(["adb", "devices"], capture_output=True, text=True).stdout:
        raise SystemExit(f"{SERIAL} is not connected")
    sh("settings put system show_touches 1")  # draw a dot where each tap lands (for the videos)
    if offline:
        sh("svc wifi disable")
        sh("svc data disable")


def run_one(task_name: str, cfg: ModelConfig, label: str, limits: Limits, seed_base: int, record: bool) -> dict:
    suite = aw.load_suite("level1")
    task, seed, params = aw.make_task(task_name, suite, seed_base)

    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = RUNS / f"{stamp}_{label}_{task_name}"
    run_dir.mkdir(parents=True)

    env = aw.Env(SERIAL)
    for pkg in aw.APPS:
        sh("am", "force-stop", pkg)
    sh("input", "keyevent", "KEYCODE_HOME")
    task.initialize_task(env)
    for pkg in aw.APPS:
        sh("am", "force-stop", pkg)
    sh("input", "keyevent", "KEYCODE_HOME")
    time.sleep(1.5)

    info = {"task": task_name, "suite": suite["name"], "seed": seed, "params": params, "goal": task.goal,
            "serial": SERIAL, "android": sh("getprop", "ro.build.version.release").strip(),
            "label": label, "model": cfg.model, "provider": cfg.provider, "mode": cfg.mode,
            "reasoning": cfg.reasoning or "provider default", "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens, "limits": vars(limits), "tools_version": TOOLS_VERSION,
            "clock_changed": False, "started": dt.datetime.now().isoformat(timespec="seconds")}
    (run_dir / "setup.json").write_text(json.dumps(info, indent=2, default=str))
    print(f"\n== {task_name} ({label})\nGOAL {task.goal}", flush=True)

    phone = Phone(SERIAL)

    def show(step):
        if step["kind"] == "tool":
            ok = "ok" if step["result"].get("ok") else "ERR " + step["result"].get("error", "")[:80]
            print(f"  {len(agent.log.steps):2d}. {step['tool']} {json.dumps(step['args'])[:90]} -> {ok} "
                  f"(model {step['model_s']}s, phone {step['phone_s']}s)", flush=True)
        elif step["kind"] == "reply":
            print(f"  REPLY {step['content'][:200]!r}", flush=True)
        else:
            print(f"  {step['kind']}: {str(step.get('content'))[:120]!r}", flush=True)

    agent = Agent(phone, cfg, limits, run_dir, on_step=show)
    rec = Recorder(SERIAL, run_dir / "video.mp4") if record else None
    if rec:
        rec.start()
    t0 = time.time()
    log = agent.run(task.goal)
    seconds = round(time.time() - t0, 1)
    video = rec.stop() if rec else None

    env.interaction_cache = log.reply or ""
    try:
        checker = float(task.is_successful(env))
    except Exception as e:  # noqa: BLE001
        checker, log.error = 0.0, f"checker error: {e}"
    try:
        task.tear_down(env)
    except Exception as e:  # noqa: BLE001
        print(f"  teardown: {e}")

    actions = sum(1 for s in log.steps if s["kind"] == "tool")
    result = {**info, "checker": checker, "outcome": log.outcome, "error": log.error, "reply": log.reply,
              "actions": actions, "seconds": seconds, "model_seconds": round(log.model_seconds, 1),
              "phone_seconds": round(log.phone_seconds, 1), "prompt_tokens": log.prompt_tokens,
              "completion_tokens": log.completion_tokens, "reasoning_tokens": log.reasoning_tokens,
              "cost_usd": round(log.cost, 5), "providers_seen": sorted(log.providers),
              "video": video.name if video else None,
              "video_started_at": rec.started_at if rec else None,
              "finished": dt.datetime.now().isoformat(timespec="seconds")}
    (run_dir / "result.json").write_text(json.dumps(result, indent=2, default=str))
    (run_dir / "trace.json").write_text(json.dumps(log.steps, indent=1, ensure_ascii=False, default=str))
    CSV.parent.mkdir(parents=True, exist_ok=True)
    new = not CSV.exists()
    with CSV.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: result.get(k) for k in FIELDS} | {"when": result["started"], "run_dir": run_dir.name})
    print(f"CHECKER {checker}  outcome={log.outcome} actions={actions} {seconds}s ${log.cost:.4f}  -> {run_dir.name}",
          flush=True)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tasks", nargs="+")
    ap.add_argument("--serial", required=True, help="the emulator's adb serial, e.g. emulator-5556")
    ap.add_argument("--env-file", help="file with OPENROUTER_API_KEY= (default: .env in this folder)")
    ap.add_argument("--model", required=True)
    ap.add_argument("--provider")
    ap.add_argument("--label", required=True)
    ap.add_argument("--mode", choices=["tools", "json"], default="tools")
    ap.add_argument("--reasoning")
    ap.add_argument("--temperature", type=float)
    ap.add_argument("--max-tokens", type=int, default=8192)
    ap.add_argument("--max-actions", type=int, default=60)
    ap.add_argument("--max-minutes", type=float, default=20)
    ap.add_argument("--seed", type=int, default=1000)
    ap.add_argument("--no-record", action="store_true")
    ap.add_argument("--online", action="store_true", help="leave the emulator's wifi and data as they are")
    a = ap.parse_args()
    global SERIAL
    SERIAL = a.serial
    if a.tasks == ["level1"]:
        a.tasks = aw.load_suite("level1")["tasks"]
    prepare_device(offline=not a.online)
    cfg = ModelConfig(model=a.model, provider=a.provider, mode=a.mode, reasoning=a.reasoning,
                      temperature=a.temperature, max_tokens=a.max_tokens, api_key_file=a.env_file)
    limits = Limits(max_actions=a.max_actions, max_minutes=a.max_minutes)
    results = [run_one(t, cfg, a.label, limits, a.seed, not a.no_record) for t in a.tasks]
    print("\nSUMMARY", a.label)
    for r in results:
        print(f"  {r['task']:<26} checker={r['checker']} outcome={r['outcome']:<14} actions={r['actions']:<3} "
              f"{r['seconds']}s ${r['cost_usd']}")
    print(f"  passed {sum(r['checker'] == 1.0 for r in results)}/{len(results)}, "
          f"total ${sum(r['cost_usd'] for r in results):.4f}")


if __name__ == "__main__":
    main()
