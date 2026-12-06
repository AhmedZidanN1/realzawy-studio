import React, { useState, useEffect, useRef } from "react";
import anime from "animejs";
import {
  Sparkles,
  Clock,
  Layers,
  CheckCircle2,
  Loader2,
  Activity,
  ArrowUpRight,
  Compass,
  AlertTriangle,
  Cpu,
  Download,
} from "lucide-react";
import { apiFetch, mediaUrl, sceneLength } from "./renderer";
import { SpatialStage3D } from "./SpatialStage3D";

interface CreateTabProps {
  projects: any[];
  activeProject: any;
  onSelectProject: (id: string) => void;
  onCreate: (
    prompt: string,
    duration: number,
    aspect: string,
    fps: number
  ) => Promise<void>;
  onOpenInEditor: () => void;
}

const ASPECTS = [
  { id: "9:16", label: "9:16 Reel" },
  { id: "16:9", label: "16:9 Cinema" },
  { id: "1:1", label: "1:1 Square" },
  { id: "4:5", label: "4:5 Portrait" },
];

const PROVIDER_LABEL: Record<string, string> = {
  llm: "DIRECTOR",
  image: "KEYFRAME",
  video: "MOTION",
  tts: "VOICE",
  music: "SCORE",
};

export const CreateTab: React.FC<CreateTabProps> = ({
  projects,
  activeProject,
  onSelectProject,
  onCreate,
  onOpenInEditor,
}) => {
  const [prompt, setPrompt] = useState("");
  const [duration, setDuration] = useState(15);
  const [aspect, setAspect] = useState("9:16");
  const [fps, setFps] = useState(30);
  const [submitting, setSubmitting] = useState(false);
  const [providers, setProviders] = useState<any[]>([]);
  const [savedReels, setSavedReels] = useState<any[]>([]);
  const stageRef = useRef<HTMLDivElement | null>(null);

  // Free hosting keeps no disk: the server forgets every project when it sleeps
  // or redeploys. So the moment a reel finishes, pull the file onto this device
  // and keep a manifest of what was made, which survives the wipe.
  const MANIFEST_KEY = "rz_manifest";

  const readManifest = (): any[] => {
    try {
      const raw = localStorage.getItem(MANIFEST_KEY);
      return raw ? JSON.parse(raw) : [];
    } catch {
      return [];
    }
  };

  useEffect(() => {
    setSavedReels(readManifest());
  }, []);

  useEffect(() => {
    const p = activeProject;
    if (!p || p.status !== "completed") return;
    const out = p?.timeline?.output_url;
    if (!out) return;
    const entry = {
      id: p.id,
      prompt: p.prompt,
      aspect: p.timeline?.aspect || "9:16",
      fps: p.timeline?.fps || 30,
      seconds: p.timeline?.probe?.duration || "",
      savedAt: Date.now(),
    };
    const list = readManifest();
    const next = [entry, ...list.filter((x: any) => x.id !== entry.id)].slice(0, 40);
    try {
      localStorage.setItem(MANIFEST_KEY, JSON.stringify(next));
    } catch {
      /* storage full or disabled */
    }
    setSavedReels(next);

    // one automatic save per finished reel, then never again for that id
    const flag = `rz_saved_${p.id}`;
    try {
      if (localStorage.getItem(flag)) return;
      localStorage.setItem(flag, "1");
    } catch {
      return;
    }
    const url = mediaUrl(out, p.updated_at);
    if (!url) return;
    const a = document.createElement("a");
    a.href = url;
    a.download = `realzawy_${p.id}.mp4`;
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }, [activeProject?.id, activeProject?.status]);

  useEffect(() => {
    if (!stageRef.current) return;
    anime({
      targets: stageRef.current.querySelectorAll(".rz-float"),
      translateY: [14, 0],
      opacity: [0, 1],
      delay: anime.stagger(75),
      duration: 650,
      easing: "easeOutExpo",
    });
  }, []);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const res = await apiFetch("/api/providers");
        if (!res.ok) return;
        const data = await res.json();
        if (alive) setProviders(data.providers || []);
      } catch {
        /* transient */
      }
    };
    load();
    const timer = setInterval(load, 15000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!prompt.trim() || submitting) return;
    setSubmitting(true);
    try {
      await onCreate(prompt.trim(), duration, aspect, fps);
      setPrompt("");
    } finally {
      setSubmitting(false);
    }
  };

  const isRunning =
    activeProject?.status === "running" || activeProject?.status === "queued";

  const outputUrl = mediaUrl(
    activeProject?.timeline?.output_url,
    activeProject?.updated_at
  );

  const clips = activeProject?.timeline?.scenes || [];

  return (
    <div ref={stageRef} className="grid grid-cols-1 lg:grid-cols-12 gap-5 h-full">
      {/* Left Rail: Saved Projects */}
      <div className="rz-float lg:col-span-3 bg-white/[0.025] backdrop-blur-2xl border border-white/[0.08] rounded-3xl p-4 flex flex-col gap-3 overflow-y-auto rz-scroll max-h-[calc(100vh-110px)] shadow-2xl">
        <div className="flex items-center justify-between px-1">
          <span className="text-[11px] font-semibold uppercase tracking-[0.2em] text-zinc-400">
            Vault
          </span>
          <span className="text-[11px] font-mono text-zinc-500">
            {projects.length}
          </span>
        </div>

        {projects.map((p) => (
          <button
            key={p.id}
            onClick={() => onSelectProject(p.id)}
            className={`group text-left p-3.5 rounded-2xl border transition-all duration-200 ${
              activeProject?.id === p.id
                ? "bg-gradient-to-r from-fuchsia-500/20 via-violet-500/15 to-sky-500/15 border-fuchsia-400/50 shadow-lg shadow-fuchsia-950/30"
                : "bg-white/[0.02] border-white/[0.05] hover:border-white/[0.15] hover:bg-white/[0.05]"
            }`}
          >
            <div className="flex items-center justify-between gap-2 mb-1">
              <span className="text-xs font-medium text-zinc-100 truncate">
                {p.prompt}
              </span>
              {p.status === "completed" ? (
                <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
              ) : p.status === "failed" ? (
                <AlertTriangle className="w-3.5 h-3.5 text-rose-400 shrink-0" />
              ) : (
                <Loader2 className="w-3.5 h-3.5 text-fuchsia-400 animate-spin shrink-0" />
              )}
            </div>
            <div className="flex items-center gap-2 text-[11px] font-mono text-zinc-500">
              <span>{p.timeline?.aspect || "9:16"}</span>
              <span>/</span>
              <span>{p.timeline?.fps || 30}fps</span>
              <span>/</span>
              <span className="text-zinc-400">{p.status}</span>
            </div>
          </button>
        ))}

        {projects.length === 0 && (
          <div className="text-xs text-zinc-500 px-2 py-6 text-center">
            Reels live here while the server is awake. Free hosting wipes them when
            the service sleeps, so every finished reel is saved to this device
            automatically.
          </div>
        )}

        {savedReels.length > 0 && (
          <div className="mt-2 pt-3 border-t border-white/[0.07]">
            <div className="flex items-center justify-between px-1 mb-2">
              <span className="text-[11px] font-semibold uppercase tracking-[0.2em] text-zinc-400">
                Saved here
              </span>
              <span className="text-[11px] font-mono text-zinc-500">
                {savedReels.length}
              </span>
            </div>
            <div className="flex flex-col gap-1.5">
              {savedReels.slice(0, 8).map((r) => (
                <button
                  key={r.id}
                  onClick={() => {
                    setPrompt(r.prompt || "");
                    setAspect(r.aspect || "9:16");
                    setFps(r.fps || 30);
                  }}
                  title="Load this prompt again"
                  className="text-left px-2.5 py-2 rounded-xl bg-white/[0.02] border border-white/[0.05] hover:border-emerald-400/40 hover:bg-emerald-500/5 transition"
                >
                  <div className="text-[11px] text-zinc-200 truncate">{r.prompt}</div>
                  <div className="text-[10px] font-mono text-zinc-500">
                    {r.aspect} / {r.fps}fps / saved {new Date(r.savedAt).toLocaleDateString()}
                  </div>
                </button>
              ))}
            </div>
            <p className="text-[10px] leading-relaxed text-zinc-600 px-1 mt-2">
              Kept on this device, not on the server. Tap one to reuse its prompt.
            </p>
          </div>
        )}
      </div>

      {/* Center Interactive 3D Viewport + Prompt Dock */}
      <div className="rz-float lg:col-span-6 flex flex-col gap-4">
        <div className="relative flex-1 min-h-[420px] rounded-3xl overflow-hidden border border-white/[0.09] bg-gradient-to-b from-[#0C0F1D] via-[#07080E] to-[#050609] flex items-center justify-center shadow-[0_24px_80px_rgba(0,0,0,0.85)]">
          <SpatialStage3D active={Boolean(isRunning)} energy={isRunning ? 1 : 0.55} />

          {outputUrl ? (
            <video
              key={outputUrl}
              src={outputUrl}
              controls
              autoPlay
              loop
              playsInline
              className="relative z-10 max-h-[520px] w-auto rounded-2xl shadow-2xl border border-white/10"
            />
          ) : isRunning ? (
            <div className="relative z-10 flex flex-col items-center gap-3 text-center px-6">
              <div className="w-12 h-12 rounded-2xl bg-fuchsia-500/20 border border-fuchsia-400/40 flex items-center justify-center backdrop-blur-md">
                <Loader2 className="w-6 h-6 text-fuchsia-300 animate-spin" />
              </div>
              <p className="text-sm font-semibold text-white tracking-wide">
                Synthesizing on Realzawy Server…
              </p>
              <p className="text-xs text-zinc-400 max-w-sm">
                Safe to close this tab — rendering continues autonomously in the background with automatic provider failover.
              </p>
            </div>
          ) : (
            <div className="relative z-10 flex flex-col items-center gap-2.5 text-center px-8">
              <div className="w-11 h-11 rounded-2xl bg-white/[0.05] border border-white/10 flex items-center justify-center">
                <Compass className="w-5 h-5 text-fuchsia-300" />
              </div>
              <p className="text-sm font-medium text-zinc-200">
                Describe any scene, reel, commercial, or montage
              </p>
              <p className="text-xs text-zinc-500 max-w-sm">
                Turn text directly into a finished video with voiceover, music mix, and subtitles.
              </p>
            </div>
          )}

          {outputUrl && (
            <div className="z-20 absolute top-4 right-4 flex items-center gap-2">
              <a
                href={outputUrl}
                download={`realzawy_${activeProject?.id || "reel"}.mp4`}
                className="px-4 py-2 rounded-2xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold transition flex items-center gap-1.5 shadow-lg"
              >
                <Download className="w-3.5 h-3.5" /> Download
              </a>
              <button
                onClick={onOpenInEditor}
                className="px-4 py-2 rounded-2xl bg-white/10 hover:bg-fuchsia-500 text-white backdrop-blur-xl border border-white/15 text-xs font-semibold transition flex items-center gap-1.5 shadow-lg"
              >
                Edit Cut <ArrowUpRight className="w-3.5 h-3.5" />
              </button>
            </div>
          )}

          {clips.length > 0 && (
            <div className="absolute bottom-3 left-3 right-3 z-20 flex items-center gap-1.5 overflow-x-auto rz-scroll">
              {clips.map((c: any, i: number) => (
                <div
                  key={c.id || i}
                  style={{ flexGrow: sceneLength(c), minWidth: 46 }}
                  className="h-1.5 rounded-full bg-gradient-to-r from-fuchsia-500/80 to-sky-500/80"
                  title={`${c.id} · ${sceneLength(c).toFixed(1)}s`}
                />
              ))}
            </div>
          )}
        </div>

        {/* Floating Prompt Composer */}
        <form
          onSubmit={handleSubmit}
          className="bg-white/[0.03] backdrop-blur-2xl border border-white/[0.1] rounded-3xl p-4 flex flex-col gap-3 shadow-2xl"
        >
          <textarea
            rows={2}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder="Write your idea, visual mood, story beats, or montage..."
            className="w-full bg-transparent text-sm text-zinc-100 placeholder-zinc-500 resize-none focus:outline-none leading-relaxed"
          />

          <div className="flex flex-wrap items-center justify-between gap-3 pt-2.5 border-t border-white/[0.06]">
            <div className="flex flex-wrap items-center gap-2">
              <select
                value={aspect}
                onChange={(e) => setAspect(e.target.value)}
                className="bg-zinc-900/90 border border-white/10 rounded-xl px-3 py-1.5 text-xs text-zinc-200 focus:outline-none"
              >
                {ASPECTS.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.label}
                  </option>
                ))}
              </select>

              <div className="flex items-center gap-1.5 bg-zinc-900/90 border border-white/10 rounded-xl px-3 py-1.5 text-xs text-zinc-200">
                <Clock className="w-3.5 h-3.5 text-zinc-400" />
                <select
                  value={duration}
                  onChange={(e) => setDuration(Number(e.target.value))}
                  className="bg-transparent focus:outline-none"
                >
                  {[10, 15, 30, 45, 60].map((s) => (
                    <option key={s} value={s} className="bg-zinc-900">
                      {s}s
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex items-center gap-1.5 bg-zinc-900/90 border border-white/10 rounded-xl px-3 py-1.5 text-xs text-zinc-200">
                <Layers className="w-3.5 h-3.5 text-zinc-400" />
                <select
                  value={fps}
                  onChange={(e) => setFps(Number(e.target.value))}
                  className="bg-transparent focus:outline-none"
                >
                  {[24, 30, 60].map((f) => (
                    <option key={f} value={f} className="bg-zinc-900">
                      {f} FPS
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <button
              type="submit"
              disabled={submitting || !prompt.trim()}
              className="px-5 py-2 rounded-2xl bg-gradient-to-r from-fuchsia-600 via-violet-600 to-sky-600 hover:brightness-110 disabled:opacity-40 text-xs font-semibold text-white flex items-center gap-2 shadow-lg shadow-fuchsia-600/25 transition"
            >
              <Sparkles className="w-3.5 h-3.5" />
              {submitting ? "Starting..." : "Create"}
            </button>
          </div>
        </form>
      </div>

      {/* Right Rail: Persistent Step & Failover Log */}
      <div className="rz-float lg:col-span-3 flex flex-col gap-3 max-h-[calc(100vh-110px)]">
        <div className="bg-white/[0.025] backdrop-blur-2xl border border-white/[0.08] rounded-3xl p-4 flex flex-col gap-3 flex-1 min-h-0 shadow-2xl">
          <div className="flex items-center gap-2 px-1">
            <Activity className="w-3.5 h-3.5 text-fuchsia-400" />
            <span className="text-[11px] font-semibold uppercase tracking-[0.2em] text-zinc-400">
              Activity Log
            </span>
          </div>

          <div className="flex-1 overflow-y-auto rz-scroll space-y-2 pr-1 font-mono text-[11px]">
            {(activeProject?.logs || []).map((l: any, i: number) => (
              <div
                key={i}
                className="p-2.5 rounded-xl bg-black/45 border border-white/[0.05]"
              >
                <div className="flex items-center justify-between text-zinc-500 mb-0.5">
                  <span
                    className={
                      l.event === "route_failover" || l.event === "job_error"
                        ? "text-amber-300"
                        : "text-fuchsia-300"
                    }
                  >
                    {l.event}
                  </span>
                  <span>{new Date(l.ts * 1000).toLocaleTimeString()}</span>
                </div>
                <div className="text-zinc-300 leading-relaxed break-words">{l.message}</div>
              </div>
            ))}
            {(!activeProject?.logs || activeProject.logs.length === 0) && (
              <div className="text-xs font-sans text-zinc-500 p-2">
                Every generation stage, provider rotation, retry, and render verification is saved automatically.
              </div>
            )}
          </div>
        </div>

        <div className="bg-white/[0.025] backdrop-blur-2xl border border-white/[0.08] rounded-3xl p-4 shadow-2xl">
          <div className="flex items-center gap-2 px-1 mb-2">
            <Cpu className="w-3.5 h-3.5 text-sky-400" />
            <span className="text-[11px] font-semibold uppercase tracking-[0.2em] text-zinc-400">
              Failover Router
            </span>
          </div>
          <div className="space-y-1.5">
            {["llm", "image", "video", "tts", "music"].map((mod) => {
              const live = providers.find((p) => p.modality === mod && p.available);
              return (
                <div
                  key={mod}
                  className="flex items-center justify-between text-[10px] font-mono px-2 py-1 rounded-lg bg-black/40 border border-white/[0.05]"
                >
                  <span className="text-zinc-500">{PROVIDER_LABEL[mod]}</span>
                  <span className={live ? "text-emerald-300" : "text-zinc-500"}>
                    {live ? live.name : "idle"}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
};
