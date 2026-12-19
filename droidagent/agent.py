"""The agent loop: a model on OpenRouter (or any OpenAI-style server) drives the phone tools.

Two ways to call tools:
  * "tools": native tool calling (the model returns tool_calls). Used when the provider supports it.
  * "json":  for providers without tool calling, the tools are listed in the prompt and the model replies with
             one JSON object per turn: {"tool": ..., "args": {...}}, or tool "finish" with args.reply to finish.
The task ends when the model replies in plain text (tools) or with "reply" (json), as Muse ends a turn.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .phone import Phone, b64
from .tools import SYSTEM, openai_tools, run_tool, text_tool_list

KEEP_FULL_RESULTS = 8  # older tool results keep everything but their screen texts


@dataclass
class ModelConfig:
    model: str
    provider: str | None = None        # OpenRouter provider tag to pin, e.g. "deepseek" or "inworld"
    mode: str = "tools"                # "tools" or "json"
    reasoning: str | None = None       # None = provider default; else low / medium / high / none
    temperature: float | None = None
    max_tokens: int = 8192
    base_url: str = "https://openrouter.ai/api/v1"
    api_key_file: str | None = None

    def key(self) -> str:
        """OPENROUTER_API_KEY from the environment, else from a .env file (never printed or logged)."""
        if os.environ.get("OPENROUTER_API_KEY"):
            return os.environ["OPENROUTER_API_KEY"]
        path = Path(self.api_key_file) if self.api_key_file else Path(__file__).resolve().parents[1] / ".env"
        if path.exists():
            for line in path.read_text().splitlines():
                if line.startswith("OPENROUTER_API_KEY="):
                    return line.split("=", 1)[1].strip().strip("'\"")
        raise SystemExit(f"set OPENROUTER_API_KEY, or put OPENROUTER_API_KEY=... in {path}")


@dataclass
class Limits:
    max_actions: int = 60
    max_minutes: float = 20


@dataclass
class RunLog:
    steps: list = field(default_factory=list)
    reply: str | None = None
    outcome: str = "running"           # replied / out_of_actions / out_of_time / model_error
    error: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cost: float = 0.0
    model_seconds: float = 0.0
    phone_seconds: float = 0.0
    providers: set = field(default_factory=set)


def _post(cfg: ModelConfig, body: dict, key: str, timeout: float = 300) -> dict:
    req = urllib.request.Request(cfg.base_url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                                          "X-Title": "droid-agent"})
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.load(r)
            if "choices" in data:
                return data
            last = json.dumps(data)[:500]
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}: {e.read().decode(errors='replace')[:500]}"
            if e.code in (400, 401, 402, 403, 404):
                break
        except Exception as e:  # network blips
            last = repr(e)
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(last)


def _short(result: dict) -> dict:
    """An older tool result without its screen texts (keeps the history small)."""
    r = json.loads(json.dumps(result))
    p = r.get("payload")
    if isinstance(p, dict) and "texts" in p:
        p["texts"] = f"[{len(p['texts'])} screen texts from an earlier screen, omitted]"
    return r


class Agent:
    def __init__(self, phone: Phone, cfg: ModelConfig, limits: Limits | None = None, run_dir: Path | None = None,
                 on_step=None):
        self.phone, self.cfg, self.limits = phone, cfg, limits or Limits()
        self.run_dir = run_dir
        self.on_step = on_step
        self.log = RunLog()
        self._key = cfg.key()

    # ---- model call ------------------------------------------------------------------------------------------
    def _call(self, messages: list) -> dict:
        body: dict = {"model": self.cfg.model, "messages": messages, "max_tokens": self.cfg.max_tokens,
                      "usage": {"include": True}}
        if self.cfg.mode == "tools":
            body["tools"] = openai_tools()
        else:
            # A schema whose "tool" must be a real tool name (or "finish"): stops empty {} replies and made-up names.
            names = [t["function"]["name"] for t in openai_tools()] + ["finish"]
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "action", "strict": False,
                "schema": {"type": "object", "properties": {"tool": {"type": "string", "enum": names},
                                                            "args": {"type": "object"}},
                           "required": ["tool", "args"]}}}
        if self.cfg.reasoning:
            body["reasoning"] = {"effort": self.cfg.reasoning} if self.cfg.reasoning != "none" else {"enabled": False}
        if self.cfg.temperature is not None:
            body["temperature"] = self.cfg.temperature
        if self.cfg.provider:
            body["provider"] = {"order": [self.cfg.provider], "allow_fallbacks": False, "require_parameters": True}
        t = time.time()
        data = _post(self.cfg, body, self._key)
        self.log.model_seconds += time.time() - t
        u = data.get("usage") or {}
        self.log.prompt_tokens += u.get("prompt_tokens") or 0
        self.log.completion_tokens += u.get("completion_tokens") or 0
        self.log.reasoning_tokens += (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        self.log.cost += u.get("cost") or 0
        if data.get("provider"):
            self.log.providers.add(data["provider"])
        data["_seconds"] = round(time.time() - t, 2)
        return data

    # ---- the loop --------------------------------------------------------------------------------------------
    def run(self, goal: str) -> RunLog:
        system = SYSTEM
        if self.cfg.mode == "json":
            system += ("\n## How to call a tool\nCall exactly one tool per turn. Reply with ONLY a JSON object: "
                       '"tool" is the tool\'s name and "args" its arguments. Examples:\n'
                       '{"tool": "phone_open", "args": {"name": "Settings"}}\n'
                       '{"tool": "phone_tap", "args": {"label": "Display"}}\n'
                       '{"tool": "phone_type", "args": {"text": "hello", "label": "Search"}}\n'
                       "When the task is finished, reply to the user with:\n"
                       '{"tool": "finish", "args": {"reply": "<what you did, and any answer>"}}\n\n'
                       "Tools:\n" + text_tool_list())
        messages: list = [{"role": "system", "content": system}, {"role": "user", "content": goal}]
        results_idx: list[int] = []   # positions of tool results, to shorten old ones
        image_idx: list[int] = []     # positions of screenshot messages, to keep only the latest
        start = time.time()
        actions = 0
        while True:
            if actions >= self.limits.max_actions:
                self.log.outcome = "out_of_actions"
                break
            if time.time() - start > self.limits.max_minutes * 60:
                self.log.outcome = "out_of_time"
                break
            try:
                data = self._call(messages)
            except Exception as e:
                self.log.outcome, self.log.error = "model_error", str(e)[:800]
                break
            msg = data["choices"][0]["message"]
            reasoning = msg.get("reasoning") or ""
            calls = self._parse_calls(msg)
            if calls is None:  # json mode, unparsable
                messages.append({"role": "assistant", "content": msg.get("content") or ""})
                messages.append({"role": "user", "content": 'Reply with ONLY one JSON object naming a real tool, e.g. '
                                                            '{"tool": "phone_screen", "args": {"include_image": false}}, '
                                                            'or {"tool": "finish", "args": {"reply": "..."}}.'})
                self._record({"kind": "bad_json", "content": msg.get("content"), "reasoning": reasoning,
                              "model_s": data["_seconds"]})
                actions += 1
                continue
            if not calls:  # the final reply
                self.log.reply = self._reply_text(msg)
                self.log.outcome = "replied"
                self._record({"kind": "reply", "content": self.log.reply, "reasoning": reasoning,
                              "model_s": data["_seconds"]})
                break
            if self.cfg.mode == "tools":
                messages.append({"role": "assistant", "content": msg.get("content") or "",
                                 "tool_calls": msg["tool_calls"]})
            else:
                messages.append({"role": "assistant", "content": msg.get("content") or ""})
            images = []
            for call in calls:
                t = time.time()
                result, img = run_tool(self.phone, call["name"], call["args"])
                phone_s = round(time.time() - t, 2)
                self.log.phone_seconds += phone_s
                actions += 1
                shot = self._save_step_image(len(self.log.steps), img)
                self._record({"kind": "tool", "tool": call["name"], "args": call["args"], "result": result,
                              "content": msg.get("content"), "reasoning": reasoning, "model_s": data["_seconds"],
                              "phone_s": phone_s, "image": shot})
                text = json.dumps(result, ensure_ascii=False)
                if self.cfg.mode == "tools":
                    messages.append({"role": "tool", "tool_call_id": call["id"], "content": text})
                else:
                    messages.append({"role": "user", "content": f"Result of {call['name']}: {text}"})
                results_idx.append(len(messages) - 1)
                if img:
                    images.append(img)
            for img in images:
                messages.append({"role": "user", "content": [
                    {"type": "text", "text": "Screenshot from phone_screen:"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64(img)}}]})
                image_idx.append(len(messages) - 1)
            self._trim(messages, results_idx, image_idx)
        return self.log

    def _parse_calls(self, msg: dict):
        if self.cfg.mode == "tools":
            out = []
            for tc in msg.get("tool_calls") or []:
                try:
                    args = json.loads(tc["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {"_unparsed": tc["function"].get("arguments")}
                out.append({"id": tc.get("id"), "name": tc["function"]["name"], "args": args})
            return out
        content = (msg.get("content") or "").strip()
        if content.startswith("```"):
            content = content.strip("`").split("\n", 1)[-1]
        try:
            obj = json.loads(content[content.find("{"):content.rfind("}") + 1])
        except (json.JSONDecodeError, ValueError):
            return None
        if obj.get("tool") == "finish":
            msg["_reply"] = (obj.get("args") or {}).get("reply") or obj.get("reply") or ""
            return []
        if "reply" in obj and "tool" not in obj:
            msg["_reply"] = obj["reply"]
            return []
        if "tool" in obj:
            return [{"id": None, "name": obj["tool"], "args": obj.get("args") or {}}]
        return None

    @staticmethod
    def _reply_text(msg: dict) -> str:
        return msg.get("_reply") or msg.get("content") or ""

    def _trim(self, messages, results_idx, image_idx):
        done = getattr(self, "_shortened", set())
        for i in results_idx[:-KEEP_FULL_RESULTS]:
            if i in done:
                continue
            m = messages[i]
            prefix, _, body = m["content"].partition(": ") if m["role"] == "user" else ("", "", m["content"])
            try:
                short = json.dumps(_short(json.loads(body)), ensure_ascii=False)
            except json.JSONDecodeError:
                continue
            m["content"] = f"{prefix}: {short}" if prefix else short
            done.add(i)
        self._shortened = done
        for i in image_idx[:-1]:
            messages[i]["content"] = "[an earlier screenshot, removed]"

    def _save_step_image(self, n: int, img: bytes | None) -> str | None:
        if not self.run_dir:
            return None
        path = self.run_dir / f"step{n:02d}.jpg"
        path.write_bytes(img or self.phone.screenshot_jpeg(longest=900))
        return path.name

    def _record(self, step: dict):
        step["t"] = round(time.time(), 2)
        self.log.steps.append(step)
        if self.on_step:
            self.on_step(step)
