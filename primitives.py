import os
import re
import sys
import time
import json
import math
import wave
import shutil
import asyncio
import hashlib
from pathlib import Path
from urllib.parse import quote
import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFilter


_POLLINATIONS_LOCK: asyncio.Lock | None = None
_POLLINATIONS_LAST_CALL = 0.0


def _pollinations_lock() -> asyncio.Lock:
    global _POLLINATIONS_LOCK
    if _POLLINATIONS_LOCK is None:
        _POLLINATIONS_LOCK = asyncio.Lock()
    return _POLLINATIONS_LOCK


def stable_seed(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)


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


async def generate_image_asset(
    ep, prompt: str, out_path: str, width: int, height: int
) -> str:
    w, h = snap_dims_32(width, height)
    if ep.name == "pollinations-flux":
        seed = stable_seed(prompt) % 999999
        url = f"{ep.url}{quote(prompt)}?width={w}&height={h}&nologo=true&seed={seed}&model=flux"
        last = None
        global _POLLINATIONS_LAST_CALL
        for attempt in range(3):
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
                    r.raise_for_status()
                ctype = r.headers.get("content-type", "")
                if not ctype.startswith("image/") or len(r.content) < 2048:
                    raise ValueError("Invalid image response from pollinations")
                Path(out_path).write_bytes(r.content)
                # normalise to exact frame size so every keyframe matches the timeline
                img = Image.open(out_path).convert("RGB")
                if img.size != (width, height):
                    src_ratio = img.width / max(1, img.height)
                    tgt_ratio = width / max(1, height)
                    if src_ratio > tgt_ratio:
                        new_h = height
                        new_w = int(round(height * src_ratio))
                    else:
                        new_w = width
                        new_h = int(round(width / max(0.01, src_ratio)))
                    img = img.resize((new_w, new_h), Image.LANCZOS)
                    left = (new_w - width) // 2
                    top = (new_h - height) // 2
                    img = img.crop((left, top, left + width, top + height))
                img.save(out_path, "PNG")
                return out_path
            except Exception as exc:  # retry the same free host before failover
                last = exc
                _POLLINATIONS_LAST_CALL = time.time()
                # A 402 tells us exactly how long the window has left.
                retry_after = 50.0
                try:
                    body = exc.response.text  # type: ignore[attr-defined]
                    m = re.search(r"[Rr]etry after (\d+)s", body)
                    if m:
                        retry_after = float(m.group(1)) + 3.0
                except Exception:
                    pass
                await asyncio.sleep(retry_after)
        raise RuntimeError(f"pollinations failed after retries: {last}")

    if ep.url.startswith("https://"):
        token = os.getenv(ep.api_key_env, "")
        if not token:
            raise ValueError(f"Missing {ep.api_key_env}")
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(ep.url, headers=headers, json={"inputs": prompt})
            r.raise_for_status()
            if len(r.content) < 2048:
                raise ValueError("Empty image payload")
            Path(out_path).write_bytes(r.content)
        img = Image.open(out_path).convert("RGB").resize((width, height), Image.LANCZOS)
        img.save(out_path, "PNG")
        return out_path

    # High-craft procedural gradient + volumetric light fallback (zero-key guaranteed)
    img = Image.new("RGB", (w, h), (9, 11, 20))
    draw = ImageDraw.Draw(img)
    seed = stable_seed(prompt)
    horizon = int(h * (0.52 + (seed % 17) / 100.0))
    c1 = ((seed >> 0) % 120 + 45, (seed >> 8) % 100 + 40, (seed >> 16) % 180 + 75)
    c2 = ((seed >> 4) % 90 + 25, (seed >> 12) % 150 + 50, (seed >> 20) % 140 + 95)
    for y in range(h):
        t = y / max(1, h - 1)
        draw.line(
            [(0, y), (w, y)],
            fill=(
                int(c1[0] * (1 - t) + c2[0] * t),
                int(c1[1] * (1 - t) + c2[1] * t),
                int(c1[2] * (1 - t) + c2[2] * t),
            ),
        )
    draw.rectangle([(0, horizon), (w, h)], fill=(int(c2[0] * 0.45), int(c2[1] * 0.45), int(c2[2] * 0.55)))
    for i in range(28):
        y = horizon + int((h - horizon) * (i / 28.0) ** 1.7)
        alpha = max(4, 60 - i * 2)
        draw.line([(0, y), (w, y)], fill=(alpha + 20, alpha + 18, alpha + 26))

    glow = Image.new("RGB", (w, h), (0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    cx = int(w * (0.28 + (seed % 44) / 100.0))
    cy = int(h * 0.42)
    rad = int(min(w, h) * 0.34)
    gdraw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=(210, 175, 255))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=max(24, rad // 3)))
    img = Image.blend(img, glow, 0.38)

    streaks = Image.new("RGB", (w, h), (0, 0, 0))
    sdraw = ImageDraw.Draw(streaks)
    for i in range(5):
        sx = int(w * ((seed >> (i * 3)) % 100) / 100.0)
        sdraw.line([(sx, int(h * 0.1)), (sx + int(w * 0.06), h)], fill=(70, 60, 90), width=max(2, w // 120))
    streaks = streaks.filter(ImageFilter.GaussianBlur(radius=max(8, w // 90)))
    img = Image.blend(img, streaks, 0.30)

    noise = np.random.default_rng(seed).normal(0, 6, (h, w, 1)).repeat(3, axis=2)
    arr = np.clip(np.asarray(img, dtype=np.float32) + noise, 0, 255).astype(np.uint8)
    img = Image.fromarray(arr)

    vignette = Image.new("L", (w, h), 0)
    vdraw = ImageDraw.Draw(vignette)
    vdraw.ellipse((int(-w * 0.25), int(-h * 0.25), int(w * 1.25), int(h * 1.25)), fill=255)
    vignette = vignette.filter(ImageFilter.GaussianBlur(radius=max(30, w // 8)))
    img = Image.composite(img, Image.new("RGB", (w, h), (4, 5, 9)), vignette)
    img.save(out_path, "PNG")
    return out_path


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
            r.raise_for_status()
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
            r.raise_for_status()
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
            r.raise_for_status()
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
