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
  progress?: { done: number; total: number; resumed?: string } | null;
  onRenderTimeline: (timeline: TimelineProject) => Promise<void>;
}

const TRANSITIONS = ["none", "fade", "dissolve", "wipeleft", "wiperight", "slideup"];
const TRANSITION_WORDS: Record<string, string> = {
  none: "قطع",
  fade: "تلاشي",
  dissolve: "مزج",
  wipeleft: "مسح لليسار",
  wiperight: "مسح لليمين",
  slideup: "انزلاق لأعلى",
};

const MOTION_WORDS: Record<string, string> = {
  push_in: "تقريب",
  pull_out: "إبعاد",
  pan_right: "تحريك لليمين",
};

const AR_DIGITS = ["٠", "١", "٢", "٣", "٤", "٥", "٦", "٧", "٨", "٩"];

function arNum(n: number) {
  return String(n)
    .split("")
    .map((d) => AR_DIGITS[Number(d)] ?? d)
    .join("");
}

function lengthWord(seconds: number) {
  if (seconds < 4) return "قصيرة";
  if (seconds < 8) return "متوسطة";
  return "طويلة";
}

const MOTIONS = ["push_in", "pull_out", "pan_right"];

export const EditTab: React.FC<EditTabProps> = ({
  projectId,
  initialTimeline,
  updatedAt,
  status,
  progress,
  onRenderTimeline,
}) => {
  const [timeline, setTimeline] = useState<TimelineProject | null>(initialTimeline);
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [playhead, setPlayhead] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [exporting, setExporting] = useState(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);

  // The shell polls the project every couple of seconds and hands down a fresh
  // timeline object each time. Resetting on that identity wiped whatever the
  // person had just typed, so only adopt server state when the project or its
  // saved version actually changes.
  const appliedStamp = useRef<string>("");
  useEffect(() => {
    const stamp = `${projectId || ""}:${updatedAt ?? 0}`;
    if (appliedStamp.current === stamp) return;
    appliedStamp.current = stamp;
    setTimeline(initialTimeline);
  }, [projectId, updatedAt, initialTimeline]);

  if (!timeline || !timeline.scenes?.length) {
    // A render that is still being made has no timeline yet, so this tab used to
    // tell him to go and make one. It says which clip is being made instead.
    if (projectId && (status === "running" || status === "queued")) {
      return (
        <div className="h-[calc(100vh-120px)] flex flex-col items-center justify-center gap-3 border border-white/[0.08] rounded-3xl bg-white/[0.02]">
          <div className="text-sm font-semibold text-white">نجهّز الريل…</div>
          <div className="text-xs text-zinc-400" dir="rtl">
            {progress && progress.total > 0 && progress.done > 0
              ? `المقطع ${arNum(Math.min(progress.done, progress.total))} من ${arNum(progress.total)}`
              : "ما زلنا في البداية."}
          </div>
          {progress && progress.resumed ? (
            <div className="text-[11px] text-amber-200/80" dir="rtl">
              {progress.resumed}
            </div>
          ) : null}
          <div className="text-xs text-zinc-500 text-center max-w-sm" dir="rtl">
            يمكنك إغلاق الصفحة، والعمل يستمر. لو أُعيد تشغيل الخادم في منتصف الريل
            يبدأ العدّ من جديد، والريل المنتهي محفوظ في درايف.
          </div>
        </div>
      );
    }
    return (
      <div className="h-[calc(100vh-120px)] flex items-center justify-center border border-white/[0.08] rounded-3xl bg-white/[0.02] text-zinc-400 text-sm">
        أنشئ فيديو من تبويب الإنشاء أولاً ليظهر على الخط الزمني.
      </div>
    );
  }

  const totalDur = totalTimelineDuration(timeline);
  const activeClip = timeline.scenes[selectedIdx] || timeline.scenes[0];
  const frameEval = evaluateFrameAt(timeline, playhead);
  const rendering = status === "running" || status === "queued" || exporting;

  // Two shots that look alike waste the transition between them: a dissolve
  // over near-identical pictures is invisible and a cut reads as a stumble.
  // The pipeline measures every pair before the stitch and leaves the result
  // on the timeline; this is where a person sees it. It reports, it does not
  // re-cut, because the reel is his and a check that quietly changed the edit
  // would make the output unexplainable.
  const duplicatePairs: Array<{
    prev: string;
    next: string;
    prev_index?: number;
    next_index?: number;
    diff: number;
  }> = ((timeline as any).duplicate_pairs || []).filter(Boolean);

  // If he asked for ten shots and the reel can carry eight, that is his own
  // request not being met, so it is said where he is looking rather than logged.
  const shotsAsked = Number((timeline as any).shots_asked || 0);
  const shotsMade = Number((timeline as any).shots_made || 0);
  const shotsClamped = shotsAsked > 0 && shotsMade > 0 && shotsMade < shotsAsked;

  // Position first, name second: the pipeline records where the pair sits in the
  // reel, and a name can repeat while a position cannot. The fallback keeps the
  // notice honest if it is ever handed an older timeline with names only.
  const clipNumber = (id: string, position?: number) => {
    if (typeof position === "number" && position > 0) return arNum(position);
    const at = timeline.scenes.findIndex((sc) => sc.id === id);
    return at >= 0 ? arNum(at + 1) : "";
  };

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
              <div className="text-xs text-zinc-500">
                {progress && progress.total > 0 && progress.done > 0
                  ? `المقطع ${arNum(Math.min(progress.done, progress.total))} من ${arNum(progress.total)}`
                  : "جارٍ التنفيذ…"}
              </div>
            )}

            {frameEval?.scene?.subtitle && (
              <div className="absolute inset-x-0 bottom-[9%] flex justify-center px-6 pointer-events-none">
                <span className="text-[13px] font-semibold tracking-[0.01em] text-white/95 [text-shadow:0_2px_8px_rgba(0,0,0,0.85),0_0_2px_rgba(0,0,0,0.9)]">
                  {frameEval.scene.subtitle}
                </span>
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
                <Scissors className="w-3.5 h-3.5 text-fuchsia-400" /> قص عند المؤشر
              </button>
            </div>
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
          {(duplicatePairs.length > 0 || shotsClamped) && (
            <div className="rounded-2xl border border-amber-300/25 bg-amber-300/[0.06] px-3 py-2.5 space-y-1">
              {shotsClamped && (
                <div className="text-[11px] leading-relaxed text-amber-100/90">
                  أقصى عدد مقاطع في الريل {arNum(shotsMade)}، وطلبت {arNum(shotsAsked)}.
                </div>
              )}
              {duplicatePairs.map((pair, i) => {
                const at =
                  typeof pair.next_index === "number" && pair.next_index > 0
                    ? pair.next_index - 1
                    : timeline.scenes.findIndex((sc) => sc.id === pair.next);
                const trans =
                  TRANSITION_WORDS[(timeline.scenes[at]?.transition as string) || "fade"] || "انتقال";
                return (
                  <div key={`${pair.prev}-${pair.next}-${i}`} className="text-[11px] leading-relaxed text-amber-100/90">
                    المقطعان {clipNumber(pair.prev, pair.prev_index)} و{clipNumber(pair.next, pair.next_index)} متشابهان جدًا، وانتقال «{trans}» بينهما لن يُرى. بدّل أحدهما أو غيّر زاويته.
                  </div>
                );
              })}
            </div>
          )}
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-[0.2em] text-zinc-400">
              المقطع {arNum(selectedIdx + 1)}
            </span>
            <button
              onClick={() => deleteClip(selectedIdx)}
              className="text-xs text-rose-400 hover:text-rose-300 flex items-center gap-1"
            >
              <Trash2 className="w-3.5 h-3.5" /> حذف
            </button>
          </div>

          <div className="grid grid-cols-3 gap-2">
            <label className="text-[11px] text-zinc-400">
              بداية القص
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
              نهاية القص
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
              السرعة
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
              الانتقال
              <select
                value={activeClip.transition || "fade"}
                onChange={(e) =>
                  updateClip(selectedIdx, { transition: e.target.value })
                }
                className="mt-1 w-full bg-zinc-900/90 border border-white/10 rounded-xl px-2.5 py-1.5 text-xs text-white"
              >
                {TRANSITIONS.map((t) => (
                  <option key={t} value={t}>
                    {TRANSITION_WORDS[t] || t}
                  </option>
                ))}
              </select>
            </label>
            <label className="text-[11px] text-zinc-400">
              الحركة
              <select
                value={activeClip.motion || "push_in"}
                onChange={(e) =>
                  updateClip(selectedIdx, { motion: e.target.value })
                }
                className="mt-1 w-full bg-zinc-900/90 border border-white/10 rounded-xl px-2.5 py-1.5 text-xs text-white"
              >
                {MOTIONS.map((m) => (
                  <option key={m} value={m}>
                    {MOTION_WORDS[m] || m}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <label className="block text-[11px] text-zinc-400">
            <span className="flex items-center gap-1">
              <Type className="w-3 h-3" /> النص على الشاشة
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
              <Sparkles className="w-3 h-3" /> التعليق الصوتي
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

          <div className="pt-3 border-t border-white/[0.07] space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <label className="text-[11px] text-zinc-400">
                <span className="flex items-center gap-1">
                  <Volume2 className="w-3 h-3" /> الصوت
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
                  <Music className="w-3 h-3" /> الموسيقى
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
                  <option value="9:16">ريل</option>
                  <option value="16:9">سينما</option>
                  <option value="1:1">مربع</option>
                  <option value="4:5">طولي</option>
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
                  النص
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
                  {rendering ? "جارٍ التنفيذ…" : "تنفيذ المونتاج"}
                </button>
                {videoSrc && (
                  <a
                    href={videoSrc}
                    download={`realzawy_${projectId}.mp4`}
                    className="px-3 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-semibold text-white flex items-center gap-1 transition"
                  >
                    <Download className="w-3.5 h-3.5" /> تصدير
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
                  <span>اللقطة {arNum(idx + 1)}</span>
                  <span>
                    {lengthWord(len)} · {TRANSITION_WORDS[sc.transition] || sc.transition}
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
            الصوت
          </div>
          <div className="px-3 py-1.5 rounded-xl bg-amber-500/10 border border-amber-500/20 text-amber-300 truncate">
            الموسيقى
          </div>
        </div>
      </div>
    </div>
  );
};
