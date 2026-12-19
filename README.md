# droid-agent

An open Android phone agent that works with **any model**. You give it a task in plain words. The model reads the
phone's screen as text, then taps, types and scrolls until the task is done, and replies.

Status: **v0, 19 December 2026.** Tested on an Android 16 emulator driven from a Mac. Not yet tested on a real
phone.

[![DeepSeek V4.1 Flash renaming a note on Android 16](demos/deepseek-flash-1214_rename-note.png)](demos/deepseek-flash-1214_rename-note_2x.mp4)

*Click for the video. DeepSeek V4.1 Flash renaming a note in Markor: 12 actions, 77 seconds, $0.0035. 2× speed. Every action is
captioned, and the end card is AndroidWorld's check of the phone's own data.
[All five tasks (4 min)](demos/deepseek-flash-1214_level1_all5_2x.mp4)*

## Why

Good phone agents exist, but most are tied to one company's model (Meta's Muse with
[MuseDive](https://github.com/notef-neighbor/musedive-android)) or work on desktops (OpenAI's Skydive, Cua).

On 18 December we ran the same five tasks two ways with the same model, Muse Spark 1.3:
- with MuseDive's tools (screen read as text, tap by label, typing that checks itself), it passed **4 of 5**;
- from screenshots alone (guessing where to tap), it passed **1 of 5**.

The tools matter more than the model. This project gives MuseDive-style tools to any model, including open models
you can run on your own computer.

## Results

Five [AndroidWorld](https://github.com/google-research/android_world) tasks: create, edit and rename notes in
Markor, and add a contact. Android 16 emulator, phone offline, one try each. Each result is checked on the phone's
own data, not the model's word.

| Model | Provider | Tool calls | Passed | Cost for all 5 |
|---|---|---|---|---|
| **DeepSeek V4.1 Flash 1214** | Fireworks | native | **5/5** | **$0.019** |
| Muse Glimmer 1.5 (open weights, 30B) | Inworld | JSON in text (provider has no tool calling) | 1/5 | $0.25 |
| *For reference:* Muse Spark 1.3 in Meta's Muse app, with MuseDive | Meta | MuseDive | 4/5 | free app |

Glimmer looped on adding text at the top of a note and on finding how to rename a file. It ran with the
provider's default of no thinking. Its first run scored 2/5 but had a prompt bug of ours; both runs are kept in
[`results/2026-12-19/`](results/2026-12-19/), with each run's goal, settings, full trace and cost.
[`results/runs.csv`](results/runs.csv) lists every run.

Where the time goes (DeepSeek): about 0.8 s per model call, and about 5 s per action on the phone, mostly reading
the screen. A faster screen read is the next speed-up.

## How it works

The agent runs on the computer and controls the phone over USB debugging (adb). Nothing is installed on the phone.

| Tool | What it does |
|---|---|
| `phone_screen` | The screen's texts with positions, from Android's accessibility tree; a screenshot if asked |
| `phone_tap` | Tap a text label (exact first, then partial) or a point; long press and double tap |
| `phone_type` | Type into a field, then read the field back to check the text went in |
| `phone_key`, `phone_swipe`, `phone_back`, `phone_home` | Keys, scrolling, Back and Home |
| `phone_open` | Open an app by its name; suggests close names if it isn't found |

Every action waits for the screen to settle and returns the new screen texts, so the model can check its own work
(Observe, Act, Verify). The tool design and the guide in the prompt are adapted from MuseDive Android
(Apache-2.0); see [`NOTICE`](NOTICE).

Models: anything on [OpenRouter](https://openrouter.ai) or any OpenAI-style server (a local llama.cpp server
works too). Models with native tool calling use it; for providers without it, the tools are described in the
prompt and the model answers with one JSON action a turn (`--mode json`).

## Run it

You need Python 3.11+, `adb`, an Android emulator, and an OpenRouter key in `OPENROUTER_API_KEY` or in a `.env`
file in this folder (`OPENROUTER_API_KEY=...`).

```bash
pip install -r requirements.txt
# for the task runner: AndroidWorld (from source) and its emulator set-up, see requirements-eval.txt

# one task, recorded
python eval/run_tasks.py --serial emulator-5556 --model deepseek/deepseek-v4.1-flash-1214 \
    --provider fireworks --label deepseek-flash MarkorCreateNote

# all five
python eval/run_tasks.py --serial emulator-5556 --model deepseek/deepseek-v4.1-flash-1214 \
    --provider fireworks --label deepseek-flash level1

# a captioned demo video from a run
python eval/make_demo.py runs/<run folder> --speed 2
```

Each run folder in `runs/` holds `setup.json`, `result.json`, `trace.json` (every model message, tool call and
result), a screenshot after each action and `video.mp4`.

**Use an emulator, not your own phone**, for now. With a cloud model, every screen the agent reads is sent to the
model provider. `--serial` is required so the agent never picks up a phone that happens to be plugged in.

## Known limits (v0) and what's next

1. Typing text at the **start** of a field is wrongly reported as not read back.
2. There is no "go to the start or end of the field" key; both models asked for one.
3. `phone_type` at a point doesn't check there's a field there; a missed tap types into the field that was focused.
4. Fields hidden under the keyboard aren't listed.
5. About 5 s per action, mostly the screen read (`uiautomator dump`).
6. Typing is plain ASCII only (no accents or emoji yet).

These will be fixed one at a time, re-running the same five tasks after each fix.

## Licence

Apache-2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
