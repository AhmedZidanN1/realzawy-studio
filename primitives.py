import os
import re
import sys
import time
import json
import math
import wave
import shutil
import asyncio
import base64
import hashlib
from pathlib import Path
from urllib.parse import quote
import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont


_POLLINATIONS_LOCK: asyncio.Lock | None = None
_POLLINATIONS_LAST_CALL = 0.0


def _pollinations_lock() -> asyncio.Lock:
    global _POLLINATIONS_LOCK
    if _POLLINATIONS_LOCK is None:
        _POLLINATIONS_LOCK = asyncio.Lock()
    return _POLLINATIONS_LOCK


def stable_seed(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)


def http_error(response, what: str) -> RuntimeError:
    """An error that carries what the provider actually said. A status code on
    its own is why three endpoints looked healthy for four hours."""
    try:
        body = response.text[:400]
    except Exception:
        body = "<no body>"
    return RuntimeError(f"{what} {response.status_code}: {body}")


def snap_dims_32(width: int, height: int) -> tuple[int, int]:
    return max(256, (width // 32) * 32), max(256, (height // 32) * 32)


def snap_frames_8n1(seconds: float, fps: int = 24) -> int:
    raw = max(9, int(round(seconds * fps)))
    n = max(1, round((raw - 1) / 8))
    return 8 * n + 1


async def run_cmd(cmd: list[str], cwd: str | None = None) -> tuple[str, str]:
    # Keep the encoder inside a small instance's memory budget. x264 sizes its
    # frame buffers from the thread count and lookahead, so on a container that
    # reports many host cores a plain 1080p encode can take several hundred MB
    # and get the instance killed mid-render. One thread, no lookahead.
    if cmd and cmd[0] == "ffmpeg":
        cleaned: list[str] = []
        skip = 0
        for token in cmd:
            if skip:
                skip -= 1
                continue
            if token in ("-threads", "-x264-params", "-filter_threads"):
                skip = 1
                continue
            cleaned.append(token)
        cmd = cleaned
        extra = ["-threads", "1"]
        if "libx264" in cmd:
            extra += [
                "-x264-params",
                "threads=1:sync-lookahead=0:rc-lookahead=0:bframes=0:ref=1",
            ]
        cmd = cmd[:-1] + extra + cmd[-1:]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command error ({' '.join(cmd[:3])}): {err.decode(errors='ignore')[-350:]}"
        )
    return out.decode(errors="ignore"), err.decode(errors="ignore")


async def probe_media(path: str) -> dict:
    out, _ = await run_cmd(
        [
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_format", "-show_streams", path,
        ]
    )
    return json.loads(out)


# ---------------------------------------------------------------- image helpers

_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def _load_font(size: int):
    for path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _cover_crop(img, width: int, height: int, out_path: str) -> str:
    """Resize + centre-crop to the exact frame, so every keyframe matches the timeline."""
    if img.size != (width, height):
        src_ratio = img.width / max(1, img.height)
        tgt_ratio = width / max(1, height)
        if src_ratio > tgt_ratio:
            new_h = height
            new_w = int(round(height * src_ratio))
        else:
            new_w = width
            new_h = int(round(width / max(0.01, src_ratio)))
        img = img.resize((max(width, new_w), max(height, new_h)), Image.LANCZOS)
        left = (img.width - width) // 2
        top = (img.height - height) // 2
        img = img.crop((left, top, left + width, top + height))
    img.save(out_path, "PNG")
    return out_path


def _strip_bottom_band(img, fraction: float = 0.09):
    """Free image hosts stamp a small logo into the bottom band. Cropping it off
    before the frame is normalised keeps the delivered reel clean."""
    cut = int(img.height * fraction)
    if cut <= 0 or img.height - cut < 64:
        return img
    return img.crop((0, 0, img.width, img.height - cut))


_STOPWORDS = {
    "with", "through", "that", "this", "from", "into", "over", "very", "then",
    "cinematic", "film", "still", "shot", "scene", "style", "ultra", "clean",
    "frame", "lens", "lighting", "light", "depth", "field", "camera", "video",
    "wide", "angle", "close", "detail", "slow", "fast", "mood", "aesthetic",
}


def _keywords(prompt: str, limit: int = 6):
    words = [w.strip(",.!?;:") for w in re.split(r"[,\s]+", prompt.lower())]
    out = []
    for w in words:
        if len(w) < 4 or w in _STOPWORDS or w.isdigit():
            continue
        if w not in out:
            out.append(w)
    return out[:limit]


def _title_card(prompt: str, out_path: str, width: int, height: int) -> str:
    """Last-resort frame. A refusal should still look designed: textured card,
    typographic title, film grain and vignette. Never a flat gradient."""
    seed = stable_seed(prompt)
    rng = np.random.default_rng(seed)
    base = Image.new("RGB", (width, height), (10, 12, 18))
    draw = ImageDraw.Draw(base)

    warm = ((seed >> 3) % 40 + 190, (seed >> 9) % 40 + 110, (seed >> 15) % 60 + 60)
    cool = ((seed >> 6) % 40 + 20, (seed >> 12) % 40 + 30, (seed >> 18) % 60 + 90)
    for i in range(0, width + height, 4):
        t = i / max(1, width + height)
        col = (
            int(warm[0] * (1 - t) + cool[0] * t),
            int(warm[1] * (1 - t) + cool[1] * t),
            int(warm[2] * (1 - t) + cool[2] * t),
        )
        draw.line([(i, 0), (i - height, height)], fill=col, width=4)
    base = base.filter(ImageFilter.GaussianBlur(radius=max(6, width // 60)))
    arr = np.asarray(base, dtype=np.float32) * 0.22
    base = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))

    glow = Image.new("RGB", (width, height), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    cy = int(height * 0.62)
    gd.ellipse((-width // 2, cy - height // 6, width + width // 2, cy + height // 6), fill=warm)
    glow = glow.filter(ImageFilter.GaussianBlur(radius=max(28, height // 14)))
    base = Image.blend(base, glow, 0.30)

    draw = ImageDraw.Draw(base)
    title = " ".join(_keywords(prompt, 5)) or prompt.strip()[:40] or "Untitled"
    title = title.upper()
    size = max(28, int(width * 0.085))
    font = _load_font(size)
    small = _load_font(max(14, int(width * 0.026)))

    def wrap(text, fnt, max_w):
        words, lines, cur = text.split(), [], ""
        for w in words:
            trial = f"{cur} {w}".strip()
            if draw.textlength(trial, font=fnt) <= max_w:
                cur = trial
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        return lines

    lines = wrap(title, font, int(width * 0.82))[:4]
    line_h = int(size * 1.18)
    block_h = line_h * len(lines)
    y = int(height * 0.5 - block_h / 2)
    for line in lines:
        w = draw.textlength(line, font=font)
        x = int((width - w) / 2)
        draw.text((x + 2, y + 3), line, font=font, fill=(0, 0, 0))
        draw.text((x, y), line, font=font, fill=(246, 243, 238))
        y += line_h

    rule_y = int(height * 0.5 - block_h / 2 - size * 0.55)
    draw.line([(int(width * 0.2), rule_y), (int(width * 0.8), rule_y)], fill=(240, 236, 230), width=2)
    word = "REALZAWY"
    ww = draw.textlength(word, font=small)
    draw.text(((width - ww) / 2, rule_y - size * 0.9), word, font=small, fill=(235, 230, 222))

    noise = rng.normal(0, 9, (height, width, 1)).repeat(3, axis=2)
    base = Image.fromarray(np.clip(np.asarray(base, dtype=np.float32) + noise, 0, 255).astype(np.uint8))
    mask = Image.new("L", (width, height), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse((-width * 0.2, -height * 0.2, width * 1.2, height * 1.2), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(radius=max(30, width // 9)))
    base = Image.composite(base, Image.new("RGB", (width, height), (5, 6, 10)), mask)

    base.save(out_path, "PNG")
    return out_path


_ARABIC_RANGES = (
    ("\u0600", "\u06ff"),
    ("\u0750", "\u077f"),
    ("\u08a0", "\u08ff"),
    ("\ufb50", "\ufdff"),
    ("\ufe70", "\ufeff"),
)


def has_arabic(text: str) -> bool:
    return any(lo <= ch <= hi for ch in text for lo, hi in _ARABIC_RANGES)


def strip_arabic(text: str) -> str:
    out = "".join(" " if any(lo <= ch <= hi for lo, hi in _ARABIC_RANGES) else ch for ch in text)
    return " ".join(out.split())


async def translate_to_english(text: str) -> str:
    """The image models are trained on English. Arabic subject text leaves them
    with nothing but the English style tail, so they invent a picture. Translate
    the subject first; two keyless endpoints, and an empty string if both fail."""
    text = (text or "").strip()
    if not text or not has_arabic(text):
        return text
    headers = {"user-agent": "Mozilla/5.0 (realzawy-studio)"}
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            r = await client.get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": "auto", "tl": "en", "dt": "t", "q": text},
                headers=headers,
            )
            if r.status_code >= 400:
                raise http_error(r, ep.name)
            data = r.json()
            out = "".join(seg[0] for seg in (data[0] or []) if seg and seg[0])
            if out.strip() and not has_arabic(out):
                return out.strip()
    except Exception:
        pass
    try:
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
            prompt = "Translate this Arabic description into English. Reply with the English translation only: " + text
            r = await client.get(f"https://text.pollinations.ai/{quote(prompt)}", headers=headers)
            if r.status_code >= 400:
                raise http_error(r, ep.name)
            out = r.text.strip().split("\n")[0].strip()
            if out and not has_arabic(out):
                return out[:400]
    except Exception:
        pass
    return ""


def english_visual_prompt(prompt: str) -> str:
    """Whatever happens, the image model never sees Arabic."""
    if not has_arabic(prompt):
        return prompt
    cleaned = strip_arabic(prompt)
    letters = sum(1 for ch in cleaned if ch.isalpha())
    if letters < 6:
        return "cinematic scene, atmospheric light, " + cleaned
    return cleaned


async def _openverse_image(prompt: str, out_path: str, width: int, height: int, seed: int) -> str:
    """Real photography, keyless, licence-safe (CC0 / public domain only)."""
    kw = _keywords(prompt, 5) or ["abstract", "light"]
    headers = {"accept": "application/json", "user-agent": "realzawy-studio/1.0"}
    # Narrow the query until something real comes back: five keywords is precise
    # but often empty, one keyword is broad but always lands somewhere.
    ladder = [" ".join(kw[:n]) for n in (5, 3, 2, 1) if n <= len(kw)] or [" ".join(kw)]
    async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
        results = []
        for query in ladder:
            r = await client.get(
                "https://api.openverse.org/v1/images/",
                params={"q": query, "license": "cc0,pdm", "page_size": 20},
                headers=headers,
            )
            if r.status_code >= 400:
                raise http_error(r, ep.name)
            results = [x for x in r.json().get("results", []) if x.get("url")]
            if results:
                break
        if not results:
            raise ValueError(f"openverse had no cc0/pdm photo for {ladder[0]!r}")
        def _relevance(item):
            hay = " ".join(str(item.get(k) or "") for k in ("title", "description")).lower()
            for t in item.get("tags") or []:
                hay += " " + str(t.get("name") if isinstance(t, dict) else t).lower()
            return sum(1 for w in kw if w in hay)

        scored = [(_relevance(x), x) for x in results]
        best = max(s for s, _ in scored)
        if best <= 0:
            # Nothing on Openverse actually matches the subject. An unrelated
            # archival photo reads as a mistake in the finished reel, so hand
            # the shot on rather than shipping someone else's picture.
            raise ValueError(f"openverse results did not match {kw!r}")
        good = [x for s, x in scored if s == best]
        good.sort(key=lambda x: -int(x.get("width") or 0))
        pick = good[seed % max(1, min(6, len(good)))]
        img_r = await client.get(pick["url"], headers={"user-agent": "realzawy-studio/1.0"})
        img_r.raise_for_status()
        if len(img_r.content) < 4096:
            raise ValueError("openverse image too small")
        Path(out_path).write_bytes(img_r.content)
    img = Image.open(out_path).convert("RGB")
    return _cover_crop(img, width, height, out_path)


async def generate_image_asset(
    ep, prompt: str, out_path: str, width: int, height: int
) -> str:
    w, h = snap_dims_32(width, height)
    prompt = english_visual_prompt(prompt)
    if ep.name == "pollinations-flux":
        seed = stable_seed(prompt) % 999999
        url = f"{ep.url}{quote(prompt)}?width={w}&height={h}&nologo=true&seed={seed}&model=flux"
        last = None
        global _POLLINATIONS_LAST_CALL
        for attempt in range(5):
            try:
                # Free tier allows one image every 45 seconds per IP. Anything
                # faster comes back 402 and the shot drops to the procedural
                # fallback, so the gap has to be wider than the window.
                async with _pollinations_lock():
                    wait_for = 48.0 - (time.time() - _POLLINATIONS_LAST_CALL)
                    if wait_for > 0:
                        await asyncio.sleep(wait_for)
                    async with httpx.AsyncClient(timeout=90.0, follow_redirects=True) as client:
                        r = await client.get(url)
                        _POLLINATIONS_LAST_CALL = time.time()
                    if r.status_code >= 400:
                        raise http_error(r, ep.name)
                ctype = r.headers.get("content-type", "")
                if not ctype.startswith("image/") or len(r.content) < 2048:
                    raise ValueError("Invalid image response from pollinations")
                Path(out_path).write_bytes(r.content)
                img = Image.open(out_path).convert("RGB")
                img = _strip_bottom_band(img)
                return _cover_crop(img, width, height, out_path)
            except Exception as exc:  # retry the same free host before failover
                last = exc
                _POLLINATIONS_LAST_CALL = time.time()
                # A 402 tells us exactly how long the window has left.
                retry_after = 52.0
                try:
                    body = exc.response.text  # type: ignore[attr-defined]
                    m = re.search(r"[Rr]etry after (\d+)s", body)
                    if m:
                        retry_after = float(m.group(1)) + 5.0
                except Exception:
                    pass
                await asyncio.sleep(retry_after)
        raise RuntimeError(f"pollinations failed after retries: {last}")

    if ep.name == "openverse-cc0":
        return await _openverse_image(prompt, out_path, width, height, stable_seed(prompt))

    if ep.url.startswith("https://"):
        token = os.getenv(ep.api_key_env, "")
        if not token:
            raise ValueError(f"Missing {ep.api_key_env}")
        headers = {"Authorization": f"Bearer {token}"}
        if ep.name.startswith("hf-"):
            # Hugging Face serves images through Inference Providers now, not
            # the retired /hf-inference/models path, and answers with JSON
            # holding base64 (or a URL) rather than raw bytes.
            headers = {"Authorization": f"Bearer {token}", "Accept": "image/png"}
            body = {"inputs": prompt, "parameters": {"width": int(width), "height": int(height)}}
            last = None
            for attempt in range(6):
                async with httpx.AsyncClient(timeout=150.0) as client:
                    r = await client.post(ep.url, headers=headers, json=body)
                if r.status_code in (503, 429) and attempt < 5:
                    last = RuntimeError(f"{r.status_code} while loading")
                    await asyncio.sleep(min(25.0, 8.0 + attempt * 4))
                    continue
                if r.status_code >= 400:
                    raise http_error(r, ep.name)
                ctype = r.headers.get("content-type", "")
                if ctype.startswith("image/"):
                    raw = r.content
                else:
                    data = r.json()
                    item = (data.get("data") or [{}])[0]
                    if item.get("b64_json"):
                        raw = base64.b64decode(item["b64_json"])
                    elif item.get("url"):
                        async with httpx.AsyncClient(timeout=120.0) as client:
                            got = await client.get(item["url"])
                        got.raise_for_status()
                        raw = got.content
                    else:
                        raise ValueError(f"unexpected image payload: {str(data)[:120]}")
                if len(raw) < 2048:
                    raise ValueError("Empty image payload")
                Path(out_path).write_bytes(raw)
                break
            else:
                raise RuntimeError(f"{ep.name} unavailable: {last}")
            img = Image.open(out_path).convert("RGB")
            img = _cover_crop(img, width, height, out_path)
            return out_path

        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(ep.url, headers=headers, json={"inputs": prompt})
            if r.status_code >= 400:
                raise http_error(r, ep.name)
            if len(r.content) < 2048:
                raise ValueError("Empty image payload")
            Path(out_path).write_bytes(r.content)
        img = Image.open(out_path).convert("RGB").resize((width, height), Image.LANCZOS)
        img.save(out_path, "PNG")
        return out_path

    # Last resort: a designed typographic card, so a provider refusal still reads
    # as an intentional frame instead of a blank gradient.
    return _title_card(prompt, out_path, width, height)


async def generate_video_clip(
    ep,
    prompt: str,
    keyframe_path: str,
    out_path: str,
    duration: float,
    width: int,
    height: int,
    fps: int = 30,
    motion_style: str = "push_in",
) -> str:
    w, h = snap_dims_32(width, height)
    if ep.url.startswith("https://"):
        token = os.getenv(ep.api_key_env, "")
        if not token:
            raise ValueError(f"Missing {ep.api_key_env}")
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=180.0) as client:
            r = await client.post(
                ep.url,
                headers=headers,
                json={
                    "inputs": prompt,
                    "parameters": {
                        "num_frames": snap_frames_8n1(min(duration, 4.0), fps),
                        "width": w,
                        "height": h,
                    },
                },
            )
            if r.status_code >= 400:
                raise http_error(r, ep.name)
            ctype = r.headers.get("content-type", "")
            if ctype.startswith("video/") or len(r.content) > 12000:
                raw_mp4 = out_path + ".raw.mp4"
                Path(raw_mp4).write_bytes(r.content)
                await run_cmd(
                    [
                        "ffmpeg", "-y", "-i", raw_mp4, "-t", f"{duration:.3f}",
                        "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps={fps},format=yuv420p",
                        "-c:v", "libx264", "-crf", "18", "-preset", "fast",
                        "-threads", "2", "-x264-params", "threads=2", out_path,
                    ]
                )
                return out_path
        raise ValueError("Remote video provider did not return video bytes")

    total_frames = max(1, int(round(duration * fps)))
    if motion_style == "pull_out":
        zoom_expr = "if(lte(zoom,1.0),1.16,max(1.001,zoom-0.0014))"
        x_expr = "iw/2-(iw/zoom/2)"
    elif motion_style == "pan_right":
        zoom_expr = "1.12"
        x_expr = "iw/2-(iw/zoom/2)+on*0.32"
    else:
        zoom_expr = "min(zoom+0.0014,1.16)"
        x_expr = "iw/2-(iw/zoom/2)"

    vf = (
        f"scale={width*2}:{height*2}:force_original_aspect_ratio=increase,crop={width*2}:{height*2},"
        f"zoompan=z='{zoom_expr}':x='{x_expr}':y='ih/2-(ih/zoom/2)':d={total_frames}:s={width}x{height}:fps={fps},"
        f"format=yuv420p"
    )
    await run_cmd(
        [
            "ffmpeg", "-y", "-loop", "1", "-i", keyframe_path,
            "-t", f"{duration:.3f}", "-vf", vf,
            "-c:v", "libx264", "-crf", "18", "-preset", "fast",
            "-threads", "2", "-x264-params", "threads=2", out_path,
        ]
    )
    return out_path


async def generate_tts_audio(
    ep, text: str, out_wav: str, voice: str = "en-US-AndrewMultilingualNeural"
) -> str:
    clean = (text or "").strip()
    if not clean:
        await run_cmd(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "0.5", out_wav]
        )
        return out_wav

    if ep.name == "edge-neural-tts":
        mp3_tmp = out_wav + ".mp3"
        cli = shutil.which("edge-tts")
        base = [cli] if cli else [sys.executable, "-m", "edge_tts"]
        await run_cmd(base + ["--voice", voice, "--text", clean, "--write-media", mp3_tmp])
        await run_cmd(["ffmpeg", "-y", "-i", mp3_tmp, "-ar", "44100", "-ac", "2", out_wav])
        return out_wav

    if ep.url.startswith("https://"):
        token = os.getenv(ep.api_key_env, "")
        if not token:
            raise ValueError(f"Missing {ep.api_key_env}")
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(ep.url, headers=headers, json={"inputs": clean})
            if r.status_code >= 400:
                raise http_error(r, ep.name)
            raw_a = out_wav + ".raw"
            Path(raw_a).write_bytes(r.content)
            await run_cmd(["ffmpeg", "-y", "-i", raw_a, "-ar", "44100", "-ac", "2", out_wav])
        return out_wav

    est_dur = max(1.5, len(clean.split()) * 0.42)
    await run_cmd(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", f"{est_dur:.2f}", out_wav]
    )
    return out_wav


async def generate_music_bed(ep, mood_prompt: str, duration: float, out_wav: str) -> str:
    if ep.url.startswith("https://"):
        token = os.getenv(ep.api_key_env, "")
        if not token:
            raise ValueError(f"Missing {ep.api_key_env}")
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=120.0) as client:
            r = await client.post(ep.url, headers=headers, json={"inputs": mood_prompt})
            if r.status_code >= 400:
                raise http_error(r, ep.name)
            raw_audio = out_wav + ".raw"
            Path(raw_audio).write_bytes(r.content)
            await run_cmd(
                [
                    "ffmpeg", "-y", "-stream_loop", "-1", "-i", raw_audio,
                    "-t", f"{duration:.3f}", "-ar", "44100", "-ac", "2", out_wav,
                ]
            )
            return out_wav

    sr = 44100
    n_samples = int(sr * max(1.0, duration))
    freqs = [110.0, 164.81, 196.0, 246.94, 329.63]
    with wave.open(out_wav, "w") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        chunk = 44100
        for start in range(0, n_samples, chunk):
            end = min(n_samples, start + chunk)
            t = np.arange(start, end, dtype=np.float64) / sr
            env = np.minimum(1.0, t / 1.2) * np.minimum(1.0, (duration - t) / 1.5)
            sig = np.zeros_like(t)
            for idx, f in enumerate(freqs):
                lfo = 1.0 + 0.15 * np.sin(2 * math.pi * (0.12 + idx * 0.05) * t)
                sig += (0.14 / len(freqs)) * lfo * np.sin(2 * math.pi * f * t)
            sig = np.clip(sig * env, -0.95, 0.95)
            pcm = (sig * 32767).astype(np.int16)
            wf.writeframes(np.column_stack((pcm, pcm)).tobytes())
    return out_wav


async def interpolate_fps_if_needed(in_mp4: str, out_mp4: str, target_fps: int) -> str:
    if target_fps >= 48 and shutil.which("rife-ncnn-vulkan"):
        frames_in = Path(in_mp4).parent / "rife_in"
        frames_out = Path(in_mp4).parent / "rife_out"
        frames_in.mkdir(exist_ok=True)
        frames_out.mkdir(exist_ok=True)
        await run_cmd(["ffmpeg", "-y", "-i", in_mp4, f"{frames_in}/%08d.png"])
        await run_cmd(["rife-ncnn-vulkan", "-i", str(frames_in), "-o", str(frames_out)])
        await run_cmd(
            [
                "ffmpeg", "-y", "-framerate", str(target_fps), "-i", f"{frames_out}/%08d.png",
                "-i", in_mp4, "-map", "0:v", "-map", "1:a?", "-c:v", "libx264", "-crf", "17",
                "-pix_fmt", "yuv420p", "-c:a", "copy", "-threads", "2", out_mp4,
            ]
        )
        return out_mp4
    shutil.copy2(in_mp4, out_mp4)
    return out_mp4


# --- subject check ---------------------------------------------------------
#
# A free image model will happily put a posed person into a shot of a river at
# sunset. The script line decides whether a person belongs in the frame: if it
# names one, the shot may have one; if it does not, a face in the frame is a
# wrong picture, not a style choice.

_PERSON_WORDS = (
    " man", " woman", " girl", " boy", " person", " people", " portrait",
    " child", " kid", " children", " face", " crowd", " family", " sheikh",
    " imam", " worker", " farmer", " fisherman", " sailor", " driver",
    " dancer", " singer", " bride", " groom", " mother", " father", " baby",
    " soldier", " student", " teacher", " doctor", " chef", " player",
)


def wants_person(text: str) -> bool:
    t = " " + " ".join((text or "").lower().split()) + " "
    return any(w in t for w in _PERSON_WORDS)


def skin_fraction(path) -> float:
    """Share of the subject area covered by skin tones. Cheap, deterministic,
    no model: a posed portrait scores high, water and sky score near zero."""
    try:
        from PIL import Image

        im = Image.open(path).convert("YCbCr")
        w, h = im.size
        box = im.crop((int(w * 0.15), int(h * 0.05), int(w * 0.85), int(h * 0.80)))
        box.thumbnail((160, 160))
        px = list(box.getdata())
        if not px:
            return 0.0
        hits = sum(1 for y, cb, cr in px if 77 <= cb <= 133 and 133 <= cr <= 176 and y > 60)
        return hits / len(px)
    except Exception:
        return 0.0


def no_person_guard(subject_en: str) -> str:
    return "" if wants_person(subject_en) else ", empty scene, no people, no faces, no portrait"

def drawn_scene(path, width, height, seed: int = 0) -> str:
    """A frame that cannot contain a person: sky gradient, sun, water, skyline,
    one felucca. Used when every generated candidate for a line that names no
    person still comes back with a person in it, so the shot is drawn instead of
    accepted."""
    import random

    from PIL import Image, ImageDraw, ImageFilter

    rnd = random.Random(seed or 7)
    W, H = int(width), int(height)
    img = Image.new("RGB", (W, H), (12, 10, 18))
    d = ImageDraw.Draw(img)
    horizon = int(H * 0.62)
    top, mid, bot = (26, 22, 48), (120, 62, 74), (232, 150, 92)
    for y in range(horizon):
        t = y / max(1, horizon - 1)
        if t < 0.55:
            k = t / 0.55
            c = tuple(int(top[i] + (mid[i] - top[i]) * k) for i in range(3))
        else:
            k = (t - 0.55) / 0.45
            c = tuple(int(mid[i] + (bot[i] - mid[i]) * k) for i in range(3))
        d.line([(0, y), (W, y)], fill=c)
    sr = max(8, int(W * 0.09))
    sx, sy = int(W * 0.64), int(horizon - sr * 0.45)
    for r in range(sr, 0, -2):
        k = 1 - r / sr
        d.ellipse([sx - r, sy - r, sx + r, sy + r],
                  fill=(255, int(186 + 55 * k), int(112 + 70 * k)))
    water = img.crop((0, horizon, W, H)).transpose(Image.FLIP_TOP_BOTTOM)
    water = water.filter(ImageFilter.GaussianBlur(1.1)).resize((W, H - horizon))
    img.paste(water, (0, horizon))
    d = ImageDraw.Draw(img)
    for i in range(26):
        yy = horizon + int((H - horizon) * (i / 26) ** 1.25)
        ww = int(sr * (0.45 + 1.7 * i / 26))
        d.line([(sx - ww, yy), (sx + ww, yy)], fill=(246, 172, 116))
    x = 0
    while x < W:
        bw = rnd.randint(max(6, int(W * 0.03)), max(10, int(W * 0.07)))
        bh = rnd.randint(max(8, int(H * 0.03)), max(12, int(H * 0.10)))
        d.rectangle([x, horizon - bh, x + bw, horizon], fill=(22, 16, 24))
        x += bw + rnd.randint(2, 9)
    sx2 = int(W * 0.20)
    base = horizon + int((H - horizon) * 0.38)
    d.polygon([(sx2, base), (sx2, base - int(H * 0.11)),
               (sx2 + int(W * 0.07), base - int(H * 0.02))], fill=(236, 230, 216))
    d.line([(sx2 - int(W * 0.04), base), (sx2 + int(W * 0.10), base)],
           fill=(28, 20, 26), width=3)
    img.save(path, "PNG")
    return str(path)

def person_blob(path) -> dict:
    """Where the skin-toned pixels sit, not just how many there are. A warm sunset
    covers the whole frame in skin-range tones, so a bare fraction is useless; a
    person is a tall narrow cluster. Returns the largest cluster's share of the
    frame plus its width and height as fractions of the frame."""
    try:
        from PIL import Image

        im = Image.open(path).convert("YCbCr")
        w, h = im.size
        box = im.crop((0, 0, w, int(h * 0.88)))
        box.thumbnail((96, 160))
        bw, bh = box.size
        px = list(box.getdata())
        mask = [1 if (77 <= cb <= 133 and 133 <= cr <= 176 and y > 55) else 0
                for y, cb, cr in px]
        total = max(1, len(mask))
        seen = bytearray(total)
        best = (0, 0, 0, 0)
        for start in range(total):
            if not mask[start] or seen[start]:
                continue
            stack = [start]
            seen[start] = 1
            count = 0
            minx, maxx, miny, maxy = bw, -1, bh, -1
            while stack:
                i = stack.pop()
                count += 1
                cy, cx = divmod(i, bw)
                if cx < minx: minx = cx
                if cx > maxx: maxx = cx
                if cy < miny: miny = cy
                if cy > maxy: maxy = cy
                if cx + 1 < bw and mask[i + 1] and not seen[i + 1]:
                    seen[i + 1] = 1; stack.append(i + 1)
                if cx and mask[i - 1] and not seen[i - 1]:
                    seen[i - 1] = 1; stack.append(i - 1)
                if cy + 1 < bh and mask[i + bw] and not seen[i + bw]:
                    seen[i + bw] = 1; stack.append(i + bw)
                if cy and mask[i - bw] and not seen[i - bw]:
                    seen[i - bw] = 1; stack.append(i - bw)
            if count > best[0]:
                best = (count, maxx - minx + 1, maxy - miny + 1, minx)
        count, cw, ch, _ = best
        return {
            "fraction": round(sum(mask) / total, 3),
            "blob_share": round(count / total, 3),
            "width": round(cw / bw, 3),
            "height": round(ch / bh, 3),
        }
    except Exception:
        return {"fraction": 0.0, "blob_share": 0.0, "width": 0.0, "height": 0.0}


def face_count(path):
    """Faces found by OpenCV's cascades, or None when OpenCV is not installed.

    Model-drawn faces are the normal case here and the coarse pass misses them,
    so the scale step is fine, and the profile cascade also runs on a mirrored
    copy: a turned head is a frontal face once it is flipped."""
    try:
        import cv2
        import numpy as np
    except Exception:
        return None
    try:
        img = cv2.imread(str(path))
        if img is None:
            return None
        gray = cv2.equalizeHist(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        h, w = gray.shape[:2]
        side = max(20, int(min(w, h) * 0.10))
        frontal = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
        profile = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_profileface.xml"
        )
        boxes = []
        if not frontal.empty():
            boxes += list(frontal.detectMultiScale(
                gray, scaleFactor=1.05, minNeighbors=5, minSize=(side, side)
            ))
        if not profile.empty():
            boxes += list(profile.detectMultiScale(
                gray, scaleFactor=1.05, minNeighbors=5, minSize=(side, side)
            ))
            flipped = np.ascontiguousarray(gray[:, ::-1])
            for x, y, bw, bh in profile.detectMultiScale(
                flipped, scaleFactor=1.05, minNeighbors=5, minSize=(side, side)
            ):
                boxes.append((int(w - x - bw), int(y), int(bw), int(bh)))
        return int(len(boxes))
    except Exception:
        return None


def has_person(path):
    """Whether a frame shows a person. Colour alone cannot tell a woman at sunset
    from the sunset itself, so a face detector decides when one is installed, and
    the tall-narrow skin cluster is only the fallback."""
    faces = face_count(path)
    if faces is not None:
        return (faces > 0), {"faces": faces}
    b = person_blob(path)
    hit = (b["blob_share"] >= 0.10 and b["width"] <= 0.55 and b["height"] >= 0.30)
    return hit, b
