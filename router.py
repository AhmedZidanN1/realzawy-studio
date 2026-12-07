import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable


@dataclass
class ProviderEndpoint:
    name: str
    modality: str          # "llm" | "image" | "video" | "tts" | "music"
    tier: str              # "free" | "local" | "paid"
    priority: int
    url: str
    api_key_env: str
    model: str
    cooldown_until: float = 0.0
    failures: int = 0
    ok_count: int = 0
    last_error: str = ""
    last_ok_at: float = 0.0
    last_fail_at: float = 0.0
    disabled_reason: str = ""  # set when the endpoint cannot answer at all

    def is_available(self) -> bool:
        if self.disabled_reason:
            return False
        if time.time() < self.cooldown_until:
            return False
        if self.tier != "local" and self.api_key_env and not os.getenv(self.api_key_env):
            return False
        # A key that is set is not a provider. If the last real call failed, this
        # endpoint is not available, whatever the environment says.
        if self.last_fail_at and self.last_fail_at > self.last_ok_at:
            return False
        return True

    def state(self) -> str:
        if self.last_ok_at and self.last_ok_at >= self.last_fail_at:
            return "verified"
        if self.last_fail_at:
            return "failed"
        return "unverified"

    def public_state(self) -> dict:
        return {
            "name": self.name,
            "modality": self.modality,
            "tier": self.tier,
            "available": self.is_available(),
            "cooling_down_for": max(0.0, round(self.cooldown_until - time.time(), 1)),
            "failures": self.failures,
            "successes": self.ok_count,
            "state": "disabled" if self.disabled_reason else self.state(),
            "disabled_reason": self.disabled_reason,
            "last_ok_at": self.last_ok_at or None,
            "last_error": self.last_error,
        }


HF_DEAD_REASON = (
    "no inference credits on this account: Hugging Face answers 402 Purchase "
    "pre-paid credits, or 400 model_not_supported, for every model tried"
)


