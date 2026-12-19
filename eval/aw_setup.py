"""Just enough of AndroidWorld to set up a task and check it on one device, without AndroidWorld's own env.

The set-up is AndroidWorld's (initialize_task / is_successful / tear_down). The phone's clock is left alone: the
tasks used here don't depend on the date (AndroidWorld would otherwise set it to October 2023).
"""

from __future__ import annotations

import json
import os
import random
import shutil
from pathlib import Path

from absl import logging as absl_logging

absl_logging.set_verbosity(absl_logging.WARNING)

from android_env.components import adb_call_parser, adb_controller, config_classes  # noqa: E402
from android_world import registry  # noqa: E402
from android_world.utils import file_utils  # noqa: E402

HERE = Path(__file__).resolve().parent
DATE_FREE = {"MarkorCreateNote", "MarkorEditNote", "MarkorChangeNoteContent", "MarkorAddNoteHeader",
             "ContactsAddContact"}
APPS = ["net.gsantner.markor", "com.google.android.contacts", "com.simplemobiletools.calendar.pro"]


class Controller:
    """The parts of AndroidWorldController that task set-up and checks use, pinned to one serial."""

    def __init__(self, serial: str):
        cfg = config_classes.AdbControllerConfig(adb_path=shutil.which("adb"), device_name=serial)
        self._parser = adb_call_parser.AdbCallParser(adb_controller.AdbController(cfg))
        self.env = self  # file_utils passes controller.env around

    def execute_adb_call(self, request):
        return self._parser.parse(request)

    def pull_file(self, remote_path, timeout_sec=None):
        return file_utils.tmp_directory_from_device(os.path.dirname(remote_path), self, timeout_sec)

    def push_file(self, local_path, remote_path, timeout_sec=None):
        file_utils.clear_directory(os.path.dirname(remote_path), self)
        file_utils.copy_data_to_device(local_path, remote_path, self, timeout_sec)


class Env:
    def __init__(self, serial: str):
        self.controller = Controller(serial)
        self.interaction_cache = ""


def load_suite(name: str = "level1") -> dict:
    return json.loads((HERE / "suites" / f"{name}.json").read_text())


def make_task(task_name: str, suite: dict, seed_base: int = 1000):
    """The task with the same parameters every time: seed = seed_base + the task's place in the suite."""
    if task_name not in DATE_FREE:
        raise SystemExit(f"{task_name} needs AndroidWorld's 2023 clock; not supported yet")
    aw = registry.TaskRegistry().get_registry(registry.TaskRegistry.ANDROID_WORLD_FAMILY)
    cls = aw[task_name]
    seed = seed_base + suite["tasks"].index(task_name)
    random.seed(seed)
    params = cls.generate_random_params()
    task = cls(params)
    task.initialize_device_time = lambda env: None
    return task, seed, params
