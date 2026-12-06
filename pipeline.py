import os
import json
import shutil
import httpx
from pathlib import Path
from router import FreeTierRouter
from primitives import (
    english_visual_prompt,
    generate_image_asset,
    generate_video_clip,
    generate_tts_audio,
    generate_music_bed,
    has_arabic,
    interpolate_fps_if_needed,
    probe_media,
    run_cmd,
    translate_to_english,
)

ASPECT_PRESETS = {
    # 720-class masters. A 1080p xfade stitch on a 512MB free instance gets the
    # container OOM-killed partway through; 720p cuts the frame buffers to less
    # than half and is what Instagram/TikTok re-encode to anyway.
    "9:16": (720, 1280),
    "16:9": (1280, 720),
    "1:1": (720, 720),
    "4:5": (720, 900),
}


def subtitle_font_name() -> str:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    ]
    for c in candidates:
        if Path(c).exists():
            if "DejaVu" in c:
                return "DejaVu Sans"
            return "Noto Sans"
    return "Sans"


def _ass_time(seconds: float) -> str:
    cs = int(round(max(0.0, seconds) * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    sec, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{sec:02d}.{cs:02d}"


def _is_arabic(text: str) -> bool:
    return any(
        "\u0600" <= ch <= "\u06ff" or "\u0750" <= ch <= "\u077f" or "\ufb50" <= ch <= "\ufdff"
        for ch in text
    )


def caption_font_name(arabic: bool) -> str:
    """A face that belongs in a frame, not a fallback terminal font."""
    if arabic:
        for path, family in (
            ("/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf", "Noto Sans Arabic"),
            ("/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf", "Noto Naskh Arabic"),
            ("/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf", "Noto Sans Arabic"),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVu Sans"),
        ):
            if Path(path).exists():
                return family
        return "DejaVu Sans"
    for path, family in (
        ("/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf", "Noto Sans"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVu Sans"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVu Sans"),
    ):
        if Path(path).exists():
            return family
    return "Sans"


def write_ass(scenes: list[dict], ass_path: str, width: int, height: int):
    """Captions as a type treatment: lower third, no box, tight tracking,
    a short fade and a small rise instead of a hard cut-on."""
    size = max(26, int(round(height * 0.050)))
    margin_v = int(round(height * 0.175))
    outline = max(1.6, round(height * 0.0021, 1))
    shadow = max(1.6, round(height * 0.0026, 1))
    side = int(round(width * 0.09))
    head = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: RZ,{caption_font_name(False)},{size},&H00FFFFFF,&H00FFFFFF,&H5A000000,"
        f"&H5A000000,-1,0,0,0,100,100,0,0,1,{outline},{shadow},2,{side},{side},{margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    lines = []
    cursor = 0.0
    for sc in scenes:
        dur = float(sc.get("effective_duration", sc.get("duration", 3.0)))
        text = (sc.get("subtitle") or sc.get("narration") or "").strip()
        if text:
            arabic = _is_arabic(text)
            fade_ms = int(round(min(0.38, max(0.20, dur * 0.16)) * 1000))
            x = int(width / 2)
            y = height - margin_v
            rise = max(8, int(round(height * 0.014)))
            tags = (
                "{\\an2\\move(%d,%d,%d,%d,0,%d)\\fad(%d,%d)\\fn%s\\fs%d\\fsp%s\\bord%s\\shad%s}"
                % (x, y + rise, x, y, fade_ms, fade_ms, fade_ms,
                   caption_font_name(arabic), size, "0" if arabic else "0.6", outline, shadow)
            )
            body = text.replace("\n", "\\N")
            lines.append(
                f"Dialogue: 0,{_ass_time(cursor)},{_ass_time(cursor + dur)},RZ,,0,0,0,,{tags}{body}"
            )
        cursor += dur
    Path(ass_path).write_text("\n".join(head + lines) + "\n", encoding="utf-8")


async def plan_storyboard(
    router: FreeTierRouter, prompt: str, target_seconds: int, aspect: str, log_fn
) -> dict:
    n_scenes = max(3, min(8, round(target_seconds / 4.5)))
    per_dur = round(target_seconds / n_scenes, 2)

    async def _call_llm(ep):
        if ep.url.startswith("local://"):
            clauses = [c.strip() for c in prompt.replace(".", ",").split(",") if c.strip()]
            if not clauses:
                clauses = [prompt]
            # Spread the idea across the shots so no two frames repeat: split the
            # prompt into beats when it has fewer clauses than shots.
            words = " ".join(clauses).split()
            if len(clauses) >= n_scenes:
                beats = clauses[:n_scenes]
            else:
                per = max(1, round(len(words) / n_scenes))
                beats = [" ".join(words[i * per:(i + 1) * per]) for i in range(n_scenes)]
                beats = [b for b in beats if b.strip()] or clauses
                while len(beats) < n_scenes:
                    beats.append(beats[-1])
            # Word slicing leaves a beat ending on "with" or "through"; that reads
            # as a broken caption, so trim the dangling joiners.
            _dangling = {"with", "and", "of", "the", "a", "an", "in", "on", "for",
                         "to", "at", "through", "by", "into", "from"}
            cleaned_beats = []
            for b in beats:
                w = b.split()
                while len(w) > 1 and w[-1].lower().strip(",.") in _dangling:
                    w.pop()
                cleaned_beats.append(" ".join(w) if w else b)
            beats = cleaned_beats
            # The subject of every frame is the user's whole idea; only framing varies.
            # No people-framings here: a "close detail" or "portrait" prompt makes the
            # image model invent a face when the idea has no person in it.
            subject = ", ".join(clauses)
            person_words = (
                "person", "people", "man", "woman", "girl", "boy", "child", "kid",
                "portrait", "face", "character", "selfie", "dancer", "singer",
            )
            wants_people = any(w in subject.lower() for w in person_words)
            guard = "" if wants_people else ", no people, no faces, no portrait"
            shots = [
                "wide establishing shot, deep depth of field",
                "low angle street-level detail, shallow focus",
                "slow lateral tracking shot, layered foreground",
                "aerial wide shot, atmospheric haze",
                "medium shot, centered subject, rim light",
                "macro detail shot, texture and grain",
                "reflections on wet ground, bokeh highlights",
                "high angle shot, graphic composition",
            ]
            lights = [
                "dramatic chiaroscuro rim lighting",
                "cool moonlight with warm practicals",
                "neon spill and volumetric fog",
                "soft overcast key with deep shadows",
            ]
            motions = ["push_in", "pan_right", "pull_out"]
            transitions = ["none", "fade", "dissolve", "wipeleft"]
            scenes = []
            for i in range(n_scenes):
                c = beats[i % len(beats)]
                scenes.append(
                    {
                        "id": f"shot_{i+1:02d}",
                        "duration": per_dur,
                        "visual_prompt": (
                            f"{subject}, {shots[i % len(shots)]}, "
                            f"{lights[i % len(lights)]}, cinematic film still, 35mm lens, "
                            f"ultra clean frame{guard}"
                        ),
                        "narration": c,
                        "subtitle": c[:64],
                        "motion": motions[i % len(motions)],
                        "transition": transitions[i % len(transitions)] if i > 0 else "none",
                        "trim_start": 0.0,
                        "trim_end": per_dur,
                        "speed": 1.0,
                    }
                )
            return {
                "title": prompt[:48],
                "aspect": aspect,
                "fps": 30,
                "music_prompt": f"cinematic modern score for {prompt}",
                "music_gain": 0.22,
                "voice_gain": 1.0,
                "burn_subtitles": True,
                "scenes": scenes,
            }

        token = os.getenv(ep.api_key_env, "")
        if not token:
            raise ValueError(f"Missing {ep.api_key_env}")
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        sys_msg = (
            "Return ONLY valid JSON with keys: title, music_prompt, scenes "
            "(array of {id, duration, visual_prompt, narration, subtitle, motion, transition}). "
            f"Produce {n_scenes} shots totaling ~{target_seconds}s for aspect {aspect}."
        )
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(
                ep.url,
                headers=headers,
                json={
                    "model": ep.model,
                    "messages": [
                        {"role": "system", "content": sys_msg},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.6,
                },
            )
            r.raise_for_status()
            content = r.json()["choices"][0]["message"]["content"]
            start, end = content.find("{"), content.rfind("}") + 1
            data = json.loads(content[start:end])
            for idx, sc in enumerate(data["scenes"]):
                sc.setdefault("id", f"shot_{idx+1:02d}")
                sc.setdefault("duration", per_dur)
                sc.setdefault("trim_start", 0.0)
                sc.setdefault("trim_end", float(sc["duration"]))
                sc.setdefault("speed", 1.0)
                sc.setdefault("transition", "fade" if idx > 0 else "none")
                sc.setdefault("motion", "push_in")
            data.setdefault("aspect", aspect)
            data.setdefault("fps", 30)
            data.setdefault("music_gain", 0.22)
            data.setdefault("voice_gain", 1.0)
            data.setdefault("burn_subtitles", True)
            return data

    plan, provider = await router.execute_with_failover("llm", _call_llm, log_fn)
    plan["director_provider"] = provider
    return plan


async def render_timeline_project(
    router: FreeTierRouter,
    project_dir: Path,
    timeline: dict,
    log_fn,
    skip_generation: bool = False,
) -> dict:
    aspect = timeline.get("aspect", "9:16")
    width, height = ASPECT_PRESETS.get(aspect, (1080, 1920))
    fps = int(timeline.get("fps", 30))
    scenes = timeline["scenes"]

    assets_dir = project_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    rendered_clips: list[Path] = []
    voice_segments: list[Path] = []

    for sc in scenes:
        shot_id = sc["id"]
        img_path = assets_dir / f"{shot_id}_keyframe.png"
        raw_clip_path = assets_dir / f"{shot_id}_raw.mp4"
        proc_clip_path = assets_dir / f"{shot_id}_proc.mp4"
        tts_path = assets_dir / f"{shot_id}_voice.wav"

        if not skip_generation or not tts_path.exists():
            await log_fn("stage_tts", f"[{shot_id}] Synthesizing voiceover", {"shot": shot_id})
            await router.execute_with_failover(
                "tts",
                lambda ep, t=sc.get("narration", ""), p=str(tts_path): generate_tts_audio(ep, t, p),
                log_fn,
            )

        tts_info = await probe_media(str(tts_path))
        tts_dur = float(tts_info["format"].get("duration", 0.0))
        base_dur = max(
            float(sc.get("duration", 3.5)),
            tts_dur + 0.35 if (sc.get("narration") or "").strip() else 0.0,
        )
        sc["duration"] = round(base_dur, 2)

        # Arabic subject text means nothing to a free image model: it sees only the
        # English style tail and invents a picture. Translate the shot description
        # before it reaches the generator, and never send Arabic down this path.
        vp = str(sc.get("visual_prompt") or "")
        if has_arabic(vp):
            translated = await translate_to_english(vp)
            if translated:
                sc["visual_prompt"] = translated
                await log_fn(
                    "stage_translate",
                    f"[{shot_id}] Shot description translated for the image model",
                    {"shot": shot_id},
                )
            else:
                sc["visual_prompt"] = english_visual_prompt(vp)
                await log_fn(
                    "stage_translate",
                    f"[{shot_id}] Translation unavailable; shot sent without Arabic text",
                    {"shot": shot_id},
                )

        if not skip_generation or not img_path.exists():
            await log_fn("stage_image", f"[{shot_id}] Generating keyframe", {"shot": shot_id})
            _, img_prov = await router.execute_with_failover(
                "image",
                lambda ep, pr=sc["visual_prompt"], p=str(img_path): generate_image_asset(
                    ep, pr, p, width, height
                ),
                log_fn,
            )
            sc["image_provider"] = img_prov

        if not skip_generation or not raw_clip_path.exists():
            await log_fn(
                "stage_video",
                f"[{shot_id}] Generating motion shot ({base_dur:.1f}s)",
                {"shot": shot_id},
            )
            _, vid_prov = await router.execute_with_failover(
                "video",
                lambda ep, pr=sc["visual_prompt"], kp=str(img_path), op=str(raw_clip_path), d=base_dur, m=sc.get(
                    "motion", "push_in"
                ): generate_video_clip(ep, pr, kp, op, d, width, height, fps, m),
                log_fn,
            )
            sc["video_provider"] = vid_prov

        t_start = float(sc.get("trim_start", 0.0))
        t_end = float(sc.get("trim_end", base_dur))
        if t_end <= t_start:
            t_end = base_dur
        speed = max(0.25, min(4.0, float(sc.get("speed", 1.0))))
        clip_len = max(0.5, (t_end - t_start) / speed)
        sc["effective_duration"] = round(clip_len, 2)

        vf_filters = [
            f"trim=start={t_start:.3f}:end={t_end:.3f}",
            f"setpts=(PTS-STARTPTS)/{speed:.4f}",
            f"scale={width}:{height}:force_original_aspect_ratio=increase",
            f"crop={width}:{height}",
            f"fps={fps}",
            "format=yuv420p",
        ]
        await run_cmd(
            [
                "ffmpeg", "-y", "-i", str(raw_clip_path),
                "-vf", ",".join(vf_filters),
                "-an", "-c:v", "libx264", "-crf", "18", "-preset", "fast",
                "-threads", "2", "-x264-params", "threads=2", str(proc_clip_path),
            ]
        )
        rendered_clips.append(proc_clip_path)

        padded_voice = assets_dir / f"{shot_id}_voice_padded.wav"
        await run_cmd(
            [
                "ffmpeg", "-y", "-i", str(tts_path),
                "-af", f"apad=whole_dur={clip_len:.3f},atrim=0:{clip_len:.3f}",
                "-ar", "44100", "-ac", "2", str(padded_voice),
            ]
        )
        voice_segments.append(padded_voice)

    await log_fn("stage_assemble", "Stitching cuts & transitions", {})
    video_track = project_dir / "video_track.mp4"
    if len(rendered_clips) == 1:
        await run_cmd(["ffmpeg", "-y", "-i", str(rendered_clips[0]), "-c", "copy", str(video_track)])
    else:
        # Stitch pairwise. One filter graph holding every clip decodes all of
        # them at once and blows a 512MB instance; two inputs per pass keeps
        # the transitions and stays inside the budget.
        current_clip = rendered_clips[0]
        current_dur = float(scenes[0]["effective_duration"])
        for i in range(1, len(rendered_clips)):
            prev_dur = current_dur
            trans = scenes[i].get("transition", "fade")
            xfade_dur = 0.35 if trans != "none" and prev_dur > 1.0 else 0.0
            step_out = project_dir / f"stitch_{i}.mp4"
            if xfade_dur > 0:
                t_name = (
                    trans
                    if trans in {"fade", "wipeleft", "wiperight", "dissolve", "slideup"}
                    else "fade"
                )
                offset = max(0.1, prev_dur - xfade_dur)
                await run_cmd(
                    [
                        "ffmpeg", "-y", "-i", str(current_clip), "-i", str(rendered_clips[i]),
                        "-filter_complex",
                        f"[0:v][1:v]xfade=transition={t_name}:duration={xfade_dur:.3f}:offset={offset:.3f}[v]",
                        "-map", "[v]", "-c:v", "libx264", "-crf", "20", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", str(step_out),
                    ]
                )
                current_dur = prev_dur + float(scenes[i]["effective_duration"]) - xfade_dur
            else:
                await run_cmd(
                    [
                        "ffmpeg", "-y", "-i", str(current_clip), "-i", str(rendered_clips[i]),
                        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                        "-map", "[v]", "-c:v", "libx264", "-crf", "20", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", str(step_out),
                    ]
                )
                current_dur = prev_dur + float(scenes[i]["effective_duration"])
            current_clip = step_out
        await run_cmd(["ffmpeg", "-y", "-i", str(current_clip), "-c", "copy", str(video_track)])

    vid_info = await probe_media(str(video_track))
    total_dur = float(vid_info["format"]["duration"])

    await log_fn("stage_audio", "Mixing voice & music (-14 LUFS sidechain ducked)", {})
    voice_list = project_dir / "voice_concat.txt"
    voice_list.write_text("\n".join([f"file '{p.resolve()}'" for p in voice_segments]), encoding="utf-8")
    voice_full = project_dir / "voice_full.wav"
    await run_cmd(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(voice_list), "-c", "copy", str(voice_full)]
    )

    music_full = project_dir / "music_full.wav"
    if not skip_generation or not music_full.exists():
        await router.execute_with_failover(
            "music",
            lambda ep: generate_music_bed(
                ep, timeline.get("music_prompt", "cinematic score"), total_dur + 1.0, str(music_full)
            ),
            log_fn,
        )

    v_gain = float(timeline.get("voice_gain", 1.0))
    m_gain = float(timeline.get("music_gain", 0.22))
    mixed_audio = project_dir / "mixed_audio.wav"
    await run_cmd(
        [
            "ffmpeg", "-y", "-i", str(voice_full), "-i", str(music_full),
            "-filter_complex",
            f"[0:a]volume={v_gain:.2f}[vo];"
            f"[1:a]atrim=0:{total_dur:.3f},volume={m_gain:.2f}[bg];"
            f"[bg][vo]sidechaincompress=threshold=0.03:ratio=4:attack=20:release=250[ducked];"
            f"[vo][ducked]amix=inputs=2:duration=first:dropout_transition=2,loudnorm=I=-14:TP=-1.5:LRA=11[aout]",
            "-map", "[aout]", "-ar", "44100", "-ac", "2", str(mixed_audio),
        ]
    )

    ass_path = project_dir / "captions.ass"
    write_ass(scenes, str(ass_path), width, height)
    pre_fps = project_dir / "master_base.mp4"
    burn_subs = timeline.get("burn_subtitles", True)
    vf_final = []
    if burn_subs and ass_path.stat().st_size > 0:
        escaped_ass = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
        vf_final.append(f"subtitles=filename='{escaped_ass}'")

    cmd_mux = ["ffmpeg", "-y", "-i", str(video_track), "-i", str(mixed_audio)]
    if vf_final:
        cmd_mux.extend(["-vf", ",".join(vf_final)])
    cmd_mux.extend(
        [
            "-c:v", "libx264", "-crf", "17", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-threads", "2", "-x264-params", "threads=2",
            "-c:a", "aac", "-b:a", "192k", "-shortest", str(pre_fps),
        ]
    )
    await run_cmd(cmd_mux)

    final_mp4 = project_dir / "final_output.mp4"
    await interpolate_fps_if_needed(str(pre_fps), str(final_mp4), fps)

    final_probe = await probe_media(str(final_mp4))
    await log_fn(
        "stage_verified",
        f"Master complete: {total_dur:.2f}s @ {width}x{height} {fps}fps",
        {"duration": total_dur, "resolution": f"{width}x{height}", "fps": fps},
    )

    timeline["scenes"] = scenes
    timeline["output_url"] = f"/workspace/{project_dir.name}/final_output.mp4"
    timeline["probe"] = final_probe["format"]
    timeline["streams"] = [
        {"codec_type": s.get("codec_type"), "codec_name": s.get("codec_name"),
         "width": s.get("width"), "height": s.get("height"), "r_frame_rate": s.get("r_frame_rate")}
        for s in final_probe.get("streams", [])
    ]
    (project_dir / "project.json").write_text(json.dumps(timeline, indent=2), encoding="utf-8")
    return timeline
