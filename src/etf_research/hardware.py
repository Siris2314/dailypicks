"""Find out what this computer can run, and pick an Ollama model that fits it.

`dailypicks setup` uses this to write the computer's own config.local.toml, so the shared config.toml
never has to name anyone's hardware.
"""
from __future__ import annotations

import platform
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Hardware:
    gpu: str | None          # e.g. "NVIDIA ..." or "Apple M-series (unified memory)"; None if not found
    vram_gb: float | None    # memory the model can use on the GPU


@dataclass
class Tier:
    min_vram_gb: float
    model: str
    num_ctx: int
    note: str


# Smallest first. Sizes are Ollama's default 4-bit downloads; each leaves room for the context cache.
TIERS = [
    Tier(0, "qwen3:4b", 8192, "No suitable GPU found: runs on the CPU, so expect a few minutes per run."),
    Tier(6, "qwen3:8b", 12288, "Fits fully on the GPU."),
    Tier(11, "qwen3:14b", 16384, "Fits fully on the GPU, with better reasoning than the 8B model."),
    Tier(22, "qwen3:30b", 16384, "Fits fully on the GPU: the strongest of these options."),
]


def _run(cmd: list[str]) -> str | None:
    if not shutil.which(cmd[0]):
        return None
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def detect() -> Hardware:
    out = _run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    if out:
        best = None
        for line in out.strip().splitlines():
            name, _, mib = line.rpartition(",")
            try:
                gb = float(mib) / 1024
            except ValueError:
                continue
            if best is None or gb > best[1]:
                best = (name.strip(), gb)
        if best:
            return Hardware(gpu=best[0], vram_gb=round(best[1], 1))
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        mem = _run(["sysctl", "-n", "hw.memsize"])
        if mem and mem.strip().isdigit():
            total = int(mem) / 1024 ** 3
            # macOS lets the GPU use roughly two thirds of unified memory
            return Hardware(gpu="Apple silicon (unified memory)", vram_gb=round(total * 0.66, 1))
    return Hardware(gpu=None, vram_gb=None)


def recommend(vram_gb: float | None) -> Tier:
    tier = TIERS[0]
    for t in TIERS:
        if vram_gb is not None and vram_gb >= t.min_vram_gb:
            tier = t
    return tier


def installed_models(host: str) -> list[str] | None:
    try:
        import ollama

        return sorted(m.model for m in ollama.Client(host=host, timeout=10).list().models)
    except Exception:
        return None


# ---------------------------------------------------------------- config.local.toml

def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    s = str(v).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def _dump(data: dict, prefix: str = "") -> list[str]:
    lines, tables = [], []
    for k, v in data.items():
        if isinstance(v, dict):
            tables.append((k, v))
        else:
            lines.append(f"{_toml_value(k) if not k.isidentifier() else k} = {_toml_value(v)}")
    out = lines
    for k, v in tables:
        name = f"{prefix}.{k}" if prefix else k
        out += ["", f"[{name}]"] + _dump(v, name)
    return out


def write_local_config(path: Path, ollama: dict) -> None:
    """Merge settings into config.local.toml, keeping whatever else is already there."""
    data: dict = {}
    if path.exists():
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    data.setdefault("ollama", {}).update(ollama)
    header = ["# This computer's own settings, read on top of config.toml. Git ignores this file.",
              "# Written by `dailypicks setup`; edit freely.", ""]
    body = _dump(data)
    path.write_text("\n".join(header + [line for line in body if line is not None]).lstrip() + "\n",
                    encoding="utf-8")
