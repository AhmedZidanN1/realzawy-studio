FROM node:22-alpine AS ui
WORKDIR /ui
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html App.tsx CreateTab.tsx EditTab.tsx SpatialStage3D.tsx renderer.ts vite.config.ts tsconfig.json ./
RUN npx vite build --outDir dist

FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg fonts-dejavu-core fonts-noto-core libsndfile1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py router.py pipeline.py primitives.py styles.py stylefx.py stylevideo.py caption_spec.json lanes.json lanes.py test_timeline_fields.py test_resume.py ./
COPY --from=ui /ui/dist ./ui/dist
RUN mkdir -p /usr/share/fonts/truetype/studio && python3 - <<'PYEOF'
import urllib.request, os
base = "https://github.com/google/fonts/raw/main/ofl/"
files = {
    "Cairo.ttf": base + "cairo/Cairo%5Bslnt,wght%5D.ttf",
    "Tajawal-Bold.ttf": base + "tajawal/Tajawal-Bold.ttf",
    "Changa.ttf": base + "changa/Changa%5Bwght%5D.ttf",
    "ElMessiri.ttf": base + "elmessiri/ElMessiri%5Bwght%5D.ttf",
    "ReemKufi.ttf": base + "reemkufi/ReemKufi%5Bwght%5D.ttf",
    "Lemonada.ttf": base + "lemonada/Lemonada%5Bwght%5D.ttf",
    "Amiri-Regular.ttf": base + "amiri/Amiri-Regular.ttf",
    "Amiri-Bold.ttf": base + "amiri/Amiri-Bold.ttf",
    "NotoKufiArabic.ttf": "https://github.com/google/fonts/raw/main/ofl/notokufiarabic/NotoKufiArabic%5Bwght%5D.ttf",
    "NotoNaskhArabic.ttf": "https://github.com/google/fonts/raw/main/ofl/notonaskharabic/NotoNaskhArabic%5Bwght%5D.ttf",
}
for name, url in files.items():
    dest = "/usr/share/fonts/truetype/studio/" + name
    urllib.request.urlretrieve(url, dest)
    print("font", name, os.path.getsize(dest))
PYEOF
RUN fc-cache -f >/dev/null 2>&1 || true
# The two caption faces are committed bytes, not a URL. A URL is not a pin: if
# the file changes upstream, two builds measure different bytes and the size
# comparison silently means nothing. These overwrite whatever the download above
# left, and sha256sum -c fails the build if a byte differs.
COPY NotoNaskhArabic.ttf Changa.ttf IBMPlexSansArabic.ttf Almarai-Bold.ttf Alexandria.ttf ReadexPro.ttf /usr/share/fonts/truetype/studio/
COPY FONTS.sha256 /app/FONTS.sha256
RUN cd /usr/share/fonts/truetype/studio && sha256sum -c /app/FONTS.sha256
# A caption that loses a glyph fails here, at build time, instead of shipping a
# reel with empty boxes in it that nobody notices until it is published.
RUN python3 - <<'PYEOF'
import sys
from pathlib import Path
from PIL import features
if not features.check("raqm"):
    sys.exit("Pillow has no raqm: Arabic would be drawn unshaped")
from fontTools.ttLib import TTFont
sample = "غروب على كورنيش النيل في القاهرة"
bad = []
for f in sorted(Path("/usr/share/fonts/truetype/studio").glob("*.ttf")):
    cmap = TTFont(str(f), fontNumber=0, lazy=True).getBestCmap() or {}
    missing = [c for c in sample if not c.isspace() and ord(c) not in cmap]
    print("font", f.name, "covers the sample:", not missing)
    if missing:
        bad.append((f.name, missing))
if bad:
    sys.exit("faces missing glyphs: %r" % bad)
PYEOF
# The caption spec is loaded when styles.py is imported, so a missing or stale
# file stops the container from starting. Fail the build here instead of the
# boot, and name the file while doing it.
RUN python3 -c "import styles; s = styles.caption_spec(); assert s['ink_height_ratio'] == 0.0267 and s['ink_bottom_ratio'] == 0.805, s; print('caption spec loaded:', s['ink_height_ratio'], s['ink_bottom_ratio'])"
# The lanes are styles now: five more ids, and each one owns its own face file.
# This fails the build if a lane is missing from the table, or if the caption path
# would resolve it to anything other than a file in the studio directory, which is
# the difference between a caption and a row of empty boxes in a published reel.
RUN python3 - <<'PYEOF'
import styles, lanes, pipeline
from pathlib import Path
ids = [s.id for s in styles.STYLES]
want = ("laqta", "sakina", "scroll", "shawt", "warsha")
assert len(ids) == 14, ids
assert all(w in ids for w in want), ids
studio = Path("/usr/share/fonts/truetype/studio")
sample = "\u063a\u0631\u0648\u0628 \u0639\u0644\u0649 \u0643\u0648\u0631\u0646\u064a\u0634 \u0627\u0644\u0646\u064a\u0644 \u0641\u064a \u0627\u0644\u0642\u0627\u0647\u0631\u0629"
for w in want:
    face = styles.FACES[w]
    path, family = pipeline._caption_face(sample, face["family"], face["bold"])
    assert path and Path(path).parent == studio, (w, path)
    print("lane", w, "face", family, "file", Path(path).name)
PYEOF
# Every field a project carries has to survive the render. A render rebuilds the
# timeline out of the pictures, so a field set only at creation is gone by the
# time anything reads the finished reel - which is how a proof would end up filed
# in his Drive as his work. This fails the build if a request field is added
# without being carried.
RUN python3 - <<'PYEOF'
import test_timeline_fields as t
t.test_every_request_field_is_carried()
t.test_carrier_keeps_every_field()
t.test_carrier_does_not_invent_fields()
print("project fields survive the render")
PYEOF

# A render is a job the studio owns, not a request living in a browser tab. If
# the process stops mid-render, it has to come back to it and say in its own log
# that it was interrupted. This runs the real re-queue against a throwaway
# database and fails the build if the status, the log line or the plan carry
# stops working.
RUN python3 test_resume.py
RUN mkdir -p /data && chmod 777 /data
ENV PORT=7860 DATA_DIR=/data UI_DIST=/app/ui/dist PYTHONUNBUFFERED=1
EXPOSE 7860
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-7860}"]
