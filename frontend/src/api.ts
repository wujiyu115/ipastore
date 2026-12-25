export type Repo = {
  id: number;
  repo: string;
  is_local: number;
  use_proxy: number;
  enabled: number;
  pattern: string;
  last_ref: string;
  last_error: string;
  checked_at: number;
  event_at: number;
  event_pending: number;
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

export type Telegram = {
  enabled: boolean;
  token_set: boolean;
  api_id: string;
  api_hash_set: boolean;
  use_proxy: boolean;
  users: number[];
  groups: number[];
  channels: number[];
  keywords: string;
  max_mb: number;
  status: string;
  jobs: { id: number; filename: string; size: number; state: string; detail: string; updated_at: number }[];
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
  github_events: {
    enabled: boolean;
    owner: string;
    account_id: string;
    queue_id: string;
    token_set: boolean;
    connected: boolean;
    last_ok: number;
    error: string;
  };
  proxy_url: string;
  proxy_configured: boolean;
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
  addRepo: (repo: string, pattern: string, use_proxy: number) =>
    req<Repo>("/api/repos", { method: "POST", body: JSON.stringify({ repo, pattern, use_proxy }) }),
  updateRepo: (id: number, patch: Partial<Pick<Repo, "enabled" | "pattern" | "use_proxy">>) =>
    req<Repo>(`/api/repos/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteRepo: (id: number) => req<{ ok: boolean }>(`/api/repos/${id}`, { method: "DELETE" }),
  refreshRepo: (id: number) => req<Repo>(`/api/repos/${id}/refresh`, { method: "POST" }),
  refreshAll: () => req<{ repos: Repo[] }>("/api/refresh", { method: "POST" }).then((d) => d.repos),
  telegram: () => req<Telegram>("/api/telegram"),
  saveTelegram: (payload: Record<string, unknown>) =>
    req<Telegram>("/api/telegram", { method: "PUT", body: JSON.stringify(payload) }),
  testTelegram: (payload: Record<string, unknown>) => req<{ username: string }>("/api/telegram/test", {
    method: "POST", body: JSON.stringify(payload),
  }),
  restartTelegram: () => req<{ ok: boolean }>("/api/telegram/restart", { method: "POST" }),
  settings: () => req<Settings>("/api/settings"),
  testProxy: (proxy_url: string) => req<{ ok: boolean }>("/api/settings/test-proxy", {
    method: "POST", body: JSON.stringify({ proxy_url }),
  }),
  saveSettings: (payload: Record<string, unknown>) =>
    req<Settings>("/api/settings", { method: "PUT", body: JSON.stringify(payload) }),
};
