"""A render is a job the studio owns: interrupted, it comes back and says so.

This runs the real re-queue against a throwaway database. It asserts the values
that decide what a person sees - the status the surface reads, the log line that
explains the restart, and the fact that a reel which already had a plan is not
directed a second time.
"""
import asyncio
import json
import os
import pathlib
import tempfile

import aiosqlite

import main


async def run():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="rz-resume-"))
    main.DB_PATH = str(tmp / "projects.db")
    main.WORKSPACE = tmp
    await main.init_db()

    planned = {"scenes": [{"id": "shot_01"}], "fps": 30}
    async with aiosqlite.connect(main.DB_PATH) as db:
        await db.execute(
            "INSERT INTO projects (id, prompt, status, created_at, updated_at, timeline_json, error) "
            "VALUES (?, ?, ?, ?, ?, ?, NULL)",
            ("planning", "a reel that was being directed", "running", 1.0, 1.0, None),
        )
        await db.execute(
            "INSERT INTO projects (id, prompt, status, created_at, updated_at, timeline_json, error) "
            "VALUES (?, ?, ?, ?, ?, ?, NULL)",
            ("rendering", "a reel that was being rendered", "running", 1.0, 1.0, json.dumps(planned)),
        )
        await db.commit()

    spawned = []

    def fake_spawn(pid, prompt, cfg, has_scenes):
        spawned.append((pid, has_scenes))
        return None

    resumed = await main.requeue_interrupted(spawn=fake_spawn)
    assert sorted(resumed) == ["planning", "rendering"], resumed

    async with aiosqlite.connect(main.DB_PATH) as db:
        async with db.execute("SELECT id, status FROM projects ORDER BY id") as cur:
            rows = await cur.fetchall()
        assert [r[1] for r in rows] == ["queued", "queued"], rows

        async with db.execute(
            "SELECT project_id, event, meta_json FROM audit_logs ORDER BY id"
        ) as cur:
            logs = await cur.fetchall()
    events = [(p, e, json.loads(m)) for p, e, m in logs]
    assert [e for _, e, _ in events] == ["resumed", "resumed"], events
    by_project = {p: m for p, _, m in events}
    assert by_project["planning"]["interrupted"] is True
    assert by_project["planning"]["had_timeline"] is False
    assert by_project["rendering"]["had_timeline"] is True
    # A reel with a plan is re-rendered from that plan, not directed again.
    assert ("rendering", True) in spawned, spawned
    assert ("planning", False) in spawned, spawned
    print("resume: status, log and plan carry through")


asyncio.run(run())

{
  "message": "Not Found",
  "documentation_url": "https://docs.github.com/rest/repos/contents#get-repository-content",
  "status": "404"
}
