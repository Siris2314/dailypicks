"""Ollama client that returns validated pydantic objects (structured outputs)."""
from __future__ import annotations

import copy
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from .config import OllamaConfig

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    def structured(self, *, agent: str, system: str, user: str, schema: type[T],
                   allowed_tickers: list[str] | None = None,
                   enums: dict[str, list[str]] | None = None) -> T: ...


@dataclass
class CallRecord:
    agent: str
    seconds: float
    prompt_tokens: int | None
    output_tokens: int | None
    attempts: int
    thinking: str = ""


def _inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Replace local $ref pointers with their definitions (simpler grammars for llama.cpp)."""
    defs = schema.get("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node and node["$ref"].startswith("#/$defs/"):
                target = copy.deepcopy(defs[node["$ref"].split("/")[-1]])
                extra = {k: v for k, v in node.items() if k != "$ref"}
                return walk({**target, **extra})
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)


def _enum_map(allowed_tickers: list[str] | None, enums: dict[str, list[str]] | None) -> dict[str, list[str]]:
    out = dict(enums or {})
    if allowed_tickers is not None:
        out["ticker"] = list(allowed_tickers)
    return {k: sorted(set(v), key=_natural) for k, v in out.items() if v}


def _natural(s: str):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", s)]


def build_json_schema(model: type[BaseModel], allowed_tickers: list[str] | None = None,
                      enums: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """JSON schema for Ollama's `format`. Fields named in `enums` (and every `ticker` field, when
    allowed_tickers is given) may only take the listed values, also inside lists, so the model physically
    cannot invent a ticker or cite a headline it wasn't shown."""
    schema = _inline_refs(model.model_json_schema())
    allowed = _enum_map(allowed_tickers, enums)

    def restrict(node):
        if isinstance(node, dict):
            props = node.get("properties")
            if isinstance(props, dict):
                for name, values in allowed.items():
                    p = props.get(name)
                    if not isinstance(p, dict):
                        continue
                    if p.get("type") == "array":
                        p["items"] = {"type": "string", "enum": values}
                    else:
                        props[name] = {"type": "string", "enum": values}
            for v in node.values():
                restrict(v)
        elif isinstance(node, list):
            for v in node:
                restrict(v)

    restrict(schema)
    return schema


def _check_values(obj: Any, allowed: dict[str, set[str]]) -> list[str]:
    bad = []
    if isinstance(obj, BaseModel):
        for name, value in obj:
            if name in allowed and isinstance(value, str):
                if value not in allowed[name]:
                    bad.append(f"{name}={value}")
            elif name in allowed and isinstance(value, list):
                bad += [f"{name}={v}" for v in value if v not in allowed[name]]
            else:
                bad += _check_values(value, allowed)
    elif isinstance(obj, list):
        for v in obj:
            bad += _check_values(v, allowed)
    return bad


