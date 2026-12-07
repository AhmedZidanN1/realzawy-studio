import React, { useState, useEffect, useCallback } from "react";
import { createRoot } from "react-dom/client";
import { Wand2, SlidersHorizontal, KeyRound, Loader2 } from "lucide-react";
import { CreateTab } from "./CreateTab";
import { EditTab } from "./EditTab";
import {
  apiFetch,
  getAccessKey,
  setAccessKey,
  UnauthorizedError,
  TimelineProject,
} from "./renderer";


const STATUS_WORDS: Record<string, string> = {
  completed: "تم",
  running: "قيد التنفيذ",
  queued: "في الانتظار",
  failed: "لم يكتمل",
};

function statusWord(status?: string) {
  if (!status) return "جاهز";
  return STATUS_WORDS[status] || "جاهز";
}

// The render says which clip it is on. The studio shows that instead of a
// spinner, because fifteen minutes of a spinner looks the same as a hang.
// A render that came back after the process stopped says so here, so the clip
// count starting over is explained instead of looking like the reel restarted
// for no reason. The note is stale once a newer plan has been written.
function latestProgress(
  detail: any,
): { done: number; total: number; resumed: string } | null {
  const logs = Array.isArray(detail?.logs) ? detail.logs : [];
  let resumed = "";
  let planned = -1;
  for (let i = 0; i < logs.length; i += 1) {
    const ev = logs[i]?.event;
    if (ev === "plan_start" || ev === "rerender_start") planned = i;
    if (ev === "resumed" && logs[i]?.meta?.interrupted) {
      resumed = String(logs[i]?.message || "");
    }
  }
  if (planned >= 0) {
    let afterPlan = false;
    for (let i = planned + 1; i < logs.length; i += 1) {
      if (logs[i]?.event === "resumed") afterPlan = true;
    }
    if (!afterPlan) resumed = "";
  }
  for (let i = logs.length - 1; i >= 0; i -= 1) {
    const meta = logs[i]?.meta || {};
    if (logs[i]?.event === "progress" && meta.total > 0) {
      return {
        done: Number(meta.done) || 0,
        total: Number(meta.total) || 0,
        resumed,
      };
    }
  }
  return resumed ? { done: 0, total: 0, resumed } : null;
}

