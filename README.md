# Realzawy Studio

Autonomous visual production and non-linear editing studio. Describe a scene and get a finished video with voiceover, score and subtitles; then trim, split, transition and re-export it at 1080p.

- Two tabs: Create and Edit.
- Jobs keep running on the server after the page is closed.
- A failover router rotates across free-tier providers and falls back to local synthesis, so a dead provider never stops a render.
- Every step, provider attempt and render pass is written to SQLite and to a per-project audit.jsonl.

Access is protected by a private access key.

## A pin is proven by behaviour

A hash in a file is a claim. The proof is behaviour: the committed bytes are measured out of git, the running service is asked to repeat those numbers, and only when the two agree is the deploy called live. A push says what was sent, not what is running, and that is why a deploy gets held for a cycle even though the commit went through.

The caption faces are the worked example. FONTS.sha256 pins six font files, the build fails if one byte differs, and the deployed service has to repeat the measured caption numbers before the deploy counts.