@dataclass
class OllamaLLM:
    cfg: OllamaConfig
    calls: list[CallRecord] = field(default_factory=list)

    def __post_init__(self):
        import ollama

        self._ollama = ollama
        self.client = ollama.Client(host=self.cfg.host, timeout=self.cfg.timeout_seconds)
        self._think = self.cfg.think

    def check(self) -> str:
        """Fail early with a helpful message if Ollama isn't running or the model isn't pulled."""
        try:
            listed = self.client.list()
        except Exception as exc:
            raise LLMError(f"cannot reach Ollama at {self.cfg.host} ({exc}). Is `ollama serve` running?") from exc
        names = {m.model for m in listed.models}
        want = self.cfg.model if ":" in self.cfg.model else f"{self.cfg.model}:latest"
        if want not in names and self.cfg.model not in names:
            raise LLMError(f"model {self.cfg.model!r} is not pulled. Run: ollama pull {self.cfg.model}\n"
                           f"Installed models: {', '.join(sorted(names)) or 'none'}")
        return want

    def unload(self) -> bool:
        """Ask Ollama to drop the model from GPU memory now, instead of keeping it loaded for keep_alive."""
        try:
            self.client.generate(model=self.cfg.model, prompt="", keep_alive=0)
            log.info("unloaded %s from GPU memory", self.cfg.model)
            return True
        except Exception as exc:  # Ollama not running or model never loaded: nothing to free
            log.info("couldn't unload %s: %s", self.cfg.model, exc)
            return False

    def _chat(self, messages: list[dict], fmt: dict) -> Any:
        kwargs: dict[str, Any] = dict(
            model=self.cfg.model, messages=messages, format=fmt, keep_alive=self.cfg.keep_alive,
            options={"temperature": self.cfg.temperature, "num_ctx": self.cfg.num_ctx,
                     "num_predict": self.cfg.max_output_tokens},
        )
        if self._think is not None:
            kwargs["think"] = self._think
        try:
            return self.client.chat(**kwargs)
        except self._ollama.ResponseError as exc:
            if self._think and "think" in str(exc).lower():
                log.warning("model %s does not support thinking; continuing without it", self.cfg.model)
                self._think = None
                kwargs.pop("think")
                return self.client.chat(**kwargs)
            raise

    def structured(self, *, agent: str, system: str, user: str, schema: type[T],
                   allowed_tickers: list[str] | None = None,
                   enums: dict[str, list[str]] | None = None) -> T:
        allowed = _enum_map(allowed_tickers, enums)
        fmt = build_json_schema(schema, allowed_tickers, enums)
        messages = [
            {"role": "system", "content": system + "\n\nRespond with a single JSON object matching the "
                                                   "required schema. No prose outside the JSON."},
            {"role": "user", "content": user},
        ]
        last_err = ""
        start = time.monotonic()
        for attempt in range(1, self.cfg.max_retries + 2):
            try:
                resp = self._chat(messages, fmt)
            except self._ollama.ResponseError as exc:
                raise LLMError(f"{agent}: Ollama error: {exc}") from exc
            except Exception as exc:  # connection reset, timeout
                raise LLMError(f"{agent}: request to Ollama failed: {exc}") from exc
            content = resp.message.content or ""
            prompt_tokens = getattr(resp, "prompt_eval_count", None)
            if getattr(resp, "done_reason", None) == "length":
                # the model ran away (often by repeating itself inside a string): start the call over
                # with a firm length instruction rather than feeding the runaway text back to it
                last_err = f"output hit the {self.cfg.max_output_tokens}-token limit"
                log.warning("%s: %s on attempt %d; retrying", agent, last_err, attempt)
                messages = [messages[0], {"role": "user", "content": user + "\n\nImportant: keep every text "
                                          "field to one to three short sentences. Do not repeat yourself."}]
                continue
            if prompt_tokens and prompt_tokens >= self.cfg.num_ctx * 0.95:
                log.warning("%s: prompt used %s of %s context tokens and may have been truncated; "
                            "raise ollama.num_ctx or lower news.max_headlines", agent, prompt_tokens,
                            self.cfg.num_ctx)
            try:
                obj = schema.model_validate_json(content)
                bad = _check_values(obj, {k: set(v) for k, v in allowed.items()})
                if bad:
                    raise ValueError(f"values not in the provided data: {bad}")
            except (ValidationError, ValueError) as exc:
                last_err = str(exc)[:800]
                log.info("%s: invalid output on attempt %d: %s", agent, attempt, last_err.splitlines()[0])
                messages += [
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": f"That JSON was invalid:\n{last_err}\nReturn corrected JSON only."},
                ]
                continue
            self.calls.append(CallRecord(
                agent=agent, seconds=round(time.monotonic() - start, 1), prompt_tokens=prompt_tokens,
                output_tokens=getattr(resp, "eval_count", None), attempts=attempt,
                thinking=getattr(resp.message, "thinking", None) or "",
            ))
            return obj
        raise LLMError(f"{agent}: no valid output after {self.cfg.max_retries + 1} attempts: {last_err}")


def dumps(obj: BaseModel) -> str:
    return json.dumps(obj.model_dump(), indent=2)
