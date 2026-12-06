export interface SceneClip {
  id: string;
  duration: number;
  effective_duration?: number;
  visual_prompt: string;
  narration: string;
  subtitle: string;
  motion: string;
  transition: string;
  trim_start: number;
  trim_end: number;
  speed: number;
  image_provider?: string;
  video_provider?: string;
}

export interface TimelineProject {
  title: string;
  aspect: "9:16" | "16:9" | "1:1" | "4:5";
  fps: number;
  music_gain: number;
  voice_gain: number;
  burn_subtitles?: boolean;
  output_url?: string;
  scenes: SceneClip[];
}

export const BACKEND_URL =
  (import.meta as any).env?.VITE_BACKEND_URL || "";

const KEY_STORAGE = "realzawy_access_key";

export function getAccessKey(): string {
  try {
    return localStorage.getItem(KEY_STORAGE) || "";
  } catch {
    return "";
  }
}

export function setAccessKey(key: string) {
  try {
    localStorage.setItem(KEY_STORAGE, key);
  } catch {
    /* storage disabled */
  }
}

export class UnauthorizedError extends Error {}

export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const key = getAccessKey();
  const headers: Record<string, string> = {
    ...(init.headers as Record<string, string> | undefined),
  };
  if (key) headers["x-access-key"] = key;
  const res = await fetch(`${BACKEND_URL}${path}`, { ...init, headers });
  if (res.status === 401) throw new UnauthorizedError("access key required");
  return res;
}

export function mediaUrl(path: string | undefined, cacheBust?: number): string | null {
  if (!path) return null;
  const sep = path.includes("?") ? "&" : "?";
  const key = getAccessKey();
  return `${BACKEND_URL}${path}${sep}v=${cacheBust || 1}${key ? `&key=${encodeURIComponent(key)}` : ""}`;
}

export function evaluateFrameAt(project: TimelineProject, t: number) {
  let cursor = 0;
  for (let i = 0; i < project.scenes.length; i++) {
    const sc = project.scenes[i];
    const len = Math.max(
      0.2,
      ((sc.trim_end ?? sc.duration) - (sc.trim_start ?? 0)) / (sc.speed || 1)
    );
    if (t >= cursor && t < cursor + len) {
      const localT = t - cursor;
      return { scene: sc, index: i, localT, progress: localT / len };
    }
    cursor += len;
  }
  const last = project.scenes[project.scenes.length - 1];
  return last
    ? { scene: last, index: project.scenes.length - 1, localT: 0, progress: 1 }
    : null;
}

export function totalTimelineDuration(project: TimelineProject): number {
  return project.scenes.reduce((acc, sc) => {
    const len = Math.max(
      0.2,
      ((sc.trim_end ?? sc.duration) - (sc.trim_start ?? 0)) / (sc.speed || 1)
    );
    return acc + len;
  }, 0);
}

export function sceneLength(sc: SceneClip): number {
  return Math.max(
    0.2,
    ((sc.trim_end ?? sc.duration) - (sc.trim_start ?? 0)) / (sc.speed || 1)
  );
}
