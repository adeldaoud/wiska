#!/usr/bin/env python3
"""Benchmark LocalWisper cleanup providers without importing the Qt app."""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import hashlib
import json
import os
import platform
import queue
import re
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
CONFIG_PATH = REPO_ROOT / "src" / "config.yaml"
DEFAULT_SAMPLES_PATH = HERE / "samples.json"
DEFAULT_OUTPUT_DIR = HERE

WORD_RE = re.compile(r"[A-Za-zÀ-ÿ0-9]+(?:['-][A-Za-zÀ-ÿ0-9]+)?")
CAP_WORD_RE = re.compile(r"\b[A-ZÀ-Ý][A-Za-zÀ-ÿ0-9]*(?:[-'][A-Za-zÀ-ÿ0-9]+)?\b")
SAFE_HOST_RE = re.compile(r"[^A-Za-z0-9_.-]+")

SV_MARKERS = {
    "att", "och", "det", "den", "jag", "du", "vi", "ni", "ska", "kan",
    "inte", "för", "från", "till", "med", "på", "är", "har", "som",
    "imorgon", "idag", "anteckningarna", "bokningen", "hälsa", "mötet",
}
EN_MARKERS = {
    "the", "and", "that", "this", "please", "meeting", "tomorrow", "today",
    "with", "from", "for", "can", "will", "should", "notes", "agenda",
    "email", "send", "ask", "tell",
}

DEFAULT_PROMPT = (
    "You are a speech-to-text post-processor. Return only the cleaned text. "
    "Fix punctuation, capitalization, filler words, and obvious transcription "
    "errors. Preserve language, meaning, tone, and proper nouns."
)


@dataclass
class Sample:
    id: str
    text: str
    lang: str
    length_class: str
    proper_nouns: list[str] = field(default_factory=list)
    source: str = "builtin"
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def class_key(self) -> str:
        return f"{self.lang}-{self.length_class}"


@dataclass
class ProviderResult:
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


class ProviderUnavailable(RuntimeError):
    pass


class BaseProvider:
    name = "base"

    def __init__(self, args: argparse.Namespace, system_prompt: str):
        self.args = args
        self.system_prompt = system_prompt
        self.metadata: dict[str, Any] = {
            "provider": self.name,
            "model_name": None,
            "version": None,
            "api_header": None,
        }

    def load(self) -> None:
        return None

    def process(self, text: str) -> ProviderResult:
        raise NotImplementedError

    def close(self) -> None:
        return None


class IdentityProvider(BaseProvider):
    name = "identity"

    def load(self) -> None:
        self.metadata.update({
            "model_name": "identity-noop",
            "version": "builtin",
            "api_header": None,
        })

    def process(self, text: str) -> ProviderResult:
        return ProviderResult(text=text, meta={"noop": True})


class LlamaCppProvider(BaseProvider):
    name = "local-llama-cpp"

    def __init__(self, args: argparse.Namespace, system_prompt: str):
        super().__init__(args, system_prompt)
        self._llm = None
        self._model_path: Path | None = None

    def _resolve_model_path(self) -> Path:
        candidates: list[Path] = []
        if self.args.local_model_path:
            candidates.append(Path(self.args.local_model_path).expanduser())
        env_path = os.environ.get("LOCALWISPER_CLEANUP_GGUF")
        if env_path:
            candidates.append(Path(env_path).expanduser())
        candidates.extend([
            REPO_ROOT / "models" / "cleanup" / "gemma-4-E4B-it-Q4_K_M.gguf",
            REPO_ROOT / "models" / "gemma-4-E4B-it-Q4_K_M.gguf",
        ])
        cleanup_dir = REPO_ROOT / "models" / "cleanup"
        if cleanup_dir.exists():
            candidates.extend(sorted(cleanup_dir.glob("*.gguf")))
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
        raise ProviderUnavailable(
            "no GGUF found; pass --local-model-path or set LOCALWISPER_CLEANUP_GGUF"
        )

    def load(self) -> None:
        try:
            import llama_cpp
            from llama_cpp import Llama
        except Exception as exc:
            raise ProviderUnavailable(f"llama_cpp unavailable: {exc}") from exc

        model_path = self._resolve_model_path()
        kwargs: dict[str, Any] = {
            "model_path": str(model_path),
            "n_ctx": self.args.n_ctx,
            "n_threads": self.args.n_threads,
            "verbose": False,
        }
        if self.args.n_gpu_layers is not None:
            kwargs["n_gpu_layers"] = self.args.n_gpu_layers

        self._llm = Llama(**kwargs)
        self._model_path = model_path
        self.metadata.update({
            "model_name": model_path.name,
            "model_path": str(model_path),
            "model_size_bytes": model_path.stat().st_size,
            "version": getattr(llama_cpp, "__version__", "unknown"),
            "api_header": None,
            "n_ctx": self.args.n_ctx,
            "n_threads": self.args.n_threads,
            "n_gpu_layers": self.args.n_gpu_layers,
        })

    def process(self, text: str) -> ProviderResult:
        if self._llm is None:
            raise RuntimeError("provider not loaded")
        response = self._llm.create_chat_completion(
            messages=[
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": text},
            ],
            max_tokens=estimate_max_tokens(text),
            temperature=0.1,
        )
        output = response["choices"][0]["message"]["content"].strip()
        if output == "KEEP":
            output = text
        return ProviderResult(text=output, meta={"finish_reason": response["choices"][0].get("finish_reason")})


