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
COPY main.py router.py pipeline.py primitives.py styles.py stylefx.py stylevideo.py ./
COPY --from=ui /ui/dist ./ui/dist
RUN mkdir -p /data && chmod 777 /data
ENV PORT=7860 DATA_DIR=/data UI_DIST=/app/ui/dist PYTHONUNBUFFERED=1
EXPOSE 7860
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-7860}"]
