"""The phone side: MuseDive's tool set, rebuilt over adb so any model can use it.

Behaviour copies MuseDive Android v0.1.0 (Apache-2.0, github.com/notef-neighbor/musedive-android):
screen texts as {text, x, y, w, h} in dp, top to bottom then left to right, the same flags, the same label
matching (exact first, then "contains"), the same swipe geometry, and every action waits for the screen to
settle and returns texts, settled, screen_changed and keyboard_visible.

Differences (v0): it reads the screen with `uiautomator dump` (the active window only, about 2 s), it types
with `adb shell input text` (ASCII only), and there is no phone.run plan language.

Every adb call is pinned to one serial. There is no default device on purpose.
"""

from __future__ import annotations

import base64
import difflib
import hashlib
import io
import json
import re
import shlex
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

MAX_ITEMS = 300
MAX_CHARS = 200
PASSWORD_TEXT = "[password field]"
ROW_SHARE = 0.015
FIRST_WAIT_S = 0.6   # MuseDive: FIRST_CHANGE_MS 600
QUIET_S = 0.25       # MuseDive: QUIET_MS 250
CAP_S = 2.5          # MuseDive: CAP_MS 2500

KEYS = {
    "enter": "KEYCODE_ENTER", "return": "KEYCODE_ENTER", "backspace": "KEYCODE_DEL", "delete": "KEYCODE_DEL",
    "tab": "KEYCODE_TAB", "space": "KEYCODE_SPACE", "up": "KEYCODE_DPAD_UP", "down": "KEYCODE_DPAD_DOWN",
    "left": "KEYCODE_DPAD_LEFT", "right": "KEYCODE_DPAD_RIGHT", "esc": "KEYCODE_BACK", "back": "KEYCODE_BACK",
    "home": "KEYCODE_HOME", "recents": "KEYCODE_APP_SWITCH", "notifications": "KEYCODE_NOTIFICATION",
    "power": "KEYCODE_POWER", "lock": "KEYCODE_SLEEP", "screenshot": "KEYCODE_SYSRQ",
}
COMBOS = {"a": "KEYCODE_A", "c": "KEYCODE_C", "x": "KEYCODE_X", "v": "KEYCODE_V"}


class PhoneError(Exception):
    def __init__(self, message: str, payload: dict | None = None):
        super().__init__(message)
        self.payload = payload or {}


@dataclass
class Item:
    text: str
    left: float
    top: float
    right: float
    bottom: float
    editable: bool = False
    focused: bool = False
    checked: bool = False
    selected: bool = False
    hint: bool = False
    password: bool = False

    @property
    def cx(self): return (self.left + self.right) / 2
    @property
    def cy(self): return (self.top + self.bottom) / 2
    @property
    def w(self): return self.right - self.left
    @property
    def h(self): return self.bottom - self.top

    def entry(self) -> dict:
        e = {"text": self.text, "x": round(self.cx), "y": round(self.cy), "w": round(self.w), "h": round(self.h)}
        for k in ("editable", "focused", "checked", "selected", "hint", "password"):
            if getattr(self, k):
                e[k] = True
        return e


@dataclass
class Snapshot:
    items: list[Item]
    package: str | None
    keyboard: bool
    raw_texts: dict = field(default_factory=dict)  # full text of editable fields, for read-back
    focus: dict | None = None  # the focused editable field, listed or not: {"text", "password"}

    def signature(self) -> str:
        key = [(i.text, round(i.left), round(i.top), round(i.right), round(i.bottom), i.checked, i.selected, i.focused)
               for i in self.items]
        return hashlib.md5(json.dumps([key, self.package]).encode()).hexdigest()


def fold(text: str) -> str:
    import unicodedata
    widened = "".join(unicodedata.normalize("NFKC", c) if 0xFF00 <= ord(c) <= 0xFFEF or c == "\u3000" else c
                      for c in text)
    return " ".join(widened.lower().split())


def matches(items: list[Item], label: str) -> list[Item]:
    wanted = fold(label)
    if not wanted:
        return []
    exact = [i for i in items if fold(i.text) == wanted]
    return exact or [i for i in items if wanted in fold(i.text)]