function App() {
  const [tab, setTab] = useState<"create" | "edit">("create");
  const [projects, setProjects] = useState<any[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [activeDetail, setActiveDetail] = useState<any>(null);
  const [unlocked, setUnlocked] = useState<boolean | null>(null);
  const [keyInput, setKeyInput] = useState("");
  const [keyError, setKeyError] = useState("");

  const refreshList = useCallback(async () => {
    try {
      const res = await apiFetch("/api/projects");
      if (!res.ok) return;
      const list = await res.json();
      setProjects(list);
      setUnlocked(true);
      setActiveId((current) => current || (list.length > 0 ? list[0].id : null));
    } catch (err) {
      if (err instanceof UnauthorizedError) setUnlocked(false);
    }
  }, []);

  useEffect(() => {
    refreshList();
    const timer = setInterval(refreshList, 3000);
    return () => clearInterval(timer);
  }, [refreshList]);

  useEffect(() => {
    if (!activeId) return;
    let alive = true;
    const poll = async () => {
      try {
        const res = await apiFetch(`/api/projects/${activeId}`);
        if (res.ok && alive) {
          setActiveDetail(await res.json());
        }
      } catch {
        /* retry on next tick */
      }
    };
    poll();
    const timer = setInterval(poll, 2000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [activeId]);

  const handleCreate = async (
    prompt: string,
    duration: number,
    aspect: string,
    fps: number,
    style: string,
    look: string,
    lookImage: string
  ) => {
    const res = await apiFetch("/api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt,
        duration,
        aspect,
        fps,
        style,
        look,
        look_image: lookImage,
      }),
    });
    const data = await res.json();
    setActiveId(data.id);
    await refreshList();
  };

  const handleRenderTimeline = async (timeline: TimelineProject) => {
    if (!activeId) return;
    await apiFetch(`/api/projects/${activeId}/render`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ timeline }),
    });
    await refreshList();
  };

  const submitKey = async (e: React.FormEvent) => {
    e.preventDefault();
    const candidate = keyInput.trim();
    if (!candidate) return;
    setKeyError("");
    const previous = getAccessKey();
    setAccessKey(candidate);
    try {
      const res = await apiFetch("/api/projects");
      if (res.ok) {
        setUnlocked(true);
        setKeyInput("");
        await refreshList();
        return;
      }
      setKeyError("المفتاح غير صحيح.");
    } catch (err) {
      if (err instanceof UnauthorizedError) setKeyError("المفتاح غير صحيح.");
      else setKeyError("تعذّر الوصول إلى الخادم.");
    }
    setAccessKey(previous);
  };

  if (unlocked === null) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-[#06070A]">
        <Loader2 className="w-6 h-6 text-fuchsia-400 animate-spin" />
      </div>
    );
  }

  if (unlocked === false) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-[#06070A] px-6">
        <form
          onSubmit={submitKey}
          className="w-full max-w-sm bg-white/[0.03] backdrop-blur-2xl border border-white/[0.09] rounded-3xl p-7 space-y-4 shadow-2xl"
        >
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-gradient-to-tr from-fuchsia-600 via-violet-500 to-sky-400 shadow-lg shadow-fuchsia-600/30" />
            <div>
              <div className="text-sm font-bold tracking-[0.14em]">REALZAWY</div>
              <div className="text-[11px] text-zinc-500">دخول خاص للاستوديو</div>
            </div>
          </div>
          <label className="block text-[11px] uppercase tracking-[0.18em] text-zinc-400">
            مفتاح الدخول
          </label>
          <div className="flex items-center gap-2 bg-zinc-900/90 border border-white/10 rounded-xl px-3 py-2">
            <KeyRound className="w-4 h-4 text-zinc-500" />
            <input
              autoFocus
              value={keyInput}
              onChange={(e) => setKeyInput(e.target.value)}
              placeholder="الصق المفتاح هنا"
              className="flex-1 bg-transparent text-sm text-white placeholder-zinc-600 focus:outline-none"
            />
          </div>
          {keyError && <div className="text-[11px] text-rose-400">{keyError}</div>}
          <button
            type="submit"
            className="w-full py-2.5 rounded-xl bg-gradient-to-r from-fuchsia-600 via-violet-600 to-sky-600 text-xs font-semibold text-white hover:brightness-110 transition"
          >
            دخول الاستوديو
          </button>
        </form>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-[#06070A] text-zinc-100 flex flex-col">
      {/* Strictly Two-Tab Header */}
      <header className="h-16 px-6 border-b border-white/[0.07] flex items-center justify-between bg-[#06070A]/80 backdrop-blur-2xl sticky top-0 z-30">
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-xl bg-gradient-to-tr from-fuchsia-600 via-violet-500 to-sky-400 shadow-lg shadow-fuchsia-600/30" />
          <span className="font-bold tracking-[0.14em] text-sm uppercase">
            REALZAWY
          </span>
        </div>

        <nav className="flex items-center bg-white/[0.04] border border-white/[0.09] p-1 rounded-2xl">
          <button
            onClick={() => setTab("create")}
            className={`px-4 py-1.5 rounded-xl text-xs font-semibold flex items-center gap-1.5 transition ${
              tab === "create"
                ? "bg-white text-black shadow"
                : "text-zinc-400 hover:text-white"
            }`}
          >
            <Wand2 className="w-3.5 h-3.5" /> إنشاء
          </button>
          <button
            onClick={() => setTab("edit")}
            className={`px-4 py-1.5 rounded-xl text-xs font-semibold flex items-center gap-1.5 transition ${
              tab === "edit"
                ? "bg-white text-black shadow"
                : "text-zinc-400 hover:text-white"
            }`}
          >
            <SlidersHorizontal className="w-3.5 h-3.5" /> تعديل
          </button>
        </nav>

        <div className="text-[11px] font-mono text-zinc-400">
          {statusWord(activeDetail?.status)}
        </div>
      </header>

      <main className="flex-1 p-5 max-w-[1600px] w-full mx-auto">
        {tab === "create" ? (
          <CreateTab
            projects={projects}
            activeProject={activeDetail}
            progress={latestProgress(activeDetail)}
            onSelectProject={(id) => setActiveId(id)}
            onCreate={handleCreate}
            onOpenInEditor={() => setTab("edit")}
          />
        ) : (
          <EditTab
            projectId={activeId}
            initialTimeline={activeDetail?.timeline || null}
            updatedAt={activeDetail?.updated_at}
            status={activeDetail?.status}
            progress={latestProgress(activeDetail)}
            onRenderTimeline={handleRenderTimeline}
          />
        )}
      </main>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
