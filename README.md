# Realzawy Studio

Autonomous visual production and non-linear editing studio. Describe a scene and get a finished video with voiceover, score and subtitles; then trim, split, transition and re-export it at 1080p.

- Two tabs: Create and Edit.
- Jobs keep running on the server after the page is closed.
- A failover router rotates across free-tier providers and falls back to local synthesis, so a dead provider never stops a render.
- Every step, provider attempt and render pass is written to SQLite and to a per-project audit.jsonl.

Access is protected by a private access key.