class OllamaProvider(BaseProvider):
    name = "ollama"

    def __init__(self, args: argparse.Namespace, system_prompt: str):
        super().__init__(args, system_prompt)
        self.base_url = (args.ollama_url or os.environ.get("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
        self.model = args.ollama_model

    def load(self) -> None:
        try:
            version, headers = http_json("GET", f"{self.base_url}/api/version", timeout_s=self.args.timeout_s)
        except Exception as exc:
            raise ProviderUnavailable(f"Ollama unavailable at {self.base_url}: {exc}") from exc

        self.metadata.update({
            "model_name": self.model,
            "version": version.get("version", "unknown") if isinstance(version, dict) else "unknown",
            "api_header": headers.get("Server") or headers.get("server"),
            "base_url": self.base_url,
        })

        body = {
            "model": self.model,
            "prompt": "ping",
            "stream": False,
            "keep_alive": self.args.ollama_keep_alive,
            "options": {"num_predict": 1, "temperature": 0},
        }
        try:
            http_json("POST", f"{self.base_url}/api/generate", body, timeout_s=self.args.timeout_s)
        except Exception as exc:
            raise ProviderUnavailable(f"Ollama model pre-load failed for {self.model}: {exc}") from exc

    def process(self, text: str) -> ProviderResult:
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": text},
            ],
            "stream": False,
            "keep_alive": self.args.ollama_keep_alive,
            "options": {"temperature": 0.1, "num_predict": estimate_max_tokens(text)},
        }
        data, _headers = http_json("POST", f"{self.base_url}/api/chat", body, timeout_s=self.args.timeout_s)
        output = ((data.get("message") or {}).get("content") or "").strip()
        if output == "KEEP":
            output = text
        meta = {
            "model": data.get("model"),
            "total_duration_ns": data.get("total_duration"),
            "load_duration_ns": data.get("load_duration"),
            "eval_count": data.get("eval_count"),
        }
        return ProviderResult(text=output, meta=meta)


class AnthropicProvider(BaseProvider):
    name = "anthropic"

    def __init__(self, args: argparse.Namespace, system_prompt: str):
        super().__init__(args, system_prompt)
        self.model = args.anthropic_model
        self._client = None

    def load(self) -> None:
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise ProviderUnavailable("ANTHROPIC_API_KEY is not set")
        try:
            import anthropic
            from anthropic import Anthropic
        except Exception as exc:
            raise ProviderUnavailable(f"anthropic package unavailable: {exc}") from exc
        try:
            self._client = Anthropic(api_key=api_key, timeout=self.args.timeout_s)
        except TypeError:
            self._client = Anthropic(api_key=api_key)
        self.metadata.update({
            "model_name": self.model,
            "version": getattr(anthropic, "__version__", "unknown"),
            "api_header": "anthropic-version: 2023-06-01",
        })

    def process(self, text: str) -> ProviderResult:
        if self._client is None:
            raise RuntimeError("provider not loaded")
        response = self._client.messages.create(
            model=self.model,
            max_tokens=estimate_max_tokens(text),
            temperature=0.1,
            system=self.system_prompt,
            messages=[{"role": "user", "content": text}],
        )
        output = response.content[0].text.strip()
        if output == "KEEP":
            output = text
        return ProviderResult(
            text=output,
            meta={
                "response_id": getattr(response, "id", None),
                "response_model": getattr(response, "model", None),
                "stop_reason": getattr(response, "stop_reason", None),
            },
        )


