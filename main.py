import os
import json
import uuid
import time
import asyncio
from pathlib import Path
import aiosqlite
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from router import FreeTierRouter
from pipeline import plan_storyboard, render_timeline_project
from styles import derive_style, get_style, list_styles, palette_from_image
import lanes  # noqa: F401  installs the five brand lanes into the style table

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = Path(os.getenv("DATA_DIR") or (ROOT / "workspace"))
WORKSPACE.mkdir(parents=True, exist_ok=True)
DB_PATH = WORKSPACE / "studio.db"
FRONTEND_DIST = Path(os.getenv("UI_DIST") or (ROOT / "frontend" / "dist"))

def _load_access_key() -> str:
    key = (os.getenv("ACCESS_KEY") or "").strip()
    if key:
        return key
    key_file = WORKSPACE / "access_key.txt"
    if key_file.exists():
        existing = key_file.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    generated = uuid.uuid4().hex[:12]
    key_file.write_text(generated, encoding="utf-8")
    return generated

ACCESS_KEY = _load_access_key()

app = FastAPI(title="Realzawy Autonomous Visual Studio")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)
app.mount("/workspace", StaticFiles(directory=str(WORKSPACE)), name="workspace")

router = FreeTierRouter()
active_tasks: dict[str, asyncio.Task] = {}

PUBLIC_PATHS = {"/", "/index.html", "/favicon.ico", "/api/health", "/manifest.webmanifest"}


@app.middleware("http")
async def access_gate(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC_PATHS or path.startswith("/assets/"):
        return await call_next(request)
    if not ACCESS_KEY:
        return await call_next(request)
    # Everything stays behind the key: it is his private studio on his own server,
    # and an unlisted URL is not privacy. The UI remembers the key on the device so
    # he types it once per browser, never per visit.
    supplied = request.headers.get("x-access-key") or request.query_params.get("key") or ""
    if supplied != ACCESS_KEY:
        return JSONResponse({"detail": "access key required"}, status_code=401)
    return await call_next(request)


class CreateJobRequest(BaseModel):
    prompt: str
    duration: int = 15
    aspect: str = "9:16"
    fps: int = 30
    style: str = "cinematic"
    look: str = ""          # imitation mode: a described look, in the user's words
    look_image: str = ""    # imitation mode: a reference frame, base64 data URL
    shots: int = 0          # 0 = let the studio choose; otherwise the count he asked for
    proof: bool = False     # a test reel of ours, never filed in his Drive


# Everything a project is, apart from its pictures. A stage that rebuilds the
# timeline discards the old object, so each of these has to be put back on the
# finished reel or it exists only between creation and the first render. The
# test alongside this file fails if a new request field is added without being
# carried here, which is how this class of defect gets caught without a render.
PROJECT_FIELDS = (
    "duration",
    "aspect",
    "fps",
    "style",
    "look",
    "look_image",
    "shots",
    "proof",
)


def _carry_project_fields(timeline: dict, config: dict) -> dict:
    """Put the project's own fields back on the timeline a render rebuilt."""
    if not isinstance(timeline, dict):
        return timeline
    for field in PROJECT_FIELDS:
        if field in config and config[field] not in (None, ""):
            timeline[field] = config[field]
        elif field in config and field == "proof":
            timeline[field] = bool(config[field])
    timeline["proof"] = bool(config.get("proof") or timeline.get("proof"))
    return timeline


class DurableRecordRequest(BaseModel):
    """The durable copy of a passing master: where it lives and what it is.

    The instance wipes itself on deploy, so a path under /workspace is not a
    delivery. Once a reel has a durable copy this record is what the studio
    hands out, and the ephemeral path is never offered in its place.
    """

    url: str
    file_id: str = ""
    sha256: str = ""
    size: int = 0
    storage: str = "google-drive"


def _hand_out_durable(timeline: dict) -> dict:
    """The link the studio hands out is the durable one, or none at all.

    A passing reel with no durable copy yet is not a delivery either: the file
    under /workspace dies with the instance, so it is withheld here rather than
    offered and found empty on a phone later.
    """
    if not isinstance(timeline, dict):
        return timeline
    durable = timeline.get("durable") or {}
    if durable.get("url"):
        timeline["output_url"] = durable["url"]
    elif timeline.get("caption_gate_ok"):
        timeline["output_url"] = None
        timeline["output_pending_durable"] = True
    return timeline


def _restore_durable_link(timeline: dict) -> tuple:
    """A durable record is the delivery; the handed-out link must survive a restart.

    The link lives in two places on purpose: the durable record and the
    output_url the studio hands out. If a restart, a re-render or an older
    writer leaves one of them behind, the record is still the truth and the
    handed-out link is rebuilt from it rather than silently going missing.
    Returns (repaired, previous_value) so the caller can log both sides.
    """
    if not isinstance(timeline, dict):
        return False, None
    durable = timeline.get("durable") or {}
    url = durable.get("url")
    # Narrow on purpose: the only link this will ever restore is one that is
    # already recorded as the durable copy, as an https address. It is never
    # derived from an id, a path, or a plausible shape. A read must not invent
    # a delivery, only hand back one that exists.
    if not isinstance(url, str) or not url.startswith("https://"):
        return False, None
    previous = timeline.get("output_url")
    if previous != url:
        timeline["output_url"] = url
        timeline.pop("output_pending_durable", None)
        return True, previous
    return False, previous


async def _repair_timeline(project_id: str, timeline_json: str) -> dict:
    """Hand out the timeline with the durable link present, repairing it if needed."""
    timeline = json.loads(timeline_json) if timeline_json else {}
    repaired, previous = _restore_durable_link(timeline)
    if repaired:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE projects SET timeline_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(timeline), time.time(), project_id),
            )
            await db.commit()
        await append_log(
            project_id, "durable_link_restored",
            "the handed-out link was missing or wrong and was rebuilt from the durable record",
            {
                "expected": timeline.get("output_url", ""),
                "got": previous,
                "source": "timeline.durable.url",
            },
        )
    return timeline


