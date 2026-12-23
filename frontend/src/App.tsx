import { useCallback, useEffect, useState } from "react";
import { api, Repo, Settings } from "./api";

function fmtTime(ts: number): string {
  if (!ts) return "从未";
  return new Date(ts * 1000).toLocaleString();
}

function fmtSize(bytes: number): string {
  if (!bytes) return "-";
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export default function App() {
  const [theme, setTheme] = useState<"dark" | "light">(() => {
    const saved = localStorage.getItem("theme");
    if (saved === "light" || saved === "dark") return saved;
    return window.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark";
  });
  const [repos, setRepos] = useState<Repo[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [repoInput, setRepoInput] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [patternInput, setPatternInput] = useState("ipa,ios");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState<Record<string, string>>({});
  const [tokenInput, setTokenInput] = useState("");

  const load = useCallback(async () => {
    try {
      const [r, s] = await Promise.all([api.repos(), api.settings()]);
      setRepos(r);
      setSettings(s);
      setForm({
        source_name: s.source_name,
        source_identifier: s.source_identifier,
        source_message: s.source_message,
        source_icon: s.source_icon,
        public_base_url: s.public_base_url,
        poll_minutes: s.poll_minutes,
        keep_versions: s.keep_versions,
      });
    } catch (e) {
      setMessage(`加载失败：${(e as Error).message}`);
    }
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("theme", theme);
  }, [theme]);

  useEffect(() => {
    load();
  }, [load]);

  const run = async (fn: () => Promise<void>, ok?: string) => {
    setBusy(true);
    setMessage("");
    try {
      await fn();
      if (ok) setMessage(ok);
    } catch (e) {
      setMessage(`失败：${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const sourceUrl = `${(form.public_base_url || location.origin).replace(/\/+$/, "")}/source.json`;
  const encoded = encodeURIComponent(sourceUrl);

  const addRepo = () =>
    run(async () => {
      if (!repoInput.trim()) throw new Error("请输入 owner/repo");
      await api.addRepo(repoInput.trim(), patternInput.trim());
      setRepoInput("");
      await load();
    }, "已添加，点击「刷新」拉取最新 IPA");

  const upload = (form: HTMLFormElement) => run(async () => {
    if (!file || !file.name.toLowerCase().endsWith(".ipa")) throw new Error("请选择 .ipa 文件");
    setUploading(true);
    try {
      const app = await api.upload(file);
      form.reset();
      setFile(null);
      await load();
      setMessage(`已上传 ${app.app_name} ${app.version}${app.enabled ? "，已加入软件源" : "，当前已停用"}`);
    } finally {
      setUploading(false);
    }
  });

  const refreshRepo = (id: number) =>
    run(async () => {
      await api.refreshRepo(id);
      await load();
    });

  const refreshAll = () =>
    run(async () => {
      await api.refreshAll();
      await load();
    }, "全部刷新完成");

  const saveSettings = () =>
    run(async () => {
      const payload: Record<string, unknown> = { ...form };
      if (tokenInput.trim()) payload.github_token = tokenInput.trim();
      const s = await api.saveSettings(payload);
      setSettings(s);
      setTokenInput("");
      await load();
    }, "设置已保存");

  return (
    <div className="wrap">
      <header>
        <div>
          <h1>IPA 源监控</h1>
          <p className="sub">自动同步 GitHub 构建或手动上传 IPA，生成轻松签 / 全能签可用的软件源</p>
        </div>
        <button className="theme-toggle" onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>
          {theme === "dark" ? "浅色" : "深色"}
        </button>
      </header>

      {message && <div className="notice" role="status">{message}</div>}

      <section className="card">
        <h2>源地址</h2>
        <div className="row">
          <input readOnly value={sourceUrl} onFocus={(e) => e.currentTarget.select()} />
          <button onClick={() => navigator.clipboard?.writeText(sourceUrl)}>复制</button>
        </div>
        <div className="links">
          <a href={`esign://addsource?url=${encoded}`}>添加到轻松签</a>
          <a href={`nsk-sign://addsource?url=${encoded}`}>添加到全能签</a>
          <a href={`wnq-signtool://addsource?url=${encoded}`}>添加到全能签(备用)</a>
          <a href="/source.json" target="_blank" rel="noreferrer">查看 JSON</a>
        </div>
      </section>

      <section className="card">
        <h2>上传 IPA</h2>
        <form className="row" onSubmit={(e) => { e.preventDefault(); upload(e.currentTarget); }}>
          <input type="file" aria-label="选择 IPA 文件" accept=".ipa" disabled={busy}
            onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <button type="submit" disabled={busy || !file}>{uploading ? "上传中…" : "上传 IPA"}</button>
        </form>
        <div className="meta">相同 Bundle ID 的手动上传包归为同一应用，按设置保留历史版本。</div>
      </section>

      <section className="card">
        <h2>应用管理</h2>
        <div className="row">
          <input
            placeholder="owner/repo，例如 wujiyu115/TrailNex"
            value={repoInput}
            onChange={(e) => setRepoInput(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && addRepo()}
          />
          <input
            className="narrow"
            placeholder="产物匹配 ipa,ios"
            value={patternInput}
            onChange={(e) => setPatternInput(e.target.value)}
          />
          <button disabled={busy} onClick={addRepo}>添加</button>
          <button disabled={busy} onClick={refreshAll}>全部刷新</button>
        </div>
        {repos.length === 0 && <p className="empty">还没有应用，上传 IPA 或添加 GitHub 仓库即可开始。</p>}
        {repos.map((r) => (
          <div className="repo" key={r.id}>
            <div className="repo-main">
              <div className="repo-title">
                {r.is_local ? <span>手动上传</span> : (
                  <a href={`https://github.com/${r.repo}`} target="_blank" rel="noreferrer">{r.repo}</a>
                )}
                {r.app_name && (
                  <span className="tag">
                    {r.app_name} {r.version}{r.build ? ` (${r.build})` : ""}
                  </span>
                )}
                {!r.enabled && <span className="tag off">已停用</span>}
              </div>
              <div className="meta">
                {r.bundle_id && <span>{r.bundle_id}</span>}
                {r.ipa_size > 0 && <span>{fmtSize(r.ipa_size)}</span>}
                {r.versions_count > 0 && (
                  <span>保留 {r.versions_count} 个版本 · 共 {fmtSize(r.versions_size)}</span>
                )}
                <span>更新于 {fmtTime(r.ipa_date)}</span>
                {!r.is_local && <span>检查于 {fmtTime(r.checked_at)}</span>}
              </div>
              {r.last_error && <div className="error">{r.last_error}</div>}
            </div>
            <div className="repo-actions">
              {!r.is_local && <>
                <input
                  className="narrow"
                  title="产物名称匹配，逗号分隔"
                  defaultValue={r.pattern}
                  onBlur={(e) =>
                    e.target.value !== r.pattern &&
                    run(async () => {
                      await api.updateRepo(r.id, { pattern: e.target.value });
                      await load();
                    })
                  }
                />
                <button disabled={busy} onClick={() => refreshRepo(r.id)}>刷新</button>
              </>}
              <button
                disabled={busy}
                onClick={() =>
                  run(async () => {
                    await api.updateRepo(r.id, { enabled: r.enabled ? 0 : 1 });
                    await load();
                  })
                }
              >
                {r.enabled ? "停用" : "启用"}
              </button>
              <button
                className="danger"
                disabled={busy}
                onClick={() => run(async () => {
                  if (r.is_local && !window.confirm(`删除 ${r.app_name} 的所有本地版本？`)) return;
                  await api.deleteRepo(r.id);
                  await load();
                })}
              >
                删除
              </button>
            </div>
          </div>
        ))}
      </section>

      <section className="card">
        <h2>设置</h2>
        <label>GitHub Token（私有项目必填，公开项目可留空）</label>
        <div className="row">
          <input
            type="password"
            placeholder={settings?.github_token_set ? "已设置，留空则不修改" : "ghp_... 或 github_pat_..."}
            value={tokenInput}
            onChange={(e) => setTokenInput(e.target.value)}
          />
          {settings?.github_token_set && (
            <button
              className="danger"
              disabled={busy}
              onClick={() => run(async () => {
                const s = await api.saveSettings({ clear_github_token: true });
                setSettings(s);
              }, "Token 已清除")}
            >
              清除 Token
            </button>
          )}
        </div>
        <label>源名称</label>
        <input
          value={form.source_name || ""}
          onChange={(e) => setForm({ ...form, source_name: e.target.value })}
        />
        <label>源标识（identifier）</label>
        <input
          value={form.source_identifier || ""}
          onChange={(e) => setForm({ ...form, source_identifier: e.target.value })}
        />
        <label>源公告（message）</label>
        <textarea
          rows={2}
          value={form.source_message || ""}
          onChange={(e) => setForm({ ...form, source_message: e.target.value })}
        />
        <label>源图标 URL</label>
        <input
          value={form.source_icon || ""}
          onChange={(e) => setForm({ ...form, source_icon: e.target.value })}
        />
        <label>对外源地址（public base URL，留空用当前访问地址）</label>
        <input
          placeholder="https://ipastore.caddy.bestnewbee.com"
          value={form.public_base_url || ""}
          onChange={(e) => setForm({ ...form, public_base_url: e.target.value })}
        />
        <label>轮询间隔（分钟）</label>
        <input
          className="narrow"
          value={form.poll_minutes || ""}
          placeholder="30"
          onChange={(e) => setForm({ ...form, poll_minutes: e.target.value })}
        />
        <label>每个应用保留版本数（超出自动删旧文件，1 = 只留最新）</label>
        <input
          className="narrow"
          value={form.keep_versions || ""}
          placeholder="3"
          onChange={(e) => setForm({ ...form, keep_versions: e.target.value })}
        />
        <div className="row">
          <button disabled={busy} onClick={saveSettings}>保存设置</button>
        </div>
      </section>
    </div>
  );
}