class ClaudeCliProvider(BaseProvider):
    name = "claude-cli"

    def __init__(self, args: argparse.Namespace, system_prompt: str):
        super().__init__(args, system_prompt)
        self.model = args.claude_cli_model
        self.exe: str | None = None
        self.proc: subprocess.Popen | None = None
        self.reader: threading.Thread | None = None
        self.events: queue.Queue[str | None] = queue.Queue()
        self.lock = threading.Lock()

    def _resolve_exe(self) -> str:
        exe = shutil.which("claude")
        if not exe:
            raise ProviderUnavailable("claude CLI not found on PATH")
        if sys.platform == "win32" and exe.lower().endswith(".cmd"):
            real_exe = Path(exe).parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
            if real_exe.is_file():
                return str(real_exe)
        return exe

    def load(self) -> None:
        self.exe = self._resolve_exe()
        version = "unknown"
        try:
            completed = subprocess.run(
                [self.exe, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            version = (completed.stdout or completed.stderr or "unknown").strip()
        except Exception:
            pass
        self._spawn()
        warm = self._send("ack", timeout_s=self.args.timeout_s)
        if warm is None:
            raise ProviderUnavailable("claude CLI stream-json warmup failed")
        self.metadata.update({
            "model_name": self.model,
            "version": version,
            "api_header": "claude-cli stream-json",
        })

    def _spawn(self) -> None:
        if self.exe is None:
            raise ProviderUnavailable("claude CLI executable not resolved")
        cmd = [
            self.exe,
            "--print",
            "--model", self.model,
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--system-prompt", self.system_prompt,
            "--strict-mcp-config",
            "--mcp-config", '{"mcpServers":{}}',
            "--no-session-persistence",
            "--disable-slash-commands",
            "--setting-sources", "user",
            "--verbose",
        ]
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=0,
                creationflags=0x08000000 if sys.platform == "win32" else 0,
            )
        except Exception as exc:
            raise ProviderUnavailable(f"failed to spawn claude CLI: {exc}") from exc
        self.reader = threading.Thread(target=self._reader_loop, name="claude-cli-reader", daemon=True)
        self.reader.start()

    def _reader_loop(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                self.events.put(line)
        finally:
            self.events.put(None)

    def _send(self, text: str, timeout_s: float) -> str | None:
        with self.lock:
            if self.proc is None or self.proc.poll() is not None or self.proc.stdin is None:
                return None
            msg = {"type": "user", "message": {"role": "user", "content": text}}
            try:
                self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            except Exception:
                return None

            deadline = time.perf_counter() + timeout_s
            while time.perf_counter() < deadline:
                try:
                    line = self.events.get(timeout=min(1.0, max(0.01, deadline - time.perf_counter())))
                except queue.Empty:
                    continue
                if line is None:
                    return None
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") == "result":
                    if event.get("subtype") == "success":
                        return event.get("result") or ""
                    return None
            return None

    def process(self, text: str) -> ProviderResult:
        output = self._send(text, timeout_s=self.args.timeout_s)
        if output is None:
            raise RuntimeError("claude CLI request failed")
        output = output.strip()
        if output == "KEEP":
            output = text
        return ProviderResult(text=output, meta={"model": self.model})

    def close(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


PROVIDERS = {
    "identity": IdentityProvider,
    "local": LlamaCppProvider,
    "llama": LlamaCppProvider,
    "llama-cpp": LlamaCppProvider,
    "ollama": OllamaProvider,
    "anthropic": AnthropicProvider,
    "claude-cli": ClaudeCliProvider,
}


BUILTIN_SAMPLES: list[dict[str, Any]] = [
    {
        "id": "builtin-en-short-1",
        "text": "ask Annika Bergfors if Mikael Strand can join today",
        "lang": "en",
        "length_class": "short",
        "proper_nouns": ["Annika Bergfors", "Mikael Strand"],
    },
    {
        "id": "builtin-en-short-2",
        "text": "send Stellan Ek the project link",
        "lang": "en",
        "length_class": "short",
        "proper_nouns": ["Stellan Ek"],
    },
    {
        "id": "builtin-sv-short-1",
        "text": "fråga Annika Bergfors om Mikael Strand kan komma idag",
        "lang": "sv",
        "length_class": "short",
        "proper_nouns": ["Annika Bergfors", "Mikael Strand"],
    },
    {
        "id": "builtin-sv-short-2",
        "text": "skicka projektlänken till Stellan Ek",
        "lang": "sv",
        "length_class": "short",
        "proper_nouns": ["Stellan Ek"],
    },
    {
        "id": "builtin-en-medium-1",
        "text": "um I think Annika Bergfors said the Luna Bar booking on Sundsgatan is better than the cafe near Norrfjord Institute tomorrow",
        "lang": "en",
        "length_class": "medium",
        "proper_nouns": ["Annika Bergfors", "Luna Bar", "Sundsgatan", "Norrfjord Institute"],
    },
    {
        "id": "builtin-en-medium-2",
        "text": "please tell Mikael Strand that the Grenfell notes are in the shared folder and that I will update the agenda",
        "lang": "en",
        "length_class": "medium",
        "proper_nouns": ["Mikael Strand", "Grenfell"],
    },
    {
        "id": "builtin-sv-medium-1",
        "text": "jag tror att Annika Bergfors sa att bokningen på Luna Bar vid Sundsgatan passar bättre än kafet nära Norrfjord Institute imorgon",
        "lang": "sv",
        "length_class": "medium",
        "proper_nouns": ["Annika Bergfors", "Luna Bar", "Sundsgatan", "Norrfjord Institute"],
    },
    {
        "id": "builtin-sv-medium-2",
        "text": "påminn Mikael Strand om att Grenfell-anteckningarna ligger i den delade mappen och att jag uppdaterar agendan",
        "lang": "sv",
        "length_class": "medium",
        "proper_nouns": ["Mikael Strand", "Grenfell"],
    },
    {
        "id": "builtin-en-long-1",
        "text": "uh can you write to Annika Bergfors and say that Mikael Strand confirmed the community workshop time, but we still need Stellan Ek to check whether the Norrfjord Institute room booking includes the video equipment",
        "lang": "en",
        "length_class": "long",
        "proper_nouns": ["Annika Bergfors", "Mikael Strand", "Stellan Ek", "Norrfjord Institute"],
    },
    {
        "id": "builtin-en-long-2",
        "text": "please draft a reply to Jonas Berg explaining that the shared folder has the latest event-planning tables and accessibility notes, and that I will send the volunteer task list after the meeting",
        "lang": "en",
        "length_class": "long",
        "proper_nouns": ["Jonas Berg"],
    },
    {
        "id": "builtin-sv-long-1",
        "text": "eh skriv till Annika Bergfors och säg att Mikael Strand bekräftade tiden för samhällsworkshopen men att vi fortfarande behöver Stellan Ek för att kontrollera rumsbokningen på Norrfjord Institute",
        "lang": "sv",
        "length_class": "long",
        "proper_nouns": ["Annika Bergfors", "Mikael Strand", "Stellan Ek", "Norrfjord Institute"],
    },
    {
        "id": "builtin-sv-long-2",
        "text": "skriv ett svar till Jonas Berg om att den delade mappen innehåller de senaste evenemangstabellerna och tillgänglighetsanteckningarna och att jag skickar volontärernas uppgiftslista efter mötet",
        "lang": "sv",
        "length_class": "long",
        "proper_nouns": ["Jonas Berg"],
    },
]


def estimate_max_tokens(text: str) -> int:
    return min(max(max(len(text) // 3, len(tokenize_words(text)) * 2) + 64, 128), 2048)


def http_json(
    method: str,
    url: str,
    body: dict[str, Any] | None = None,
    timeout_s: float = 30.0,
) -> tuple[dict[str, Any], dict[str, str]]:
    data = None
    headers = {"Content-Type": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw) if raw else {}
        return parsed, {k: v for k, v in resp.headers.items()}


def load_system_prompt(config_path: Path = CONFIG_PATH) -> str:
    try:
        import yaml
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        prompt = ((data or {}).get("ai_processing") or {}).get("system_prompt")
        if isinstance(prompt, str) and prompt.strip():
            return prompt.strip()
    except Exception:
        pass

    try:
        prompt = fallback_read_system_prompt(config_path)
        if prompt:
            return prompt
    except Exception:
        pass
    return DEFAULT_PROMPT


def fallback_read_system_prompt(config_path: Path) -> str:
    lines = config_path.read_text(encoding="utf-8").splitlines()
    in_ai = False
    capturing = False
    chunks: list[str] = []
    for line in lines:
        if line and not line.startswith(" "):
            if capturing:
                break
            in_ai = line.strip() == "ai_processing:"
            continue
        if not in_ai:
            continue
        if not capturing and line.startswith("  system_prompt:"):
            value = line.split(":", 1)[1].lstrip()
            if value.startswith("'"):
                value = value[1:]
                if value.endswith("'") and len(value) > 1:
                    return value[:-1].replace("''", "'").strip()
                chunks.append(value)
                capturing = True
            else:
                return value.strip().strip('"').strip()
            continue
        if capturing:
            if line.startswith("  ") and re.match(r"^  [A-Za-z0-9_]+:", line):
                break
            value = line[4:] if line.startswith("    ") else line.strip()
            if value.endswith("'"):
                chunks.append(value[:-1])
                break
            chunks.append(value)
    return "\n".join(chunks).replace("''", "'").strip()


def tokenize_words(text: str) -> list[str]:
    return WORD_RE.findall(text or "")


def normalize_lang(lang: str | None) -> str:
    value = (lang or "").lower().strip()
    if value.startswith("sv") or value in {"se", "swe", "swedish"}:
        return "sv"
    if value.startswith("en") or value in {"eng", "english"}:
        return "en"
    return "unknown"


def classify_length(text: str) -> str:
    wc = len(tokenize_words(text))
    if wc <= 12:
        return "short"
    if wc <= 35:
        return "medium"
    return "long"


def detect_language(text: str) -> str:
    words = [w.lower() for w in tokenize_words(text)]
    if len(words) >= 3:
        try:
            from langdetect import DetectorFactory, detect
            DetectorFactory.seed = 0
            detected = normalize_lang(detect(text))
            if detected in {"en", "sv"}:
                return detected
        except Exception:
            pass

    word_set = set(words)
    sv_score = sum(1 for w in word_set if w in SV_MARKERS)
    en_score = sum(1 for w in word_set if w in EN_MARKERS)
    if re.search(r"[åäöÅÄÖ]", text or ""):
        sv_score += 2
    if sv_score > en_score and sv_score > 0:
        return "sv"
    if en_score > sv_score and en_score > 0:
        return "en"
    return "unknown"


def load_samples(path: Path) -> tuple[list[Sample], str]:
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data.get("samples", data) if isinstance(data, dict) else data
        samples: list[Sample] = []
        for index, row in enumerate(rows or []):
            if not isinstance(row, dict):
                continue
            text = str(row.get("text") or row.get("input") or row.get("parakeet_raw") or "").strip()
            if not text:
                continue
            lang = normalize_lang(row.get("lang") or row.get("language"))
            if lang == "unknown":
                lang = detect_language(text)
            length_class = row.get("length_class") or classify_length(text)
            proper_nouns = row.get("proper_nouns") or row.get("proper_nouns_expected") or []
            if not isinstance(proper_nouns, list):
                proper_nouns = []
            samples.append(Sample(
                id=str(row.get("id") or f"sample-{index + 1:04d}"),
                text=text,
                lang=lang if lang in {"en", "sv"} else "unknown",
                length_class=length_class,
                proper_nouns=[str(x) for x in proper_nouns],
                source=str(row.get("source") or row.get("source_sidecar") or path),
                meta={k: v for k, v in row.items() if k not in {"text", "input", "parakeet_raw"}},
            ))
        if samples:
            return samples, str(path)

    return [
        Sample(
            id=str(row["id"]),
            text=str(row["text"]),
            lang=str(row["lang"]),
            length_class=str(row["length_class"]),
            proper_nouns=list(row.get("proper_nouns", [])),
            source="builtin",
        )
        for row in BUILTIN_SAMPLES
    ], "builtin"


def word_swap_rate(before: str, after: str) -> float:
    left = [w.lower() for w in tokenize_words(before)]
    right = [w.lower() for w in tokenize_words(after)]
    if not left:
        return 0.0 if not right else 1.0
    matcher = difflib.SequenceMatcher(a=left, b=right, autojunk=False)
    changed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            changed += max(i2 - i1, j2 - j1)
    return changed / len(left)


def proper_noun_swap_count(before: str, after: str) -> int:
    left = CAP_WORD_RE.findall(before or "")
    right = CAP_WORD_RE.findall(after or "")
    matcher = difflib.SequenceMatcher(a=left, b=right, autojunk=False)
    changed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            changed += max(i2 - i1, j2 - j1)
    return changed


def unchanged(before: str, after: str) -> bool:
    return " ".join((before or "").split()) == " ".join((after or "").split())


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * pct / 100.0
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    weight = pos - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def pct_true(values: list[bool]) -> float | None:
    return 100.0 * sum(1 for v in values if v) / len(values) if values else None


def fmt(value: Any, digits: int = 1) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def provider_names(raw: str) -> list[str]:
    names = [p.strip().lower() for p in raw.split(",") if p.strip()]
    if not names or "all" in names:
        return ["identity", "local", "ollama", "anthropic", "claude-cli"]
    return names


def evaluate_call(sample: Sample, output: str, latency_ms: float, deadline_ms: float) -> dict[str, Any]:
    output_lang = detect_language(output)
    preserved = output_lang == sample.lang or output_lang == "unknown"
    return {
        "sample_id": sample.id,
        "class": sample.class_key,
        "lang": sample.lang,
        "length_class": sample.length_class,
        "latency_ms": latency_ms,
        "within_deadline": latency_ms <= deadline_ms,
        "word_swap_rate": word_swap_rate(sample.text, output),
        "proper_noun_swap_count": proper_noun_swap_count(sample.text, output),
        "unchanged": unchanged(sample.text, output),
        "language_detected": output_lang,
        "language_preserved": preserved,
        "input_chars": len(sample.text),
        "output_chars": len(output),
    }


def summarize(
    runs: list[dict[str, Any]],
    providers: dict[str, dict[str, Any]],
    deadline_ms: float,
) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for run in runs:
        if run.get("status") != "ok":
            continue
        groups.setdefault((run["provider"], run["class"]), []).append(run)

    rows: list[dict[str, Any]] = []
    for (provider, class_key), items in sorted(groups.items()):
        warm = [r["latency_ms"] for r in items if not r.get("first_call_for_class")]
        latency_pool = warm or [r["latency_ms"] for r in items]
        cold_first = [r["latency_ms"] for r in items if r.get("first_call_for_class")]
        rows.append({
            "provider": provider,
            "class": class_key,
            "n": len(items),
            "warm_n": len(warm),
            "cold_start_s": providers.get(provider, {}).get("cold_start_s"),
            "cold_first_call_ms": cold_first[0] if cold_first else None,
            "warm_latency_median_ms": statistics.median(latency_pool) if latency_pool else None,
            "warm_latency_p95_ms": percentile(latency_pool, 95),
            "within_deadline_pct": pct_true([r["within_deadline"] for r in items]),
            "deadline_ms": deadline_ms,
            "word_swap_rate_pct": (mean([r["word_swap_rate"] for r in items]) or 0.0) * 100.0,
            "unchanged_pct": pct_true([r["unchanged"] for r in items]),
            "language_preserved_pct": pct_true([r["language_preserved"] for r in items]),
            "proper_noun_swap_total": sum(int(r["proper_noun_swap_count"]) for r in items),
            "proper_noun_swap_avg": mean([float(r["proper_noun_swap_count"]) for r in items]),
        })
    return rows


def render_markdown(result: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append(f"# Cleanup Benchmark - {result['hostname']}")
    lines.append("")
    lines.append(f"- Created: {result['created_at']}")
    lines.append(f"- Python: {result['python']}")
    lines.append(f"- Samples: {result['samples_source']} ({result['sample_count']})")
    lines.append(f"- Deadline: {result['deadline_ms']} ms")
    lines.append(f"- Prompt SHA256: `{result['system_prompt_sha256']}`")
    lines.append("")
    lines.append("## Providers")
    lines.append("")
    lines.append("| Provider | Status | Model | Version | API header | cold_start_s | Note |")
    lines.append("|---|---:|---|---|---|---:|---|")
    for name, info in result["providers"].items():
        meta = info.get("metadata") or {}
        lines.append(
            f"| {name} | {info.get('status')} | {meta.get('model_name') or '-'} | "
            f"{meta.get('version') or '-'} | {meta.get('api_header') or '-'} | "
            f"{fmt(info.get('cold_start_s'), 2)} | {info.get('error') or ''} |"
        )

    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append("| Provider | Class | n | warm n | cold_start_s | cold first ms | warm median ms | warm p95 ms | within deadline % | word swap % | unchanged % | lang preserved % | proper noun swaps |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for row in result["summary"]:
        lines.append(
            f"| {row['provider']} | {row['class']} | {row['n']} | {row['warm_n']} | "
            f"{fmt(row['cold_start_s'], 2)} | {fmt(row['cold_first_call_ms'])} | "
            f"{fmt(row['warm_latency_median_ms'])} | {fmt(row['warm_latency_p95_ms'])} | "
            f"{fmt(row['within_deadline_pct'])} | {fmt(row['word_swap_rate_pct'], 2)} | "
            f"{fmt(row['unchanged_pct'])} | {fmt(row['language_preserved_pct'])} | "
            f"{row['proper_noun_swap_total']} |"
        )

    lines.append("")
    lines.append("## DECISION")
    lines.append("")
    lines.append("- Winner:")
    lines.append("- Acceptable fallback:")
    lines.append("- Rejected providers:")
    lines.append("- Blocking risks:")
    lines.append("- Follow-up validation:")
    lines.append("- Ship decision:")
    lines.append("")
    return "\n".join(lines)


def run_benchmark(args: argparse.Namespace) -> dict[str, Any]:
    system_prompt = load_system_prompt()
    samples, samples_source = load_samples(Path(args.samples).expanduser())
    if args.classes:
        wanted = {c.strip().lower() for c in args.classes.split(",") if c.strip()}
        samples = [s for s in samples if s.class_key.lower() in wanted or s.length_class.lower() in wanted or s.lang.lower() in wanted]
    if args.limit:
        samples = samples[:args.limit]

    host = SAFE_HOST_RE.sub("_", socket.gethostname())
    provider_info: dict[str, dict[str, Any]] = {}
    runs: list[dict[str, Any]] = []

    for requested_name in provider_names(args.providers):
        provider_cls = PROVIDERS.get(requested_name)
        if provider_cls is None:
            provider_info[requested_name] = {
                "status": "skipped",
                "error": "unknown provider",
                "cold_start_s": None,
                "metadata": {"provider": requested_name},
            }
            continue

        provider = provider_cls(args, system_prompt)
        name = provider.name
        start = time.perf_counter()
        try:
            provider.load()
            cold_start_s = time.perf_counter() - start
            provider_info[name] = {
                "status": "ok",
                "error": None,
                "cold_start_s": cold_start_s,
                "metadata": provider.metadata,
            }
        except ProviderUnavailable as exc:
            provider_info[name] = {
                "status": "skipped",
                "error": str(exc),
                "cold_start_s": None,
                "metadata": provider.metadata,
            }
            continue
        except Exception as exc:
            provider_info[name] = {
                "status": "error",
                "error": repr(exc),
                "cold_start_s": None,
                "metadata": provider.metadata,
            }
            continue

        first_class_seen: set[str] = set()
        try:
            for sample in samples:
                for iteration in range(args.repeat):
                    first_for_class = sample.class_key not in first_class_seen
                    first_class_seen.add(sample.class_key)
                    t0 = time.perf_counter()
                    try:
                        provider_result = provider.process(sample.text)
                        latency_ms = (time.perf_counter() - t0) * 1000.0
                        metrics = evaluate_call(sample, provider_result.text, latency_ms, args.deadline_ms)
                        runs.append({
                            "provider": name,
                            "status": "ok",
                            "iteration": iteration,
                            "first_call_for_class": first_for_class,
                            "input": sample.text,
                            "output": provider_result.text,
                            "provider_meta": provider_result.meta,
                            **metrics,
                        })
                    except Exception as exc:
                        latency_ms = (time.perf_counter() - t0) * 1000.0
                        runs.append({
                            "provider": name,
                            "status": "error",
                            "iteration": iteration,
                            "first_call_for_class": first_for_class,
                            "sample_id": sample.id,
                            "class": sample.class_key,
                            "latency_ms": latency_ms,
                            "error": repr(exc),
                        })
        finally:
            provider.close()

    result = {
        "schema_version": 1,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "hostname": host,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "repo_root": str(REPO_ROOT),
        "deadline_ms": args.deadline_ms,
        "repeat": args.repeat,
        "samples_source": samples_source,
        "sample_count": len(samples),
        "system_prompt_source": str(CONFIG_PATH),
        "system_prompt_sha256": hashlib.sha256(system_prompt.encode("utf-8")).hexdigest(),
        "providers": provider_info,
        "runs": runs,
        "summary": [],
        "decision_template": {
            "winner": "",
            "acceptable_fallback": "",
            "rejected_providers": [],
            "blocking_risks": [],
            "follow_up_validation": [],
            "ship_decision": "",
        },
    }
    result["summary"] = summarize(runs, provider_info, args.deadline_ms)
    return result


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark LocalWisper cleanup providers.")
    parser.add_argument("--samples", default=str(DEFAULT_SAMPLES_PATH), help="Path to samples.json.")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR), help="Directory for results-<hostname>.json/.md.")
    parser.add_argument("--providers", default="identity,local,ollama,anthropic,claude-cli",
                        help="Comma list: identity, local, ollama, anthropic, claude-cli, all.")
    parser.add_argument("--repeat", type=int, default=1, help="Calls per sample. First call per class is cold-first.")
    parser.add_argument("--limit", type=int, default=0, help="Optional sample cap after loading/filtering.")
    parser.add_argument("--classes", default="", help="Comma filter, e.g. en-short,sv,long.")
    parser.add_argument("--deadline-ms", type=float, default=1500.0)
    parser.add_argument("--timeout-s", type=float, default=60.0)

    parser.add_argument("--local-model-path", default="", help="GGUF path for llama-cpp provider.")
    parser.add_argument("--n-ctx", type=int, default=4096)
    parser.add_argument("--n-threads", type=int, default=max(1, (os.cpu_count() or 4) - 2))
    parser.add_argument("--n-gpu-layers", type=int, default=None)

    parser.add_argument("--ollama-url", default="", help="Default: OLLAMA_HOST or http://localhost:11434.")
    parser.add_argument("--ollama-model", default=os.environ.get("LOCALWISPER_OLLAMA_MODEL", "gemma3:1b"))
    parser.add_argument("--ollama-keep-alive", default="15m")

    parser.add_argument("--anthropic-model", default=os.environ.get("LOCALWISPER_ANTHROPIC_MODEL", "claude-3-5-haiku-latest"))
    parser.add_argument("--claude-cli-model", default=os.environ.get("LOCALWISPER_CLAUDE_CLI_MODEL", "haiku"))
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    result = run_benchmark(args)

    output_dir = Path(args.output_dir).expanduser()
    output_dir.mkdir(parents=True, exist_ok=True)
    base = output_dir / f"results-{result['hostname']}"
    json_path = base.with_suffix(".json")
    md_path = base.with_suffix(".md")

    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(result), encoding="utf-8")

    print(f"Wrote {json_path}")
    print(f"Wrote {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
