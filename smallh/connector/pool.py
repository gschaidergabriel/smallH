"""
Connector pool implementation for smallH.

Manages multiple providers, models, and keys with failover, race, and all modes.
"""

from __future__ import annotations

import dataclasses
import json
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .keys import Key, KeyPool
from .providers import ADAPTERS, ProviderError, Request, Reply


@dataclass(frozen=True)
class ModelSpec:
    """A specific model configuration within a provider."""
    provider: str
    kind: str
    base_url: str
    model_id: str
    tags: list[str]
    weight: float
    max_concurrency: int
    params: dict[str, Any]
    key_pool: KeyPool
    cmd: list[str] | None = None
    stdin: bool = False


@dataclass(frozen=True)
class Attempt:
    """Record of a single attempt to complete a request."""
    model: str
    provider: str
    key_fingerprint: str
    status: int
    kind: str
    seconds: float
    body: str = ""  # scrubbed error body / note, so Caps.learn and diagnostics can see why an attempt failed


@dataclass
class Result:
    """Result of a completion request."""
    reply: Reply | None
    model: str
    provider: str
    key_fingerprint: str
    attempts: list[Attempt]
    all_replies: list[Reply] = field(default_factory=list)


class AllFailed(Exception):
    """Raised when all attempts fail."""
    def __init__(self, attempts: list[Attempt]) -> None:
        self.attempts = attempts
        msg_lines = ["All attempts failed:"]
        for a in attempts:
            msg_lines.append(f"  {a.provider}/{a.model} key={a.key_fingerprint} status={a.status} kind={a.kind} time={a.seconds:.3f}s")
        super().__init__("\n".join(msg_lines))


