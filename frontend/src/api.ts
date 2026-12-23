export type Repo = {
  id: number;
  repo: string;
  is_local: number;
  enabled: number;
  pattern: string;
  last_ref: string;
  last_error: string;
  checked_at: number;
  bundle_id: string;
  app_name: string;
  version: string;
  build: string;
  min_os: string;
  icon_path: string;
  ipa_path: string;
  ipa_size: number;
  ipa_date: number;
  download_key: string;
  updated_at: number;
  versions_count: number;
  versions_size: number;
};

export type Settings = {
  source_name: string;
  source_identifier: string;
  source_message: string;
  source_icon: string;
  public_base_url: string;
  poll_minutes: string;
  keep_versions: string;
  github_token_set: boolean;
};

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (!r.ok) {
    let msg = r.statusText;
    try {
      const data = await r.json();
      msg = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? data);
    } catch {
      /* keep statusText */
    }
    throw new Error(msg);
  }
  return r.json() as Promise<T>;
}

export const api = {
  repos: () => req<{ repos: Repo[] }>("/api/repos").then((d) => d.repos),
  upload: (file: File) => req<Repo>("/api/upload", {
    method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file,
  }),
  addRepo: (repo: string, pattern: string) =>
    req<Repo>("/api/repos", { method: "POST", body: JSON.stringify({ repo, pattern }) }),
  updateRepo: (id: number, patch: Partial<Pick<Repo, "enabled" | "pattern">>) =>
    req<Repo>(`/api/repos/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteRepo: (id: number) => req<{ ok: boolean }>(`/api/repos/${id}`, { method: "DELETE" }),
  refreshRepo: (id: number) => req<Repo>(`/api/repos/${id}/refresh`, { method: "POST" }),
  refreshAll: () => req<{ repos: Repo[] }>("/api/refresh", { method: "POST" }).then((d) => d.repos),
  settings: () => req<Settings>("/api/settings"),
  saveSettings: (payload: Record<string, unknown>) =>
    req<Settings>("/api/settings", { method: "PUT", body: JSON.stringify(payload) }),
};
