"""`claude -p` with structured output, plus record/replay so tests and CI run without an LLM.

mode "replay": only recordings; a missing recording is an error (tests, CI).
mode "record": call the model when the turn is not recorded yet, then store it.
mode "live":   always call the model, store nothing.
The recording key covers the system prompt, the output schema, model, effort and the prompt (which
contains the retrieved excerpts), so any change to retrieval or prompt needs a new recording.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
import time
from pathlib import Path


class LLMError(Exception):
    pass


def key(system: str, schema: dict, prompt: str, model: str, effort: str | None) -> str:
    h = hashlib.sha256()
    for part in (system, json.dumps(schema, sort_keys=True), model, str(effort), prompt):
        h.update(part.encode())
        h.update(b"\0")
    return h.hexdigest()[:16]


class LLM:
    def __init__(self, model: str, recordings: str | Path | None = "recordings", mode: str = "replay",
                 effort: str | None = None, timeout: int = 240, max_budget_usd: float = 0.50):
        if mode not in ("replay", "record", "live"):
            raise ValueError(f"unknown mode {mode}")
        self.model, self.mode, self.effort = model, mode, effort
        self.timeout, self.max_budget_usd = timeout, max_budget_usd
        self.dir = Path(recordings) / model if recordings and mode != "live" else None
        self.used: set[Path] = set()
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def complete(self, system: str, schema: dict, prompt: str) -> dict:
        k = key(system, schema, prompt, self.model, self.effort)
        with self._guard:  # identical prompts from parallel workers share one call
            lock = self._locks.setdefault(k, threading.Lock())
        with lock:
            return self._complete(k, system, schema, prompt)

    def _complete(self, k: str, system: str, schema: dict, prompt: str) -> dict:
        path = self.dir / f"{k}.json" if self.dir else None
        if path:
            self.used.add(path)
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
        if self.mode == "replay":
            raise LLMError(f"no recording {path}; run with --mode record")
        rec = self._call(system, schema, prompt)
        rec["key"] = k
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(rec, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        return rec

    def _call(self, system: str, schema: dict, prompt: str) -> dict:
        cmd = ["claude", "-p", "--model", self.model, "--tools", "", "--strict-mcp-config",
               "--setting-sources", "", "--no-session-persistence", "--system-prompt", system,
               "--output-format", "json", "--json-schema", json.dumps(schema),
               "--max-budget-usd", str(self.max_budget_usd)]
        if self.effort:
            cmd += ["--effort", self.effort]
        t0 = time.monotonic()
        last = ""
        for attempt in range(3):
            try:
                p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=self.timeout)
            except subprocess.TimeoutExpired:
                last = f"timeout after {self.timeout}s"
                continue
            if p.returncode == 0:
                try:
                    out = json.loads(p.stdout)
                except json.JSONDecodeError:
                    last = "invalid JSON from claude -p"
                    continue
                if out.get("is_error") or out.get("structured_output") is None:
                    last = str(out.get("result") or out.get("subtype"))[:300]
                    continue
                return {"model": self.model, "effort": self.effort,
                        "resolved_models": sorted((out.get("modelUsage") or {}).keys()),
                        "output": out["structured_output"], "cost_usd": out.get("total_cost_usd"),
                        "duration_ms": out.get("duration_ms"), "wall_ms": int((time.monotonic() - t0) * 1000),
                        "attempts": attempt + 1}
            last = (p.stderr or p.stdout)[:300]
            time.sleep(2 * (attempt + 1))
        raise LLMError(f"claude -p failed after 3 attempts: {last}")