def _default_transport(request: Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
    """Default transport using urllib."""
    req = urllib.request.Request(
        url=request.url,
        method=request.method,
        headers=request.headers,
        data=request.body,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            headers = dict(resp.headers)
            body = resp.read()
            return status, headers, body
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, {}, str(e).encode()


_SECRET = re.compile(r"(nvapi-[A-Za-z0-9_-]+|gsk_[A-Za-z0-9]+|sk-[A-Za-z0-9_-]{16,}|Bearer\s+\S+)")


def _scrub(text: str, limit: int = 600) -> str:
    """Remove key-like strings from a provider error body and cut it to ``limit`` characters."""
    return _SECRET.sub("[removed]", text)[:limit]


def _net_kind(exc: BaseException) -> str:
    """Tell timeouts and DNS failures apart from other network errors (they need different failover handling)."""
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(reason, socket.gaierror):
        return "dns"
    return "network"


class Connector:
    """Main connector managing providers, models, and keys."""

    def __init__(
        self,
        config: dict[str, Any],
        environ: Optional[dict[str, str]] = None,
        transport: Optional[Callable[[Request, float], tuple[int, dict[str, str], bytes]]] = None,
        clock: Optional[Callable[[], float]] = None,
        sleep: Optional[Callable[[float], None]] = None,
    ) -> None:
        self._config = config
        self._environ = environ
        self._transport = transport or _default_transport
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._lock = threading.RLock()

        defaults = config.get("defaults", {})
        self._default_mode = defaults.get("mode", "failover")
        self._default_timeout = defaults.get("timeout", 60.0)
        self._default_race_n = defaults.get("race_n", 0)
        self._default_wait_for_key_s = defaults.get("wait_for_key_s", 0.0)
        self._default_total_timeout = defaults.get("total_timeout", 0)  # seconds for one failover call; 0 = unlimited

        self._providers: list[dict[str, Any]] = []
        self._model_specs: list[ModelSpec] = []

        for p_conf in config.get("providers", []):
            provider_name = p_conf["name"]
            kind = p_conf["kind"]
            base_url = p_conf.get("base_url", "")
            key_spec = p_conf.get("keys", {})
            key_pool = KeyPool.from_spec(provider_name, key_spec, environ=self._environ, clock=self._clock)

            for m_conf in p_conf.get("models", []):
                model_id = m_conf["id"]
                tags = m_conf.get("tags", [])
                weight = m_conf.get("weight", 1.0)
                max_concurrency = m_conf.get("max_concurrency", 0)
                params = m_conf.get("params", {})

                spec = ModelSpec(
                    provider=provider_name,
                    kind=kind,
                    base_url=base_url,
                    model_id=model_id,
                    tags=tags,
                    weight=weight,
                    max_concurrency=max_concurrency,
                    params=params,
                    key_pool=key_pool,
                    cmd=p_conf.get("cmd") if kind == "command" else None,
                    stdin=p_conf.get("stdin", False) if kind == "command" else False,
                )
                self._model_specs.append(spec)

            self._providers.append({
                "name": provider_name,
                "kind": kind,
                "base_url": base_url,
                "key_pool": key_pool,
                "cmd": p_conf.get("cmd") if kind == "command" else None,
                "stdin": p_conf.get("stdin", False) if kind == "command" else False,
            })

    @classmethod
    def from_file(cls, path: str, **kwargs: Any) -> Connector:
        """Create Connector from a JSON config file."""
        with open(path, "r", encoding="utf-8") as f:
            config = json.load(f)
        return cls(config, **kwargs)

    def candidates(self, model: Optional[str] = None, tags: Optional[list[str]] = None) -> list[ModelSpec]:
        """Return matching ModelSpecs ordered by weight desc then config order."""
        with self._lock:
            result = []
            for spec in self._model_specs:
                if model is not None:
                    if model != spec.model_id and model != f"{spec.provider}/{spec.model_id}":
                        continue
                if tags is not None:
                    if not all(t in spec.tags for t in tags):
                        continue
                result.append(spec)
            # Sort by weight desc, then by original order (stable sort preserves config order for equal weights)
            result.sort(key=lambda s: -s.weight)
            return result

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        model: Optional[str] = None,
        tags: Optional[list[str]] = None,
        mode: Optional[str] = None,
        timeout: Optional[float] = None,
        params: Optional[dict[str, Any]] = None,
    ) -> Result:
        """Complete a chat request using the specified mode."""
        mode = mode or self._default_mode
        timeout = timeout or self._default_timeout
        wait_for_key_s = self._default_wait_for_key_s
        race_n = self._default_race_n

        candidates = self.candidates(model=model, tags=tags)
        if not candidates:
            raise AllFailed([])

        merged_params = {}
        for spec in candidates:
            merged_params.update(spec.params)
        if params:
            merged_params.update(params)

        if mode == "failover":
            return self._complete_failover(candidates, messages, merged_params, timeout, wait_for_key_s)
        elif mode == "race":
            return self._complete_race(candidates, messages, merged_params, timeout, race_n)
        elif mode == "all":
            return self._complete_all(candidates, messages, merged_params, timeout)
        else:
            raise ValueError(f"Unknown mode: {mode}")

    def _complete_failover(
        self,
        candidates: list[ModelSpec],
        messages: list[dict[str, Any]],
        params: dict[str, Any],
        timeout: float,
        wait_for_key_s: float,
    ) -> Result:
        all_attempts: list[Attempt] = []
        budget_end = self._clock() + self._default_total_timeout if self._default_total_timeout > 0 else 0.0

        for spec in candidates:
            # For command kind, no key needed
            if spec.kind == "command":
                reply, attempt = self._try_command(spec, messages, params, timeout)
                all_attempts.append(attempt)
                if reply is not None:
                    return Result(
                        reply=reply,
                        model=spec.model_id,
                        provider=spec.provider,
                        key_fingerprint="",
                        attempts=all_attempts,
                    )
                continue

            # For HTTP kinds, try keys from the pool
            key_pool = spec.key_pool
            deadline = self._clock() + wait_for_key_s if wait_for_key_s > 0 else 0

            while True:
                if budget_end and self._clock() >= budget_end:
                    raise AllFailed(all_attempts)  # total budget spent: stop burning timeouts on more keys/models
                key = key_pool.acquire()
                if key is None:
                    if wait_for_key_s > 0 and self._clock() < deadline:
                        wait = key_pool.wait_time()
                        if wait == float("inf"):
                            break
                        wait = min(wait, deadline - self._clock())
                        if wait > 0:
                            self._sleep(wait)
                        continue
                    break  # No key available

                try_timeout = max(0.5, min(timeout, budget_end - self._clock())) if budget_end else timeout
                reply, attempt = self._try_key(spec, key, messages, params, try_timeout)
                all_attempts.append(attempt)

                if reply is not None:
                    return Result(
                        reply=reply,
                        model=spec.model_id,
                        provider=spec.provider,
                        key_fingerprint=key.fingerprint,
                        attempts=all_attempts,
                    )

                # Check if we should try next key or next model
                if attempt.kind in ("rate_limit", "server", "network"):
                    continue  # Try next key
                elif attempt.kind == "auth":
                    continue  # Key is dead, try next key
                elif attempt.kind in ("client", "empty", "timeout", "dns"):
                    break  # these will not be fixed by another key -> next model
                else:
                    continue

        raise AllFailed(all_attempts)

    def _complete_race(
        self,
        candidates: list[ModelSpec],
        messages: list[dict[str, Any]],
        params: dict[str, Any],
        timeout: float,
        race_n: int,
    ) -> Result:
        # Limit candidates if race_n > 0
        if race_n > 0:
            candidates = candidates[:race_n]

        all_attempts: list[Attempt] = []
        attempts_lock = threading.Lock()
        result_container: dict[str, Any] = {"reply": None, "spec": None, "key": None}
        done_event = threading.Event()

        def worker(spec: ModelSpec) -> None:
            if done_event.is_set():
                return

            if spec.kind == "command":
                reply, attempt = self._try_command(spec, messages, params, timeout)
                with attempts_lock:
                    all_attempts.append(attempt)
                if reply is not None and not done_event.is_set():
                    done_event.set()
                    result_container["reply"] = reply
                    result_container["spec"] = spec
                    result_container["key"] = None
                return

            key_pool = spec.key_pool
            key = key_pool.acquire()
            if key is None:
                return

            reply, attempt = self._try_key(spec, key, messages, params, timeout)
            with attempts_lock:
                all_attempts.append(attempt)

            if reply is not None and not done_event.is_set():
                done_event.set()
                result_container["reply"] = reply
                result_container["spec"] = spec
                result_container["key"] = key

        # No `with`: its exit would wait for the slow losers and defeat the race.
        executor = ThreadPoolExecutor(max_workers=len(candidates))
        try:
            futures = {executor.submit(worker, spec): spec for spec in candidates}
            for f in as_completed(futures):
                f.result()  # propagate exceptions
                if done_event.is_set():
                    break
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        if result_container["reply"] is not None:
            spec = result_container["spec"]
            key = result_container["key"]
            return Result(
                reply=result_container["reply"],
                model=spec.model_id,
                provider=spec.provider,
                key_fingerprint=key.fingerprint if key else "",
                attempts=list(all_attempts),
            )

        raise AllFailed(list(all_attempts))

    def _complete_all(
        self,
        candidates: list[ModelSpec],
        messages: list[dict[str, Any]],
        params: dict[str, Any],
        timeout: float,
    ) -> Result:
        all_attempts: list[Attempt] = []
        all_replies: list[tuple[ModelSpec, Reply]] = []  # Track (spec, reply) pairs
        attempts_lock = threading.Lock()
        replies_lock = threading.Lock()

        def worker(spec: ModelSpec) -> None:
            if spec.kind == "command":
                reply, attempt = self._try_command(spec, messages, params, timeout)
                with attempts_lock:
                    all_attempts.append(attempt)
                if reply is not None:
                    with replies_lock:
                        all_replies.append((spec, reply))
                return

            key_pool = spec.key_pool
            key = key_pool.acquire()
            if key is None:
                return

            reply, attempt = self._try_key(spec, key, messages, params, timeout)
            with attempts_lock:
                all_attempts.append(attempt)

            if reply is not None:
                with replies_lock:
                    all_replies.append((spec, reply))

        with ThreadPoolExecutor(max_workers=len(candidates)) as executor:
            futures = [executor.submit(worker, spec) for spec in candidates]
            for f in as_completed(futures):
                f.result()

        if not all_replies:
            raise AllFailed(all_attempts)

        # Return first success as primary reply (by candidate order)
        # Find the first spec in candidate order that has a reply
        first_spec = None
        first_reply = None
        first_key_fp = ""
        for spec in candidates:
            for s, r in all_replies:
                if s is spec:
                    first_spec = spec
                    first_reply = r
                    if spec.kind != "command":
                        # Get a key fingerprint from the pool (without consuming)
                        with spec.key_pool._lock:
                            for ks in spec.key_pool._keys:
                                if ks.in_flight > 0 or ks.ok > 0:
                                    first_key_fp = ks.key.fingerprint
                                    break
                    break
            if first_spec is not None:
                break

        # Fallback (shouldn't happen)
        if first_reply is None:
            first_spec, first_reply = all_replies[0]

        return Result(
            reply=first_reply,
            model=first_spec.model_id,
            provider=first_spec.provider,
            key_fingerprint=first_key_fp,
            attempts=all_attempts,
            all_replies=[r for _, r in all_replies],
        )

    def _try_key(
        self,
        spec: ModelSpec,
        key: Key,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
        timeout: float,
    ) -> tuple[Reply | None, Attempt]:
        adapter = ADAPTERS.get(spec.kind)
        if adapter is None:
            raise ValueError(f"Unknown provider kind: {spec.kind}")

        start = self._clock()
        request = adapter.build(spec.base_url, spec.model_id, messages, params, key.secret())
        try:
            status, headers, body = self._transport(request, timeout)
        except Exception as e:
            elapsed = self._clock() - start
            spec.key_pool.release(key, 0)
            return None, Attempt(
                model=spec.model_id,
                provider=spec.provider,
                key_fingerprint=key.fingerprint,
                status=0,
                kind=_net_kind(e),
                seconds=elapsed,
                body=_scrub(repr(e)),
            )

        elapsed = self._clock() - start

        if 200 <= status < 300:
            try:
                reply = adapter.parse(status, headers, body)
                spec.key_pool.release(key, status)
                if not reply.text.strip():  # an empty answer is not a success (e.g. reasoning-only reply)
                    return None, Attempt(model=spec.model_id, provider=spec.provider, key_fingerprint=key.fingerprint,
                                         status=status, kind="empty", seconds=elapsed,
                                         body=f"empty reply text, finish={reply.finish_reason}")
                return reply, Attempt(
                    model=spec.model_id,
                    provider=spec.provider,
                    key_fingerprint=key.fingerprint,
                    status=status,
                    kind="success",
                    seconds=elapsed,
                )
            except ProviderError as e:
                spec.key_pool.release(key, status, e.retry_after)
                return None, Attempt(
                    model=spec.model_id,
                    provider=spec.provider,
                    key_fingerprint=key.fingerprint,
                    status=status,
                    kind=e.kind,
                    seconds=elapsed,
                )
        else:
            # Classify error
            err = None
            try:
                from .providers import classify
                err = classify(status, headers, body)
            except Exception:
                pass

            kind = err.kind if err else "client"
            retry_after = err.retry_after if err else None
            spec.key_pool.release(key, status, retry_after)
            return None, Attempt(
                model=spec.model_id,
                provider=spec.provider,
                key_fingerprint=key.fingerprint,
                status=status,
                kind=kind,
                seconds=elapsed,
                body=_scrub(body.decode("utf-8", "replace")),
            )

    def _try_command(
        self,
        spec: ModelSpec,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
        timeout: float,
    ) -> tuple[Reply | None, Attempt]:
        if not spec.cmd:
            raise ValueError("Command provider has no cmd")

        # Use last user message as prompt, or join all
        prompt_parts = [m.get("content", "") for m in messages if m.get("role") != "system"]
        prompt = "\n".join(prompt_parts)

        start = self._clock()
        try:
            if spec.stdin:
                proc = subprocess.run(
                    spec.cmd,
                    input=prompt.encode(),
                    capture_output=True,
                    timeout=timeout,
                )
            else:
                proc = subprocess.run(
                    spec.cmd + [prompt],
                    capture_output=True,
                    timeout=timeout,
                )
        except subprocess.TimeoutExpired:
            elapsed = self._clock() - start
            return None, Attempt(
                model=spec.model_id,
                provider=spec.provider,
                key_fingerprint="",
                status=0,
                kind="server",
                seconds=elapsed,
            )
        except Exception as e:
            elapsed = self._clock() - start
            return None, Attempt(
                model=spec.model_id,
                provider=spec.provider,
                key_fingerprint="",
                status=0,
                kind="network",
                seconds=elapsed,
            )

        elapsed = self._clock() - start

        if proc.returncode != 0:
            return None, Attempt(
                model=spec.model_id,
                provider=spec.provider,
                key_fingerprint="",
                status=proc.returncode,
                kind="server",
                seconds=elapsed,
            )

        stdout = proc.stdout.decode("utf-8").strip()
        if not stdout:
            return None, Attempt(
                model=spec.model_id,
                provider=spec.provider,
                key_fingerprint="",
                status=0,
                kind="server",
                seconds=elapsed,
            )

        return Reply(
            text=stdout,
            model=spec.model_id,
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            finish_reason="stop",
            status=0,
        ), Attempt(
            model=spec.model_id,
            provider=spec.provider,
            key_fingerprint="",
            status=0,
            kind="success",
            seconds=elapsed,
        )

    def complete_full(self, messages: list[dict[str, Any]], *, max_continuations: int = 2, **kwargs: Any) -> Result:
        """complete(), but continue a reply cut off by the token limit (finish_reason 'length') on the same model."""
        res = self.complete(messages, **kwargs)
        text = res.reply.text if res.reply else ""
        n = 0
        while res.reply is not None and res.reply.finish_reason == "length" and n < max_continuations:
            n += 1
            cont = list(messages) + [{"role": "assistant", "content": text}, {"role": "user", "content":
                   "Your answer was cut off. Continue exactly where you stopped, repeat nothing, output only the continuation."}]
            nxt = self.complete(cont, **{**kwargs, "model": res.model})
            res.attempts.extend(nxt.attempts)
            if nxt.reply is None:
                break
            text += nxt.reply.text
            res = dataclasses.replace(nxt, attempts=res.attempts)
        if res.reply is not None:
            res.reply = dataclasses.replace(res.reply, text=text)
        return res

    def ask(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        **kwargs: Any,
    ) -> str:
        """Convenience method for simple prompts."""
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        result = self.complete(messages, **kwargs)
        if result.reply is None:
            raise AllFailed(result.attempts)
        return result.reply.text

    def models(self) -> list[dict[str, Any]]:
        """Return list of all models with their metadata."""
        with self._lock:
            result = []
            for spec in self._model_specs:
                result.append({
                    "provider": spec.provider,
                    "model_id": spec.model_id,
                    "kind": spec.kind,
                    "tags": spec.tags,
                    "weight": spec.weight,
                    "max_concurrency": spec.max_concurrency,
                })
            return result

    def status(self) -> dict[str, Any]:
        """Return status of all providers, keys, and models (no secrets)."""
        with self._lock:
            providers_status = []
            for p in self._providers:
                key_pool = p["key_pool"]
                providers_status.append({
                    "name": p["name"],
                    "kind": p["kind"],
                    "base_url": p["base_url"],
                    "keys": key_pool.status(),
                    "missing": list(key_pool.missing),
                })
            return {
                "providers": providers_status,
            }

    def __repr__(self) -> str:
        with self._lock:
            model_count = len(self._model_specs)
            provider_count = len(self._providers)
            return f"Connector(providers={provider_count}, models={model_count})"
