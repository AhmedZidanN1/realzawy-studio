import React, { useState, useEffect, useRef } from "react";
import {
  Scissors,
  Play,
  Pause,
  Volume2,
  Music,
  Type,
  Download,
  RefreshCw,
  Trash2,
  Sparkles,
  Image as ImageIcon,
} from "lucide-react";
import {
  mediaUrl,
  TimelineProject,
  SceneClip,
  evaluateFrameAt,
  totalTimelineDuration,
  sceneLength,
} from "./renderer";

interface EditTabProps {
  projectId: string | null;
  initialTimeline: TimelineProject | null;
  updatedAt?: number;
  status?: string;
  onRenderTimeline: (timeline: TimelineProject) => Promise<void>;
}

const TRANSITIONS = ["none", "fade", "dissolve", "wipeleft", "wiperight", "slideup"];
const MOTIONS = ["push_in", "pull_out", "pan_right"];

export const EditTab: React.FC<EditTabProps> = ({
  projectId,
  initialTimeline,
  updatedAt,
  status,
  onRenderTimeline,
}) => {
  const [timeline, setTimeline] = useState<TimelineProject | null>(initialTimeline);
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [playhead, setPlayhead] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [exporting, setExporting] = useState(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);

  useEffect(() => {
    setTimeline(initialTimeline);
  }, [initialTimeline]);

  if (!timeline || !timeline.scenes?.length) {
    return (
      <div className="h-[calc(100vh-120px)] flex items-center justify-center border border-white/[0.08] rounded-3xl bg-white/[0.02] text-zinc-400 text-sm">
        Create a video in the Create tab first to open it on the timeline.
      </div>
    );
  }

  const totalDur = totalTimelineDuration(timeline);
  const activeClip = timeline.scenes[selectedIdx] || timeline.scenes[0];
  const frameEval = evaluateFrameAt(timeline, playhead);
  const rendering = status === "running" || status === "queued" || exporting;

  const updateClip = (idx: number, patch: Partial<SceneClip>) => {
    const next = [...timeline.scenes];
    next[idx] = { ...next[idx], ...patch };
    setTimeline({ ...timeline, scenes: next });
  };

  const splitAtPlayhead = () => {
    if (!frameEval) return;
    const { scene, index, localT } = frameEval;
    if (localT < 0.35 || scene.duration - localT < 0.35) return;
    const splitPoint = (scene.trim_start || 0) + localT * (scene.speed || 1);
    const left: SceneClip = {
      ...scene,
      id: `${scene.id}_a`,
      trim_end: Number(splitPoint.toFixed(2)),
      duration: Number((splitPoint - (scene.trim_start || 0)).toFixed(2)),
    };
    const right: SceneClip = {
      ...scene,
      id: `${scene.id}_b`,
      trim_start: Number(splitPoint.toFixed(2)),
      duration: Number(((scene.trim_end || scene.duration) - splitPoint).toFixed(2)),
      transition: "none",
    };
    const next = [...timeline.scenes];
    next.splice(index, 1, left, right);
    setTimeline({ ...timeline, scenes: next });
    setSelectedIdx(index + 1);
  };

  const deleteClip = (idx: number) => {
    if (timeline.scenes.length <= 1) return;
    const next = timeline.scenes.filter((_, i) => i !== idx);
    setTimeline({ ...timeline, scenes: next });
    setSelectedIdx(Math.max(0, idx - 1));
  };

  const handleExport = async () => {
    setExporting(true);
    try {
      await onRenderTimeline(timeline);
    } finally {
      setExporting(false);
    }
  };

  const videoSrc = mediaUrl(timeline.output_url, updatedAt);

  return (
    <div className="flex flex-col gap-4 h-[calc(100vh-105px)]">
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 flex-1 min-h-0">
        {/* Video Monitor */}
        <div className="lg:col-span-7 bg-black/90 border border-white/[0.09] rounded-3xl flex flex-col justify-between p-4 overflow-hidden shadow-2xl">
          <div className="flex-1 flex items-center justify-center relative min-h-0">
            {videoSrc ? (
              <video
                ref={videoRef}
                key={videoSrc}
                src={videoSrc}
                onTimeUpdate={(e) => setPlayhead(e.currentTarget.currentTime)}
                onPlay={() => setPlaying(true)}
                onPause={() => setPlaying(false)}
                controls
                playsInline
                className="max-h-[340px] w-auto rounded-2xl"
              />
            ) : (
              <div className="text-xs text-zinc-500">Render in progress...</div>
            )}

            {frameEval?.scene?.subtitle && (
              <div className="absolute bottom-3 px-3.5 py-1 rounded-xl bg-black/75 backdrop-blur-md text-xs font-medium text-white border border-white/10">
                {frameEval.scene.subtitle}
              </div>
            )}
          </div>

          <div className="pt-3 border-t border-white/[0.07] flex items-center justify-between gap-4">
            <div className="flex items-center gap-2">
              <button
                onClick={() => {
                  if (!videoRef.current) return;
                  playing ? videoRef.current.pause() : videoRef.current.play();
                }}
                className="p-2.5 rounded-xl bg-white/10 hover:bg-white/20 text-white transition"
              >
                {playing ? <Pause className="w-4 h-4" /> : <Play className="w-4 h-4" />}
              </button>
              <button
                onClick={splitAtPlayhead}
                className="px-3.5 py-2 rounded-xl bg-white/[0.05] hover:bg-white/10 border border-white/10 text-xs text-zinc-200 flex items-center gap-1.5 transition"
              >
                <Scissors className="w-3.5 h-3.5 text-fuchsia-400" /> Split at Playhead
              </button>
            </div>
            <span className="font-mono text-xs text-zinc-400">
              {playhead.toFixed(2)}s / {totalDur.toFixed(2)}s
            </span>
          </div>

          {/* Scrub Bar */}
          <div className="pt-3">
            <input
              type="range"
              min={0}
              max={Math.max(0.1, totalDur)}
              step={0.02}
              value={Math.min(playhead, totalDur)}
              onChange={(e) => {
                const t = Number(e.target.value);
                setPlayhead(t);
                if (videoRef.current) videoRef.current.currentTime = t;
              }}
              className="w-full accent-fuchsia-500"
            />
          </div>
        </div>

        {/* Clip, Audio & Export Controls */}
        <div className="lg:col-span-5 bg-white/[0.025] backdrop-blur-2xl border border-white/[0.09] rounded-3xl p-4 overflow-y-auto rz-scroll space-y-4 shadow-2xl">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-[0.2em] text-zinc-400">
              Clip ({activeClip.id})
            </span>
            <button
              onClick={() => deleteClip(selectedIdx)}
              className="text-xs text-rose-400 hover:text-rose-300 flex items-center gap-1"
            >
              <Trash2 className="w-3.5 h-3.5" /> Remove
            </button>
          </div>

          <div className="grid grid-cols-3 gap-2">
            <label className="text-[11px] text-zinc-400">
              Trim In (s)
              <input
                type="number"
                step="0.1"
                min="0"
                value={activeClip.trim_start ?? 0}
                onChange={(e) =>
                  updateClip(selectedIdx, { trim_start: Number(e.target.value) })
                }
                className="mt-1 w-full bg-zinc-900/90 border border-white/10 rounded-xl px-2.5 py-1.5 text-xs text-white"
              />
            </label>
            <label className="text-[11px] text-zinc-400">
              Trim Out (s)
              <input
                type="number"
                step="0.1"
                min="0.2"
                value={activeClip.trim_end ?? activeClip.duration}
                onChange={(e) =>
                  updateClip(selectedIdx, { trim_end: Number(e.target.value) })
                }
                className="mt-1 w-full bg-zinc-900/90 border border-white/10 rounded-xl px-2.5 py-1.5 text-xs text-white"
              />
            </label>
            <label className="text-[11px] text-zinc-400">
              Speed (x)
              <input
                type="number"
                step="0.1"
                min="0.25"
                max="4"
                value={activeClip.speed ?? 1}
                onChange={(e) =>
                  updateClip(selectedIdx, { speed: Number(e.target.value) })
                }
                className="mt-1 w-full bg-zinc-900/90 border border-white/10 rounded-xl px-2.5 py-1.5 text-xs text-white"
              />
            </label>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <label className="text-[11px] text-zinc-400">
              Transition
              <select
                value={activeClip.transition || "fade"}
                onChange={(e) =>
                  updateClip(selectedIdx, { transition: e.target.value })
                }
                className="mt-1 w-full bg-zinc-900/90 border border-white/10 rounded-xl px-2.5 py-1.5 text-xs text-white"
              >
                {TRANSITIONS.map((t) => (
                  <option key={t} value={t}>
                    {t === "none" ? "Cut" : t}
                  </option>
                ))}
              </select>
            </label>
            <label className="text-[11px] text-zinc-400">
              Motion
              <select
                value={activeClip.motion || "push_in"}
                onChange={(e) =>
                  updateClip(selectedIdx, { motion: e.target.value })
                }
                className="mt-1 w-full bg-zinc-900/90 border border-white/10 rounded-xl px-2.5 py-1.5 text-xs text-white"
              >
                {MOTIONS.map((m) => (
                  <option key={m} value={m}>
                    {m.replace("_", " ")}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <label className="block text-[11px] text-zinc-400">
            <span className="flex items-center gap-1">
              <Type className="w-3 h-3" /> Subtitle
            </span>
            <input
              type="text"
              value={activeClip.subtitle || ""}
              onChange={(e) =>
                updateClip(selectedIdx, { subtitle: e.target.value })
              }
              className="mt-1 w-full bg-zinc-900/90 border border-white/10 rounded-xl px-3 py-1.5 text-xs text-white"
            />
          </label>

          <label className="block text-[11px] text-zinc-400">
            <span className="flex items-center gap-1">
              <Sparkles className="w-3 h-3" /> Voiceover
            </span>
            <input
              type="text"
              value={activeClip.narration || ""}
              onChange={(e) =>
                updateClip(selectedIdx, { narration: e.target.value })
              }
              className="mt-1 w-full bg-zinc-900/90 border border-white/10 rounded-xl px-3 py-1.5 text-xs text-white"
            />
          </label>

          {activeClip.image_provider && (
            <div className="flex items-center gap-2 text-[10px] font-mono text-zinc-500">
              <ImageIcon className="w-3 h-3" />
              {activeClip.image_provider} · {activeClip.video_provider || "local"}
            </div>
          )}

          <div className="pt-3 border-t border-white/[0.07] space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <label className="text-[11px] text-zinc-400">
                <span className="flex items-center gap-1">
                  <Volume2 className="w-3 h-3" /> Voice ({Math.round((timeline.voice_gain ?? 1) * 100)}%)
                </span>
                <input
                  type="range"
                  min="0"
                  max="2"
                  step="0.05"
                  value={timeline.voice_gain ?? 1}
                  onChange={(e) =>
                    setTimeline({ ...timeline, voice_gain: Number(e.target.value) })
                  }
                  className="mt-1 w-full accent-fuchsia-500"
                />
              </label>
              <label className="text-[11px] text-zinc-400">
                <span className="flex items-center gap-1">
                  <Music className="w-3 h-3" /> Music ({Math.round((timeline.music_gain ?? 0.22) * 100)}%)
                </span>
                <input
                  type="range"
                  min="0"
                  max="1"
                  step="0.02"
                  value={timeline.music_gain ?? 0.22}
                  onChange={(e) =>
                    setTimeline({ ...timeline, music_gain: Number(e.target.value) })
                  }
                  className="mt-1 w-full accent-fuchsia-500"
                />
              </label>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
              <div className="flex items-center gap-2">
                <select
                  value={timeline.aspect}
                  onChange={(e) =>
                    setTimeline({ ...timeline, aspect: e.target.value as any })
                  }
                  className="bg-zinc-900 border border-white/10 rounded-xl px-2.5 py-1.5 text-xs text-white"
                >
                  <option value="9:16">9:16</option>
                  <option value="16:9">16:9</option>
                  <option value="1:1">1:1</option>
                  <option value="4:5">4:5</option>
                </select>
                <select
                  value={timeline.fps}
                  onChange={(e) =>
                    setTimeline({ ...timeline, fps: Number(e.target.value) })
                  }
                  className="bg-zinc-900 border border-white/10 rounded-xl px-2.5 py-1.5 text-xs text-white"
                >
                  <option value={24}>24 FPS</option>
                  <option value={30}>30 FPS</option>
                  <option value={60}>60 FPS</option>
                </select>
                <label className="flex items-center gap-1.5 text-[11px] text-zinc-400">
                  <input
                    type="checkbox"
                    checked={timeline.burn_subtitles !== false}
                    onChange={(e) =>
                      setTimeline({ ...timeline, burn_subtitles: e.target.checked })
                    }
                    className="accent-fuchsia-500"
                  />
                  Subs
                </label>
              </div>

              <div className="flex items-center gap-2">
                <button
                  onClick={handleExport}
                  disabled={rendering}
                  className="px-4 py-2 rounded-xl bg-fuchsia-600 hover:bg-fuchsia-500 disabled:opacity-50 text-xs font-semibold text-white flex items-center gap-1.5 transition"
                >
                  <RefreshCw
                    className={`w-3.5 h-3.5 ${rendering ? "animate-spin" : ""}`}
                  />
                  {rendering ? "Rendering..." : "Render Cut"}
                </button>
                {videoSrc && (
                  <a
                    href={videoSrc}
                    download={`realzawy_${projectId}.mp4`}
                    className="px-3 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-semibold text-white flex items-center gap-1 transition"
                  >
                    <Download className="w-3.5 h-3.5" /> Export
                  </a>
                )}
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Multi-Track Timeline */}
      <div className="bg-[#090B11] border border-white/[0.09] rounded-3xl p-3.5 space-y-2 shadow-2xl">
        <div className="flex items-center gap-1.5 overflow-x-auto rz-scroll pb-1">
          {timeline.scenes.map((sc, idx) => {
            const len = sceneLength(sc);
            return (
              <button
                key={sc.id}
                onClick={() => setSelectedIdx(idx)}
                style={{ flexGrow: len, minWidth: "120px" }}
                className={`p-2.5 rounded-2xl border text-left transition ${
                  selectedIdx === idx
                    ? "bg-fuchsia-600/25 border-fuchsia-400 text-white"
                    : "bg-white/[0.04] border-white/[0.08] text-zinc-300 hover:bg-white/[0.08]"
                }`}
              >
                <div className="flex items-center justify-between text-[10px] font-mono text-zinc-400">
                  <span>{sc.id}</span>
                  <span>
                    {len.toFixed(1)}s / {sc.transition}
                  </span>
                </div>
                <div className="text-xs font-medium truncate mt-0.5">
                  {sc.subtitle || sc.visual_prompt}
                </div>
              </button>
            );
          })}
        </div>

        <div className="grid grid-cols-2 gap-2 text-[11px] font-mono">
          <div className="px-3 py-1.5 rounded-xl bg-sky-500/10 border border-sky-500/20 text-sky-300 truncate">
            VOICE • {Math.round((timeline.voice_gain ?? 1) * 100)}%
          </div>
          <div className="px-3 py-1.5 rounded-xl bg-amber-500/10 border border-amber-500/20 text-amber-300 truncate">
            MUSIC • {Math.round((timeline.music_gain ?? 0.22) * 100)}% (-14 LUFS)
          </div>
        </div>
      </div>
    </div>
  );
};