class FreeTierRouter:
    """
    Rotates across free-tier hosted endpoints first, retries on transient errors,
    places failing providers on exponential cooldown, and falls back seamlessly
    to local/procedural synthesis so jobs complete autonomously without error.
    """

    def __init__(self):
        self.endpoints: list[ProviderEndpoint] = [
            # --- LLM Storyboard & Direction (Free Tiers First) ---
            ProviderEndpoint(
                "groq-llama-3.3-70b", "llm", "free", 1,
                "https://api.groq.com/openai/v1/chat/completions", "GROQ_API_KEY",
                "llama-3.3-70b-versatile"
            ),
            ProviderEndpoint(
                "openrouter-llama-free", "llm", "free", 2,
                "https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_API_KEY",
                "meta-llama/llama-3.3-70b-instruct:free"
            ),
            ProviderEndpoint(
                "hf-qwen-72b", "llm", "free", 3,
                "https://router.huggingface.co/hf-inference/models/Qwen/Qwen2.5-72B-Instruct/v1/chat/completions",
                "HF_TOKEN", "Qwen/Qwen2.5-72B-Instruct"
            ,
                disabled_reason=HF_DEAD_REASON),
            ProviderEndpoint(
                "realzawy-local-director", "llm", "local", 99,
                "local://director", "", "rule-director-v2"
            ),

            # --- Image Keyframe Models (Free Tiers First) ---
            ProviderEndpoint(
                "pollinations-flux", "image", "free", 3,
                "https://image.pollinations.ai/prompt/", "", "flux"
            ),
            ProviderEndpoint(
                "openverse-cc0", "image", "free", 4,
                "https://api.openverse.org/v1/images/", "", "cc0-photo-search"
            ),
            ProviderEndpoint(
                "realzawy-title-card", "image", "local", 99,
                "local://title-card", "", "typographic-card-v3"
            ),

            # --- Video Motion Models (Free Tiers First) ---
            ProviderEndpoint(
                "hf-ltx-video", "video", "free", 1,
                "https://router.huggingface.co/hf-inference/models/Lightricks/LTX-Video",
                "HF_TOKEN", "Lightricks/LTX-Video"
            ,
                disabled_reason=HF_DEAD_REASON),
            ProviderEndpoint(
                "hf-wan-2-1-t2v", "video", "free", 2,
                "https://router.huggingface.co/hf-inference/models/Wan-AI/Wan2.1-T2V-1.3B",
                "HF_TOKEN", "Wan-AI/Wan2.1-T2V-1.3B"
            ,
                disabled_reason=HF_DEAD_REASON),
            ProviderEndpoint(
                "realzawy-camera-motion", "video", "local", 99,
                "local://motion-ffmpeg", "", "zoompan-cinema-v2"
            ),

            # --- Voiceover / TTS Models (Free Tiers First) ---
            ProviderEndpoint(
                "edge-neural-tts", "tts", "free", 1,
                "local://edge-tts", "", "en-US-AndrewMultilingualNeural"
            ),
            ProviderEndpoint(
                "hf-kokoro-82m", "tts", "free", 2,
                "https://router.huggingface.co/hf-inference/models/hexgrad/Kokoro-82M",
                "HF_TOKEN", "Kokoro-82M"
            ,
                disabled_reason=HF_DEAD_REASON),
            ProviderEndpoint(
                "realzawy-voice-align", "tts", "local", 99,
                "local://voice-align", "", "wav-sync-v1"
            ),

            # --- Music & Score Models (Free Tiers First) ---
            ProviderEndpoint(
                "hf-musicgen-small", "music", "free", 1,
                "https://router.huggingface.co/hf-inference/models/facebook/musicgen-small",
                "HF_TOKEN", "facebook/musicgen-small"
            ,
                disabled_reason=HF_DEAD_REASON),
            ProviderEndpoint(
                "realzawy-harmonic-synth", "music", "local", 99,
                "local://synth-bed", "", "fm-cinema-pad-v2"
            ),
        ]
        self._rr: dict[str, int] = {}

    def candidates(self, modality: str) -> list[ProviderEndpoint]:
        pool = [e for e in self.endpoints if e.modality == modality and e.is_available()]
        pool.sort(
            key=lambda e: (
                0 if e.tier == "free" else (1 if e.tier == "local" else 2),
                e.priority,
                e.failures,
            )
        )
        free_pool = [e for e in pool if e.tier == "free"]
        non_free = [e for e in pool if e.tier != "free"]
        # Images are not load-balanced across free hosts. The generator is the
        # product; stock photography is only a stand-in for the moment the
        # generator itself refuses. Round-robining here put a random archival
        # photo in every other shot while the generator was perfectly healthy.
        if modality != "image" and len(free_pool) > 1:
            idx = self._rr.get(modality, 0) % len(free_pool)
            self._rr[modality] = idx + 1
            free_pool = free_pool[idx:] + free_pool[:idx]
        return free_pool + non_free

    async def execute_with_failover(
        self,
        modality: str,
        runner: Callable[[ProviderEndpoint], Awaitable[Any]],
        log_fn: Callable[[str, str, dict], Awaitable[None]],
    ) -> tuple[Any, str]:
        last_err: Exception | None = None
        for ep in self.candidates(modality):
            try:
                await log_fn(
                    "route_attempt",
                    f"[{modality.upper()}] Trying {ep.name} ({ep.tier})",
                    {"provider": ep.name, "modality": modality},
                )
                result = await runner(ep)
                ep.failures = max(0, ep.failures - 1)
                ep.ok_count += 1
                ep.last_ok_at = time.time()
                await log_fn(
                    "route_ok",
                    f"[{modality.upper()}] Succeeded with {ep.name}",
                    {"provider": ep.name, "modality": modality},
                )
                return result, ep.name
            except Exception as exc:
                last_err = exc
                ep.failures += 1
                ep.last_fail_at = time.time()
                ep.last_error = str(exc)[:400]
                ep.cooldown_until = time.time() + min(120, 8 * (2 ** min(ep.failures, 4)))
                await log_fn(
                    "route_failover",
                    f"[{modality.upper()}] {ep.name} failed ({str(exc)[:120]}); rotating source",
                    {"provider": ep.name, "modality": modality},
                )
        raise RuntimeError(f"All providers failed for {modality}: {last_err}")

    def snapshot(self) -> list[dict]:
        return [e.public_state() for e in self.endpoints]