class UpdateTimelineRequest(BaseModel):
    timeline: dict


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                prompt TEXT,
                status TEXT,
                created_at REAL,
                updated_at REAL,
                timeline_json TEXT,
                error TEXT
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT,
                ts REAL,
                event TEXT,
                message TEXT,
                meta_json TEXT
            )
            """
        )
        await db.commit()


def _spawn_worker(project_id: str, prompt: str, cfg: dict, has_scenes: bool):
    return asyncio.create_task(
        run_creation_worker(project_id, prompt, cfg, re_render_only=has_scenes)
    )


async def requeue_interrupted(spawn=None) -> list:
    """Pick up whatever the last process was making when it stopped.

    A render is a job the studio owns, not a request that lives in a browser
    tab. It is recorded here, it is taken up again when the process comes back,
    and it says in its own log that it was interrupted, so the clip count
    starting over is explained rather than looking like the reel restarted for
    no reason. A reel that already had a plan is re-rendered from that plan
    instead of being directed again.
    """
    spawn = spawn or _spawn_worker
    resumed = []
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, prompt, timeline_json, status FROM projects "
            "WHERE status IN ('queued', 'running')"
        ) as cur:
            rows = await cur.fetchall()
        for pid, prompt, tjson, was in rows:
            cfg = json.loads(tjson) if tjson else {}
            has_scenes = bool(cfg.get("scenes"))
            await db.execute(
                "UPDATE projects SET status = 'queued', updated_at = ? WHERE id = ?",
                (time.time(), pid),
            )
            await db.commit()
            await append_log(
                pid,
                "resumed",
                "استؤنف الريل بعد انقطاع، والعدّ من البداية"
                if was == "running"
                else "الريل كان في الانتظار، وبدأ الآن",
                {"interrupted": was == "running", "had_timeline": has_scenes},
            )
            active_tasks[pid] = spawn(pid, prompt, cfg, has_scenes)
            resumed.append(pid)
    return resumed


@app.on_event("startup")
async def on_startup():
    await init_db()
    await requeue_interrupted()


async def append_log(project_id: str, event: str, message: str, meta: dict):
    now = time.time()
    pdir = WORKSPACE / project_id
    pdir.mkdir(parents=True, exist_ok=True)
    with open(pdir / "audit.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": now, "event": event, "message": message, "meta": meta}) + "\n")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO audit_logs (project_id, ts, event, message, meta_json) VALUES (?, ?, ?, ?, ?)",
            (project_id, now, event, message, json.dumps(meta)),
        )
        await db.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))
        await db.commit()


async def run_creation_worker(
    project_id: str, prompt: str, config: dict, re_render_only: bool = False
):
    pdir = WORKSPACE / project_id
    pdir.mkdir(parents=True, exist_ok=True)

    async def log_fn(ev: str, msg: str, meta: dict):
        await append_log(project_id, ev, msg, meta)

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE projects SET status = 'running', updated_at = ? WHERE id = ?",
                (time.time(), project_id),
            )
            await db.commit()

        if re_render_only and config.get("scenes"):
            timeline = config
            await log_fn("rerender_start", "Re-rendering edited timeline on server", {})
        else:
            await log_fn("plan_start", f"Directing concept: {prompt[:80]}", {})
            style = get_style(str(config.get("style") or "cinematic"))
            if config.get("look"):
                await log_fn("stage_style", f"Deriving a look from the reference: {str(config['look'])[:60]}", {})
                style = derive_style(str(config["look"]))
            elif config.get("look_image"):
                try:
                    import base64 as _b64

                    raw = str(config["look_image"]).split(",", 1)[-1]
                    ref = pdir / "reference.png"
                    ref.write_bytes(_b64.b64decode(raw))
                    style = derive_style("reference frame", palette_from_image(str(ref)))
                    await log_fn("stage_style", "Deriving a look from the reference frame", {})
                except Exception as exc:
                    await log_fn("stage_style", f"Reference frame unreadable ({exc}); using the chosen style", {})
            await log_fn("stage_style", f"Look locked for every scene: {style.label}", {})
            timeline = await plan_storyboard(
                router,
                prompt,
                int(config.get("duration", 15)),
                config.get("aspect", "9:16"),
                log_fn,
                style,
                int(config.get("shots", 0) or 0),
            )
            timeline["fps"] = int(config.get("fps", 30))

        final_timeline = await render_timeline_project(
            router, pdir, timeline, log_fn, skip_generation=re_render_only
        )
        # What the reel is travels through the render. The renderer builds its own
        # timeline from the pictures, so the properties that belong to the project
        # rather than to the frames are put back on it here. Without this a proof
        # is indistinguishable from his work to anything reading the finished reel,
        # which is how a test ends up filed in his Drive.
        final_timeline = _carry_project_fields(final_timeline, config)
        _gate = final_timeline.get("caption_gate") or {}
        _size = final_timeline.get("caption_size_pair") or {}
        _closed = final_timeline.get("caption_gate_ok")
        if _closed is None:
            _closed = bool(_gate.get("ok")) and bool(_size.get("ok", True))
        _status = "completed" if _closed else "failed"
        _error = None
        if not _closed:
            if not _gate.get("ran"):
                _error = "caption gate did not run: %s" % _gate.get("error", "unknown")
            elif not _gate.get("ok"):
                _worst = _gate.get("worst") or {}
                _error = (
                    "caption contrast below the floor: worst block %s at %ss reads %s:1 "
                    "(floor 4.5:1)"
                    % (_worst.get("shot"), _worst.get("at"), _worst.get("contrast_after"))
                )
            elif not _size.get("ok", True):
                _error = (
                    "caption size did not land: plate %.4f, frame %s (target 0.0260)"
                    % (float(_size.get("plate_ratio") or 0), _size.get("frame_median_ratio"))
                )
            else:
                _error = "caption gate failed"
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE projects SET status = ?, updated_at = ?, timeline_json = ?, error = ? WHERE id = ?",
                (_status, time.time(), json.dumps(final_timeline), _error, project_id),
            )
            await db.commit()
        if _error:
            await append_log(project_id, "caption_gate_blocked", _error, {})
    except Exception as exc:
        await append_log(project_id, "job_error", str(exc), {})
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE projects SET status = 'failed', updated_at = ?, error = ? WHERE id = ?",
                (time.time(), str(exc), project_id),
            )
            await db.commit()


async def keep_awake_loop():
    """While a render is in flight, keep the hosting instance from idling out.

    Free instances sleep after a period with no inbound traffic; a background
    asyncio task does not count as traffic, so the job itself pings the public
    URL. It stops pinging as soon as nothing is running.
    """
    import httpx

    base = (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")
    if not base:
        return
    while True:
        await asyncio.sleep(240)
        try:
            async with aiosqlite.connect(DB_PATH) as db:
                async with db.execute(
                    "SELECT COUNT(*) FROM projects WHERE status IN ('queued', 'running')"
                ) as cur:
                    row = await cur.fetchone()
            if row and row[0]:
                async with httpx.AsyncClient(timeout=20.0) as client:
                    await client.get(f"{base}/api/health")
        except Exception:
            pass


@app.get("/api/caption/reference")
async def caption_reference(style: str = "cinematic", height: int = 1920, width: int = 1080, text: str = "", path: str = "plates"):
    """The size the studio solves for a face at a target ink height.

    The other build draws its own captions, so the number both builds have to
    agree on is the solved size rather than a copy of the arithmetic. This runs
    the render's own solve, so what it returns is what a reel would use.
    """
    import base64
    import tempfile

    from pipeline import write_ass, write_caption_pngs

    def _b64_plate(plates) -> str:
        if not plates:
            return ""
        return base64.b64encode(Path(plates[0]["png"]).read_bytes()).decode()
    from styles import caption_spec, get_style

    spec = caption_spec()
    target_ink = max(8, int(round(height * spec["ink_height_ratio"])))
    scenes = [
        {"id": "shot_01", "subtitle": "\u0633\u0637\u0631 \u0648\u0627\u062d\u062f \u0628\u064a\u062a\u0642\u0631\u0627 \u0645\u0646 \u0645\u0633\u0627\u0641\u0629", "duration": 1.0}
    ]
    if text.strip():
        scenes = [
            {"id": "shot_%02d" % (i + 1), "subtitle": part.strip(), "duration": 1.0}
            for i, part in enumerate(text.split("|"))
            if part.strip()
        ]
    out = Path(tempfile.mkdtemp(prefix="caption-reference-"))
    async def _draw():
        if path == "fallback":
            # The same call the render makes when the plate draw raises, reached
            # on purpose so the fallback is exercised rather than trusted.
            return (
                await asyncio.to_thread(
                    write_ass, scenes, str(out / "reference.ass"), width, height, get_style(style), out
                ),
                [],
                "subtitle-engine",
            )
        return await asyncio.to_thread(
            write_caption_pngs, scenes, out, width, height, get_style(style), out, 30
        )

    # A caption that will not fit is refused with its own sentence, not with a
    # bare 500 whose reason is only in the log: whoever is looking at the screen
    # has to be able to read why.
    try:
        boxes, _plates, face = await _draw()
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not boxes:
        raise HTTPException(status_code=500, detail="no caption block was drawn")
    return {
        "spec_version": 1,
        "style": style,
        "face": face,
        "width": width,
        "height": height,
        "target_ink": target_ink,
        "path": path,
        "lines": boxes[0].get("lines"),
        "size": boxes[0].get("reel_size") or boxes[0].get("size"),
        "median_ink": boxes[0].get("median_ink"),
        "ink_bottom_ratio": round(boxes[0]["bottom"] / float(height), 4),
        # Every scene's block, so a reel whose lines differ in length shows one
        # size for all of them and the pieces each line needed. A caption that
        # changed size between shots shows up here before it shows up on screen.
        "boxes": [
            {
                "shot": b.get("shot"),
                "lines": b.get("lines"),
                "size": b.get("size") or b.get("reel_size"),
                "top_ratio": round(b["top"] / float(height), 4),
                "bottom_ratio": round(b["bottom"] / float(height), 4),
                "left": b.get("left"),
                "right": b.get("right"),
            }
            for b in boxes
        ],
        "plate_png_b64": _b64_plate(_plates),
    }


@app.on_event("startup")
async def _start_keepawake():
    asyncio.create_task(keep_awake_loop())


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "service": "realzawy-studio",
        "version": "1.0.0",
        "projects": len(active_tasks),
        "time": time.time(),
    }


@app.get("/api/styles")
async def styles_index():
    return {"styles": list_styles(), "default": "cinematic"}


@app.get("/api/providers")
async def providers():
    return {"providers": router.snapshot()}


@app.get("/api/providers/probe")
async def probe_providers(modality: str = "llm", limit: int = 5, models: str = ""):
    """Ask Hugging Face which models it actually serves on the free tier, then
    call them. A key that is set proves nothing; a call that answers does."""
    import httpx

    token = os.getenv("HF_TOKEN", "")
    if not token:
        return {"error": "HF_TOKEN is not set"}
    tags = {
        "llm": "text-generation",
        "image": "text-to-image",
        "tts": "text-to-speech",
        "video": "text-to-video",
    }
    tag = tags.get(modality, modality)
    count = max(1, min(limit, 12))
    results = []
    async with httpx.AsyncClient(timeout=120.0) as client:
        listing = await client.get(
            "https://huggingface.co/api/models",
            params={
                "inference_provider": "hf-inference",
                "pipeline_tag": tag,
                "limit": count,
                "sort": "downloads",
                "direction": -1,
            },
        )
        listed = []
        if listing.status_code == 200:
            try:
                listed = [m.get("id") for m in listing.json() if m.get("id")]
            except Exception:
                listed = []
        # The provider filter is not always honoured: a model id can be passed
        # in explicitly, which is the only way to be sure what was called.
        explicit = [m.strip() for m in (models or "").split(",") if m.strip()]
        if explicit:
            listed = explicit
        for model_id in listed:
            started = time.time()
            try:
                if modality == "llm":
                    resp = await client.post(
                        "https://router.huggingface.co/v1/chat/completions",
                        headers={"Authorization": f"Bearer {token}"},
                        json={
                            "model": model_id,
                            "messages": [
                                {"role": "user", "content": "Reply with the single word: ready"}
                            ],
                            "max_tokens": 16,
                        },
                    )
                elif modality == "image":
                    resp = await client.post(
                        f"https://router.huggingface.co/hf-inference/models/{model_id}",
                        headers={"Authorization": f"Bearer {token}", "Accept": "image/png"},
                        json={"inputs": "a red apple on a wooden table"},
                    )
                else:
                    resp = await client.post(
                        f"https://router.huggingface.co/hf-inference/models/{model_id}",
                        headers={"Authorization": f"Bearer {token}"},
                        json={"inputs": "hello there, this is a short test."},
                    )
                results.append(
                    {
                        "model": model_id,
                        "status": resp.status_code,
                        "ok": resp.status_code == 200,
                        "ms": int((time.time() - started) * 1000),
                        "content_type": resp.headers.get("content-type", ""),
                        "bytes": len(resp.content),
                        "body": resp.text[:700],
                    }
                )
            except Exception as exc:
                results.append(
                    {
                        "model": model_id,
                        "status": None,
                        "ok": False,
                        "ms": int((time.time() - started) * 1000),
                        "body": f"{type(exc).__name__}: {exc}"[:700],
                    }
                )
    return {
        "modality": modality,
        "tag": tag,
        "list_status": listing.status_code,
        "listed": listed,
        "results": results,
    }


@app.post("/api/projects")
async def create_project(req: CreateJobRequest):
    pid = uuid.uuid4().hex[:12]
    now = time.time()
    cfg = {
        "duration": req.duration,
        "aspect": req.aspect,
        "fps": req.fps,
        "style": req.style or "cinematic",
        "look": req.look or "",
        "look_image": req.look_image or "",
        "shots": int(req.shots or 0),
        # The reel carries what it is from the moment it exists. A proof is a
        # property of the project, not a list somebody has to remember to update:
        # the day that list is forgotten is the day a test lands in his Drive.
        "proof": bool(req.proof),
    }
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO projects (id, prompt, status, created_at, updated_at, timeline_json) VALUES (?, ?, 'queued', ?, ?, ?)",
            (pid, req.prompt, now, now, json.dumps(cfg)),
        )
        await db.commit()
    active_tasks[pid] = asyncio.create_task(
        run_creation_worker(pid, req.prompt, cfg, re_render_only=False)
    )
    return {"id": pid, "status": "queued"}


@app.get("/api/projects")
async def list_projects():
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, prompt, status, created_at, updated_at, timeline_json FROM projects ORDER BY created_at DESC LIMIT 40"
        ) as cur:
            rows = await cur.fetchall()
            return [
                {
                    "id": r[0],
                    "prompt": r[1],
                    "status": r[2],
                    "created_at": r[3],
                    "updated_at": r[4],
                    "timeline": _hand_out_durable(json.loads(r[5]) if r[5] else {}),
                }
                for r in rows
            ]


@app.get("/api/projects/{project_id}")
async def get_project(project_id: str):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, prompt, status, created_at, updated_at, timeline_json, error FROM projects WHERE id = ?",
            (project_id,),
        ) as cur:
            row = await cur.fetchone()
            if not row:
                raise HTTPException(404, "Project not found")
        async with db.execute(
            "SELECT ts, event, message, meta_json FROM audit_logs WHERE project_id = ? ORDER BY id ASC",
            (project_id,),
        ) as cur:
            logs = [
                {"ts": l[0], "event": l[1], "message": l[2], "meta": json.loads(l[3])}
                for l in await cur.fetchall()
            ]
    return {
        "id": row[0],
        "prompt": row[1],
        "status": row[2],
        "created_at": row[3],
        "updated_at": row[4],
        "timeline": _hand_out_durable(await _repair_timeline(project_id, row[5])),
        "error": row[6],
        "logs": logs,
    }


@app.post("/api/projects/{project_id}/durable")
async def record_durable(project_id: str, req: DurableRecordRequest):
    """Record the durable copy of a master that passed the gate.

    Refused for a reel whose gate did not pass: an ungated reel cannot be given
    a durable address, because the address is what makes it publishable.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT timeline_json FROM projects WHERE id = ?", (project_id,)
        ) as cur:
            row = await cur.fetchone()
            if not row:
                raise HTTPException(404, "Project not found")
        timeline = json.loads(row[0]) if row[0] else {}
        if not timeline.get("caption_gate_ok"):
            raise HTTPException(409, "the caption gate has not passed; no durable copy is accepted")
        durable = {
            "url": req.url,
            "file_id": req.file_id,
            "sha256": req.sha256,
            "size": req.size,
            "storage": req.storage,
            "recorded_at": time.time(),
        }
        timeline["durable"] = durable
        timeline["output_url"] = req.url
        await db.execute(
            "UPDATE projects SET timeline_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(timeline), time.time(), project_id),
        )
        await db.commit()
    # The record is only a delivery if the studio can hand it back afterwards.
    # Read the row again exactly as GET /api/projects/{id} would and assert it.
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT timeline_json FROM projects WHERE id = ?", (project_id,)
        ) as cur:
            check = await cur.fetchone()
    handed = _hand_out_durable(json.loads(check[0]) if check and check[0] else {})
    if handed.get("output_url") != req.url:
        await append_log(
            project_id, "durable_readback_failed",
            "the project read-back did not return the durable link",
            {"expected": req.url, "got": handed.get("output_url")},
        )
        raise HTTPException(500, "durable record did not survive the read-back")
    return {"id": project_id, "durable": durable, "output_url": req.url}


@app.post("/api/projects/{project_id}/render")
async def render_edited_project(project_id: str, req: UpdateTimelineRequest):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT prompt FROM projects WHERE id = ?", (project_id,)) as cur:
            row = await cur.fetchone()
            if not row:
                raise HTTPException(404, "Project not found")
        await db.execute(
            "UPDATE projects SET status = 'queued', updated_at = ?, timeline_json = ? WHERE id = ?",
            (time.time(), json.dumps(req.timeline), project_id),
        )
        await db.commit()
    active_tasks[project_id] = asyncio.create_task(
        run_creation_worker(project_id, row[0], req.timeline, re_render_only=True)
    )
    return {"id": project_id, "status": "queued"}


if FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="ui")
else:
    @app.get("/")
    async def root_placeholder():
        return {
            "service": "realzawy-studio",
            "note": "frontend build not present; run npm run build in frontend/",
            "api": "/api/projects",
        }
