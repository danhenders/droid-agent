"""Tool definitions and the operating guide, copied from MuseDive Android v0.1.0 (Apache-2.0).

Names use `_` instead of `.` (`phone_tap` for `phone.tap`) because function names may not contain dots.
Left out in v0: phone.run (the plan language), device.health; camera.capture is phone_screen's image.
"""

from __future__ import annotations

from .phone import Phone, PhoneError

RESULT = " Waits for the screen to settle. Returns screen texts, settled and, when known, screen_changed."

GUIDE = """# Android Phone Controller

You operate an Android phone. You read the screen through Android's accessibility tree (texts and their positions, plus a screenshot when asked) and operate any app directly with taps, swipes, text entry and the system Back and Home actions.

## How to operate any app (Observe -> Act -> Verify)

1. **Observe:** `phone_tap`, `phone_key`, `phone_swipe`, `phone_back`, `phone_open`, `phone_home` and `phone_type` return the screen `texts` after waiting for the screen to settle, plus `settled` and, when known, `screen_changed`. A quiet screen alone does not prove success. For a fresh read use `phone_screen` with `include_image=false`.
2. **Open an app:** Call `phone_open` with the app name (or its package name) and inspect the returned texts.
3. **Tap anything:**
   - Tap a `label` or a text's `x, y` (its centre) from the latest texts. Omit `wait_s` to wait until the screen settles (recommended).
   - For icons without text, look at the screenshot from `phone_screen` and call `phone_tap` with `(x, y)` in dp.
4. **Type text:** Use `phone_type` with x,y or label (optional index) to tap the field first. Add enter=true to press Enter in the same call. committed=true means the field reads back the text. If Enter failed after committed=true, do not type the text again.
5. **Verify the result:** The last action's texts usually suffice. Request an image with `phone_screen` only when you need to see icons or images.

## Notes
- Coordinates are dp (density-independent pixels) with origin `(0, 0)` at the top-left of the whole screen, status bar included (about `411 x 914` here).
- Text entries may carry `editable`, `focused`, `checked`, `selected`, `hint` (a field's placeholder) and `password` (a password field: its content is never read, but you may type into it when the user asks).
- Never assume a previous screen layout is still open; apps reopen wherever they were left.
"""

SYSTEM = """You are an agent that completes the user's task on their Android phone using the phone tools.
Work until the task is done, then reply to the user in plain text without calling a tool: say what you did and give any answer they asked for. That reply ends the task.

""" + GUIDE


def _p(type_, desc):
    return {"type": type_, "description": desc}


TOOLS = [
    ("phone_screen",
     "Read the screen size in dp and its texts from the accessibility tree: x, y is each text's centre to tap, w, h its "
     "size; entries may add editable, focused, checked, selected, hint or password. Use include_image=false for text. "
     "Only request a JPEG for icons or images.",
     {"include_image": _p("boolean", "Include a JPEG of the screen (default true).")}, []),
    ("phone_tap", "Tap a point (x, y) in dp or an exact or partial screen text label." + RESULT,
     {"x": _p("number", "Horizontal coordinate in dp (0..width, e.g. 0..411)."),
      "y": _p("number", "Vertical coordinate in dp (0..height, e.g. 0..914)."),
      "label": _p("string", "Visible text label to locate and tap instead of x,y."),
      "index": _p("integer", "0-based match index when multiple labels match (default 0)."),
      "double": _p("boolean", "Double-tap instead of single tap (default false)."),
      "long_press_ms": _p("integer", "Long-press duration in ms (100..2000)."),
      "wait_s": _p("number", "Fixed delay in seconds (0.1-5); omit to wait until the screen settles (recommended).")},
     []),
    ("phone_type",
     "Type in the focused field, or give x,y or label with optional index to tap the field first. Use enter=true to type "
     "and press Enter in one call. Newlines go in one step. Returns method, committed (true when the field reads back "
     "the text), tapped_x and tapped_y when tapped, and enter_sent when Enter was asked. Failures include payload.stage "
     "(focus, insert, verify or enter). If committed is false, check the field before retrying; if Enter failed after "
     "committed=true, do not type the text again." + RESULT,
     {"text": _p("string", "Exact text to enter (plain ASCII in this version; newlines allowed)."),
      "x": _p("number", "Field x in dp, paired with y."), "y": _p("number", "Field y in dp, paired with x."),
      "label": _p("string", "Tap this screen text label before typing."),
      "index": _p("number", "Zero-based label match (default 0)."),
      "enter": _p("boolean", "Press Enter/Return after entering text (default false)."),
      "clear": _p("boolean", "Replace the field's existing text instead of adding to it (default false).")},
     ["text"]),
    ("phone_key", "Press a key or shortcut (e.g. enter, backspace, back, home, recents, notifications, ctrl+a, ctrl+v)."
     + RESULT, {"key": _p("string", "Key name or modifier combo joined by +.")}, ["key"]),
    ("phone_swipe", "Swipe by direction or from (from_x, from_y) to (to_x, to_y) in dp." + RESULT,
     {"direction": _p("string", "Scroll/swipe direction: down, up, left, right."),
      "from_x": _p("number", "Start x in dp."), "from_y": _p("number", "Start y in dp."),
      "to_x": _p("number", "End x in dp."), "to_y": _p("number", "End y in dp."),
      "speed": _p("integer", "Gesture speed 1..40 (default 12).")}, []),
    ("phone_open", "Open an installed app by its launcher name or package name." + RESULT,
     {"name": _p("string", "App name as shown under its icon on this phone, or its package name "
                           "(e.g. com.android.settings).")}, ["name"]),
    ("phone_home", "Go to the Home screen." + RESULT, {}, []),
    ("phone_back", "Press Android Back." + RESULT, {}, []),
]


def openai_tools() -> list[dict]:
    return [{"type": "function", "function": {"name": n, "description": d,
                                              "parameters": {"type": "object", "properties": props, "required": req}}}
            for n, d, props, req in TOOLS]


def text_tool_list() -> str:
    """For models without native tool calling: the same tools, described in the prompt."""
    lines = []
    for n, d, props, req in TOOLS:
        args = ", ".join(f"{k}{'' if k in req else '?'}: {v['type']} ({v['description']})" for k, v in props.items())
        lines.append(f"- {n}({args})\n  {d}")
    return "\n".join(lines)


def run_tool(phone: Phone, name: str, args: dict) -> tuple[dict, bytes | None]:
    """Returns (result, optional JPEG). Results use MuseDive's {"ok", "payload"} / {"ok", "error"} shape."""
    try:
        if name == "phone_screen":
            payload, img = phone.screen(include_image=bool(args.get("include_image", True)))
            return {"ok": True, "payload": payload}, img
        fn = {"phone_tap": phone.tap, "phone_type": phone.type, "phone_key": phone.key, "phone_swipe": phone.swipe,
              "phone_open": phone.open, "phone_home": phone.home, "phone_back": phone.back}.get(name)
        if fn is None:
            return {"ok": False, "error": f"unknown tool: {name}"}, None
        return {"ok": True, "payload": fn(**args)}, None
    except PhoneError as e:
        return {"ok": False, "error": str(e), "payload": e.payload}, None
    except TypeError as e:
        return {"ok": False, "error": f"bad arguments for {name}: {e}"}, None