class Phone:
    def __init__(self, serial: str):
        if not serial:
            raise ValueError("a device serial is required")
        self.serial = serial
        self.density = int(re.search(r"(\d+)", self._sh("wm density").splitlines()[-1]).group(1)) / 160
        wpx, hpx = map(int, re.search(r"(\d+)x(\d+)", self._sh("wm size").splitlines()[-1]).groups())
        self.width_px, self.height_px = wpx, hpx
        self.width, self.height = wpx / self.density, hpx / self.density
        self._last_sig: str | None = None
        self._apps: dict[str, str] | None = None

    # ---- adb -------------------------------------------------------------------------------------------------
    def adb(self, *args: str, binary: bool = False, timeout: float = 60):
        out = subprocess.run(["adb", "-s", self.serial, *args], capture_output=True, timeout=timeout)
        return out.stdout if binary else out.stdout.decode(errors="replace")

    def _sh(self, cmd: str, timeout: float = 60) -> str:
        return self.adb("shell", cmd, timeout=timeout)

    def px(self, x: float, y: float) -> tuple[int, int]:
        x = min(max(x, 2.0), self.width - 2.0)
        y = min(max(y, 2.0), self.height - 2.0)
        return round(x * self.density), round(y * self.density)

    # ---- reading the screen ----------------------------------------------------------------------------------
    def keyboard_visible(self) -> bool:
        out = self._sh("dumpsys input_method | grep -E 'mInputShown|isInputViewShown'")
        return "mInputShown=true" in out or "isInputViewShown=true" in out

    def snapshot(self) -> Snapshot:
        xml = ""
        for _ in range(3):
            xml = self.adb("exec-out", "uiautomator", "dump", "/dev/tty", timeout=30)
            if "<hierarchy" in xml:
                break
            time.sleep(0.4)
        xml = xml[xml.find("<?xml"):xml.rfind("</hierarchy>") + len("</hierarchy>")] if "<hierarchy" in xml else ""
        items, raw, package, focus = [], {}, None, None
        if xml:
            root = ET.fromstring(xml)
            for node in root.iter("node"):
                if package is None and node.get("package"):
                    package = node.get("package")
                it = self._item(node, raw)
                if it:
                    items.append(it)
                cls = node.get("class", "")
                if node.get("focused") == "true" and ("EditText" in cls or "AutoCompleteTextView" in cls):
                    pw = node.get("password") == "true"
                    own = "" if pw else (node.get("text") or "")
                    if own and own == (node.get("hint") or ""):
                        own = ""
                    focus = {"text": own, "password": pw}
        return Snapshot(self._arrange(items), package, self.keyboard_visible(), raw, focus)

    def _item(self, n, raw) -> Item | None:
        password = n.get("password") == "true"
        cls = n.get("class", "")
        editable = "EditText" in cls or "AutoCompleteTextView" in cls
        own = "" if password else (n.get("text") or "")
        hint_text = n.get("hint") or ""
        showing_hint = editable and own and own == hint_text
        if showing_hint:
            own = ""
        if password:
            text, hint = PASSWORD_TEXT, False
        elif own.strip():
            text, hint = own, False
        elif editable and hint_text.strip():
            text, hint = hint_text, True
        else:
            text, hint = (n.get("content-desc") or ""), False
        if not text.strip():
            return None
        m = re.match(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", n.get("bounds", ""))
        if not m:
            return None
        l, t, r, b = (int(v) / self.density for v in m.groups())
        it = Item(text=text, left=l, top=t, right=r, bottom=b, editable=editable, focused=n.get("focused") == "true",
                  checked=n.get("checked") == "true", selected=n.get("selected") == "true", hint=hint,
                  password=password)
        if editable and not password:
            raw[(round(it.cx), round(it.cy))] = own
        return it

    def _arrange(self, items: list[Item]) -> list[Item]:
        cleaned = []
        for it in items:
            l, r = min(max(it.left, 0), self.width), min(max(it.right, 0), self.width)
            t, b = min(max(it.top, 0), self.height), min(max(it.bottom, 0), self.height)
            if r - l < 1 or b - t < 1:
                continue
            text = it.text.strip()
            if len(text) > MAX_CHARS:
                text = text[:MAX_CHARS - 1] + "…"
            if not text:
                continue
            cleaned.append(Item(text, l, t, r, b, it.editable, it.focused, it.checked, it.selected, it.hint, it.password))
        kept = []
        for i, outer in enumerate(cleaned):
            repeat = any(j != i and inner.text == outer.text and outer.left <= inner.left and outer.top <= inner.top
                         and outer.right >= inner.right and outer.bottom >= inner.bottom
                         and (inner.w < outer.w or inner.h < outer.h or j < i) for j, inner in enumerate(cleaned))
            if not repeat:
                kept.append(outer)
        band = self.height * ROW_SHARE
        rows: list[list[Item]] = []
        for it in sorted(kept, key=lambda k: (k.cy, k.cx)):
            if rows and it.cy - rows[-1][0].cy <= band:
                rows[-1].append(it)
            else:
                rows.append([it])
        return [it for row in rows for it in sorted(row, key=lambda k: k.cx)][:MAX_ITEMS]

    def screenshot_jpeg(self, longest: int = 768, quality: int = 70) -> bytes:
        png = self.adb("exec-out", "screencap", "-p", binary=True)
        im = Image.open(io.BytesIO(png)).convert("RGB")
        im.thumbnail((longest, longest))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality)
        return buf.getvalue()

    def _frame_hash(self) -> str:
        return hashlib.md5(self.adb("exec-out", "screencap", binary=True)).hexdigest()

    def settle(self) -> tuple[Snapshot, bool]:
        """Wait until the picture stops changing (or the cap), then read the texts."""
        time.sleep(FIRST_WAIT_S)
        start, prev, settled = time.time(), self._frame_hash(), False
        while time.time() - start < CAP_S:
            time.sleep(QUIET_S)
            cur = self._frame_hash()
            if cur == prev:
                settled = True
                break
            prev = cur
        snap = self.snapshot()
        self._snap_frame = prev if settled else None
        return snap, settled

    def fresh_snapshot(self) -> Snapshot:
        """The last read if the picture has not changed since a settled read, else a new read."""
        if getattr(self, "_snap_frame", None) and self._frame_hash() == self._snap_frame:
            return self._last_snap
        snap = self.snapshot()
        self._last_snap, self._snap_frame = snap, None
        return snap

    def action_result(self, extra: dict | None = None) -> dict:
        snap, settled = self.settle()
        sig = snap.signature()
        out = dict(extra or {})
        out["texts"] = [i.entry() for i in snap.items]
        out["settled"] = settled
        if self._last_sig is not None:
            out["screen_changed"] = sig != self._last_sig
        out["keyboard_visible"] = snap.keyboard
        self._last_sig = sig
        self._last_snap = snap
        return out

    # ---- tools -----------------------------------------------------------------------------------------------
    def screen(self, include_image: bool = True, upload: bool = True) -> tuple[dict, bytes | None]:
        snap = self.snapshot()
        self._last_sig, self._last_snap, self._snap_frame = snap.signature(), snap, None
        payload = {"width": round(self.width), "height": round(self.height),
                   "texts": [i.entry() for i in snap.items], "keyboard_visible": snap.keyboard}
        img = None
        if include_image:
            img = self.screenshot_jpeg()
            payload["format"] = "jpeg"
            payload["image"] = "attached in the next message"
        return payload, img

    def _find(self, label: str, index: int = 0) -> Item:
        snap = self.fresh_snapshot()
        found = matches(snap.items, label)
        if len(found) <= index:
            raise PhoneError(f"label not found on screen: {label}")
        return found[index]

    def tap(self, x=None, y=None, label=None, index=0, double=False, long_press_ms=None, wait_s=None) -> dict:
        if label:
            it = self._find(label, int(index or 0))
            x, y = it.cx, it.cy
        if x is None or y is None:
            raise PhoneError("phone.tap requires x and y, or label")
        px, py = self.px(float(x), float(y))
        if long_press_ms:
            ms = min(max(int(long_press_ms), 100), 2000)
            self._sh(f"input swipe {px} {py} {px} {py} {ms}")
        else:
            self._sh(f"input tap {px} {py}")
            if double:
                self._sh(f"input tap {px} {py}")
        extra = {"tapped_x": round(float(x)), "tapped_y": round(float(y)), "width": round(self.width),
                 "height": round(self.height), "via": "gesture"}
        if wait_s:
            time.sleep(min(max(float(wait_s), 0.1), 5))
        return self.action_result(extra)

    def _focused_text(self) -> tuple[str | None, bool]:
        """The focused field's text (None when no field is focused) and whether it is a password field.
        Read from the tree itself, so an empty field with no hint (left out of `texts`) still counts."""
        focus = self.snapshot().focus
        if focus is None:
            return None, False
        return (None if focus["password"] else focus["text"]), focus["password"]

    def _input_text(self, text: str):
        lines = text.split("\n")
        for n, line in enumerate(lines):
            # `input text` treats %s as a space; send other text in chunks with spaces encoded.
            for chunk in re.findall(r".{1,40}", line, flags=re.S):
                enc = chunk.replace("%", "\\%").replace(" ", "%s")
                self._sh("input text " + shlex.quote(enc))
            if n < len(lines) - 1:
                self._sh("input keyevent KEYCODE_ENTER")

    def type(self, text: str, x=None, y=None, label=None, index=0, enter=False, clear=False, refocus=None,
             method=None) -> dict:
        extra: dict = {"requested_method": method or "auto", "method": "ime", "length": len(text)}
        if any(ord(c) > 126 for c in text):
            raise PhoneError("only plain ASCII text can be typed in this version", {"stage": "insert", **extra})
        if label or (x is not None and y is not None):
            if label:
                it = self._find(label, int(index or 0))
                x, y = it.cx, it.cy
            px, py = self.px(float(x), float(y))
            self._sh(f"input tap {px} {py}")
            extra.update(tapped_x=round(float(x)), tapped_y=round(float(y)))
            time.sleep(0.8)
        before, is_password = self._focused_text()
        if before is None and not is_password:
            raise PhoneError("no text field is focused", {"stage": "focus", **extra})
        if clear:
            self._sh("input keycombination KEYCODE_CTRL_LEFT KEYCODE_A")
            self._sh("input keyevent KEYCODE_DEL")
            before = ""
        self._input_text(text)
        time.sleep(0.3)
        after, _ = self._focused_text()
        if is_password:
            extra["committed"] = True
        else:
            expected = (before or "") + text
            extra["committed"] = after is not None and (after == expected or after.endswith(text) or
                                                         (clear and after == text))
        if not extra["committed"]:
            extra["stage"] = "verify"
        if enter:
            self._sh("input keyevent KEYCODE_ENTER")
            extra["enter_sent"] = True
        result = self.action_result(extra)
        if not extra["committed"]:
            raise PhoneError("the field does not read back the text", result)
        return result

    def key(self, key: str) -> dict:
        k = key.strip().lower().replace("cmd+", "ctrl+")
        if k.startswith("ctrl+") and k[5:] in COMBOS:
            self._sh(f"input keycombination KEYCODE_CTRL_LEFT {COMBOS[k[5:]]}")
        elif k == "quick_settings":
            self._sh("cmd statusbar expand-settings")
        elif k in KEYS:
            self._sh(f"input keyevent {KEYS[k]}")
        else:
            names = sorted(set(KEYS) | {"ctrl+a", "ctrl+c", "ctrl+x", "ctrl+v", "quick_settings"})
            raise PhoneError(f"unsupported key on Android: {key}. Use one of: {', '.join(names)}")
        return self.action_result({"key": key, "via": "keyevent"})

    def swipe(self, direction=None, from_x=None, from_y=None, to_x=None, to_y=None, speed=12) -> dict:
        w, h = self.width, self.height
        if direction:
            d = direction.strip().lower()
            geo = {"down": ((w * .5, h * .68), (w * .5, h * .32)), "up": ((w * .5, h * .32), (w * .5, h * .68)),
                   "left": ((w * .8, h * .5), (w * .2, h * .5)), "right": ((w * .2, h * .5), (w * .8, h * .5))}
            if d not in geo:
                raise PhoneError(f"unknown direction: {direction} (use down, up, left, right)")
            (fx, fy), (tx, ty) = geo[d]
        elif None not in (from_x, from_y, to_x, to_y):
            fx, fy, tx, ty = map(float, (from_x, from_y, to_x, to_y))
        else:
            raise PhoneError("phone.swipe requires direction or from_x/from_y/to_x/to_y")
        spd = min(max(int(speed or 12), 1), 40)
        dist = ((tx - fx) ** 2 + (ty - fy) ** 2) ** 0.5
        ms = max(80, int(dist / spd * 16))
        a, b = self.px(fx, fy), self.px(tx, ty)
        self._sh(f"input swipe {a[0]} {a[1]} {b[0]} {b[1]} {ms}")
        return self.action_result()

    def back(self) -> dict:
        self._sh("input keyevent KEYCODE_BACK")
        return self.action_result()

    def home(self) -> dict:
        self._sh("input keyevent KEYCODE_HOME")
        res = self.action_result()
        launcher = self._sh("cmd package resolve-activity --brief -c android.intent.category.HOME "
                            "-a android.intent.action.MAIN").strip().splitlines()[-1].split("/")[0]
        ok = self._last_snap.package == launcher
        res["outcome"], res["reason"] = ("verified", "ok") if ok else ("not_verified", "homeNotReached")
        return res

    def apps(self) -> dict[str, str]:
        """Launcher label -> package, read once from the APKs (cached per device in ~/.cache)."""
        if self._apps is not None:
            return self._apps
        cache = Path.home() / ".cache" / "droid-agent" / f"apps-{self.serial}.json"
        pkgs = sorted(set(re.findall(r"^\s*([\w.]+)/", self._sh(
            "cmd package query-activities --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER"),
            flags=re.M)))
        if cache.exists():
            data = json.loads(cache.read_text())
            if sorted(data.get("packages", [])) == pkgs:
                self._apps = data["labels"]
                return self._apps
        aapt = self._aapt2()
        labels = {}
        tmp = cache.parent / "apk"
        tmp.mkdir(parents=True, exist_ok=True)
        for pkg in pkgs:
            path = self._sh(f"pm path {pkg}").strip().splitlines()
            base = next((p[8:] for p in path if p.endswith("base.apk")), path[0][8:] if path else None)
            if not base:
                continue
            local = tmp / f"{pkg}.apk"
            self.adb("pull", base, str(local), timeout=120)
            out = subprocess.run([str(aapt), "dump", "badging", str(local)], capture_output=True, text=True).stdout
            m = re.search(r"application-label:'([^']*)'", out) or re.search(r"label='([^']*)'", out)
            labels[m.group(1) if m else pkg] = pkg
            local.unlink(missing_ok=True)
        cache.write_text(json.dumps({"packages": pkgs, "labels": labels}, indent=1))
        self._apps = labels
        return labels

    @staticmethod
    def _aapt2() -> Path:
        import os
        import shutil
        if shutil.which("aapt2"):
            return Path(shutil.which("aapt2"))
        roots = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
                 "/opt/homebrew/share/android-commandlinetools", str(Path.home() / "Library/Android/sdk"),
                 str(Path.home() / "Android/Sdk")]
        for root in filter(None, roots):
            found = sorted(Path(root).glob("build-tools/*/aapt2"))
            if found:
                return found[-1]
        raise SystemExit("aapt2 not found: install Android build-tools or set ANDROID_HOME")

    def open(self, name: str) -> dict:
        apps = self.apps()
        pkg = None
        if name in apps.values():
            pkg = name
        else:
            for label, p in apps.items():
                if fold(label) == fold(name):
                    pkg = p
                    break
        if not pkg:
            closest = difflib.get_close_matches(name, list(apps), n=5, cutoff=0.3)
            similar = f". Similar app names on this phone: {', '.join(closest)}" if closest else ""
            raise PhoneError(f"could not open {name}: appNotFound{similar}. Use the name shown under the app's "
                             f"icon on this phone, or its package name.")
        comp = self._sh(f"cmd package resolve-activity --brief -a android.intent.action.MAIN "
                        f"-c android.intent.category.LAUNCHER {pkg}").strip().splitlines()[-1].strip()
        # -W waits until the app is in front; "Status: ok" also covers an app brought back to where it was left
        # (Settings reopening on its search screen, which belongs to another package).
        out = self._sh(f"am start -W -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n {comp}",
                       timeout=20)
        opened = "Status: ok" in out
        res = self.action_result({"opened": opened, "package": pkg})
        res["outcome"], res["reason"] = ("verified", "ok") if opened else ("not_verified", "appNotOpened")
        if not opened:
            raise PhoneError(f"could not open {name}: appNotOpened", res)
        return res


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()
