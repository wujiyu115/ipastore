import { useEffect, useRef, useState } from "react";
import { api, Repo, Settings } from "./api";
import { Icon } from "./Icon";

const tabs = ["全部", "已入源", "需关注", "已停用"] as const;
type Tab = typeof tabs[number];
type Panel = "添加仓库" | "上传 IPA" | "设置" | "导入软件源" | "应用详情";

function fmtTime(ts: number) {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" });
}

function fmtSize(bytes: number) {
  if (!bytes) return "—";
  const mb = bytes / 1024 ** 2;
  return mb >= 1024 ? `${(mb / 1024).toFixed(2)} GB` : `${mb.toFixed(1)} MB`;
}

function status(r: Repo) {
  if (!r.enabled) return "已停用";
  if (r.last_error && r.download_key) return "更新异常";
  if (r.last_error) return r.last_error.startsWith("没有可用的 .ipa") ? "无可用包" : "同步失败";
  return r.download_key ? "已入源" : "待同步";
}

function matches(r: Repo, tab: Tab) {
  if (tab === "已入源") return r.enabled && r.download_key;
  if (tab === "需关注") return r.enabled && r.last_error;
  if (tab === "已停用") return !r.enabled;
  return true;
}

function appName(r: Repo) {
  return r.app_name || r.repo.split("/").pop() || r.repo;
}

function Avatar({ repo }: { repo: Repo }) {
  const [failed, setFailed] = useState("");
  return <span className="avatar">{repo.icon_path && repo.download_key !== failed ? (
    <img src={`/icon/${repo.download_key}.png`} alt="" onError={() => setFailed(repo.download_key)} />
  ) : <Icon name="box" size={22} />}</span>;
}

function Modal({ title, close, busy, children }: {
  title: Panel; close: () => void; busy: boolean; children: React.ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return <dialog ref={ref} aria-labelledby="dialog-title" onCancel={(e) => { e.preventDefault(); if (!busy) close(); }}
    onClick={(e) => { if (e.target === ref.current && !busy) close(); }}>
    <div className="modal-body">
      <div className="between"><h2 id="dialog-title">{title}</h2>
        <button className="icon" disabled={busy} onClick={close} aria-label="关闭"><Icon name="close" /></button>
      </div>
      {children}
    </div>
  </dialog>;
}

export default function App() {
  const [theme, setTheme] = useState(document.documentElement.dataset.theme || "light");
  const [repos, setRepos] = useState<Repo[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [tab, setTab] = useState<Tab>("全部");
  const [query, setQuery] = useState("");
  const [panel, setPanel] = useState<Panel | null>(null);
  const [selected, setSelected] = useState<Repo | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const address = useRef<HTMLInputElement>(null);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("theme", theme);
  }, [theme]);
  useEffect(() => {
    Promise.all([api.repos(), api.settings()]).then(([items, config]) => {
      setRepos(items);
      setSettings(config);
    }).catch((e) => setError(`加载失败，${e.message}`));
  }, []);
  useEffect(() => {
    if (!message) return;
    const id = window.setTimeout(() => setMessage(""), 4000);
    return () => window.clearTimeout(id);
  }, [message]);

  const open = (next: Panel | null, repo: Repo | null = null) => {
    setError("");
    setMessage("");
    setFile(null);
    setSelected(repo);
    setPanel(next);
  };

  async function run(action: string, fn: () => Promise<string>) {
    if (busy) return;
    setBusy(action);
    setError("");
    setMessage("");
    try {
      const text = await fn();
      open(null);
      setMessage(text);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  const sourceUrl = `${(settings?.public_base_url || location.origin).replace(/\/+$/, "")}/source.json`;
  const encoded = encodeURIComponent(sourceUrl);
  const keyword = query.trim().toLowerCase();
  const visible = repos.filter((r) => matches(r, tab) &&
    [r.repo, r.app_name, r.bundle_id, r.is_local ? "手动上传" : "GitHub"].some((s) => s.toLowerCase().includes(keyword)));
  const storage = repos.reduce((total, r) => total + r.versions_size, 0);
  const disabled = Boolean(busy);

  async function copySource() {
    try {
      if (navigator.clipboard) await navigator.clipboard.writeText(sourceUrl);
      else {
        address.current?.select();
        if (!document.execCommand("copy")) throw new Error();
      }
      setMessage("已复制源地址");
    } catch {
      address.current?.select();
      setMessage("已选中源地址，请手动复制");
    }
  }

  function refresh(r?: Repo) {
    run(r ? `refresh-${r.id}` : "refresh", async () => {
      if (!r) {
        setRepos(await api.refreshAll());
        return "已完成全部仓库检查";
      }
      const result = await api.refreshRepo(r.id);
      setRepos(await api.repos());
      return `${appName(result)} · ${result.last_error || (r.last_ref === result.last_ref ? "已是最新版本" : "已更新")}`;
    });
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (key: string) => String(data.get(key) ?? "").trim();
    run("save", async () => {
      if (panel === "设置") {
        const payload = Object.fromEntries(data);
        if (!value("github_token")) delete payload.github_token;
        setSettings(await api.saveSettings(payload));
        return "设置已保存";
      }
      let text = "匹配规则已保存";
      if (panel === "添加仓库") {
        await api.addRepo(value("repo"), value("pattern"));
        text = "已添加仓库，点击刷新可立即检查";
      } else if (panel === "上传 IPA") {
        if (!file || !file.name.toLowerCase().endsWith(".ipa")) throw new Error("请选择 .ipa 文件");
        const app = await api.upload(file);
        text = `已上传 ${app.app_name} ${app.version}，${app.enabled ? "已加入软件源" : "当前已停用"}`;
      } else if (selected) await api.updateRepo(selected.id, { pattern: value("pattern") });
      setRepos(await api.repos());
      if (!selected) { setQuery(""); setTab("全部"); }
      return text;
    });
  }

  function manage(r: Repo, remove = false) {
    if (remove && !window.confirm(`确定删除 ${appName(r)} 和全部 ${r.versions_count} 个本地版本？原下载链接将失效。`)) return;
    run("manage", async () => {
      if (remove) await api.deleteRepo(r.id);
      else await api.updateRepo(r.id, { enabled: r.enabled ? 0 : 1 });
      setRepos(await api.repos());
      return `${appName(r)} 已${remove ? "删除" : r.enabled ? "停用" : "启用"}`;
    });
  }

  const themeLabel = theme === "dark" ? "切换浅色模式" : "切换深色模式";
  const feedback = error && <div role="alert">{error}</div>;
  const pattern = <label>产物匹配规则<input name="pattern" defaultValue={selected?.pattern ?? "ipa,ios"} />
    <small>按产物名称匹配关键字，多个关键字用英文逗号分隔。</small></label>;

  return <>
    <header><div className="wrap between">
      <div className="brand"><span><Icon name="layers" size={22} /></span>IPAStore</div>
      <div className="actions">
        <button className="icon" title={themeLabel} aria-label={themeLabel} onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>
          <Icon name={theme === "dark" ? "sun" : "moon"} size={19} />
        </button>
        <button className="plain" onClick={() => open("设置")} disabled={disabled || !settings}><Icon name="settings" />设置</button>
      </div>
    </div></header>
    <main className="wrap">
      <div className="heading between">
        <div><h1>应用管理</h1>
          <div className="summary"><Icon name="clock" size={15} />每 {settings?.poll_minutes || 30} 分钟轮询<span>·</span>已用空间 {fmtSize(storage)}</div>
        </div>
        <div className="actions">
          <button disabled={disabled} onClick={() => open("添加仓库")}><Icon name="plus" />添加仓库</button>
          <button disabled={disabled} className="primary" onClick={() => open("上传 IPA")}><Icon name="upload" />上传 IPA</button>
        </div>
      </div>
      <section className="source" aria-label="软件源">
        <div className="source-label"><Icon name="link" size={18} />源地址</div>
        <input readOnly ref={address} aria-label="源地址" value={sourceUrl} onFocus={(e) => e.currentTarget.select()} />
        <button className="plain" onClick={copySource}><Icon name="copy" size={16} />复制</button>
        <button className="plain import" onClick={() => open("导入软件源")} disabled={disabled}>导入软件源<Icon name="arrow" size={15} /></button>
      </section>
      {!panel && feedback}
      {message && <div className="toast" role="status">{message}</div>}
      <section className="list" aria-label="应用列表">
        <div className="toolbar between">
          <nav aria-label="按状态筛选">{tabs.map((t) => <button key={t} aria-pressed={t === tab} onClick={() => setTab(t)}>
            {t}<span>{repos.filter((r) => matches(r, t)).length}</span>
          </button>)}</nav>
          <div className="actions">
            <label className="search"><Icon name="search" />
              <input type="search" aria-label="搜索应用" placeholder="搜索应用、仓库或 ID" value={query} onChange={(e) => setQuery(e.target.value)} />
            </label>
            <button disabled={disabled} onClick={() => refresh()} aria-busy={busy === "refresh"}><Icon name="refresh" size={16} />{busy === "refresh" ? "刷新中" : "全部刷新"}</button>
          </div>
        </div>
        <div className="grid columns" aria-hidden="true"><span>应用 / 来源</span><span>状态</span><span>版本</span><span>最近动态（北京时间）</span><span>IPA 大小</span><span>操作</span></div>
        {!visible.length && <div className="empty">{!settings ? (error ? "加载失败" : "正在加载…") : !repos.length ? "上传 IPA 或添加 GitHub 仓库即可开始" : "没有符合条件的应用"}</div>}
        {visible.map((r) => {
          const name = appName(r);
          const detail = () => open("应用详情", r);
          const state = status(r);
          return <article className="grid repo" key={r.id}>
            <button className="identity" onClick={detail} disabled={disabled} title={r.bundle_id || r.repo}>
              <Avatar repo={r} />
              <span><strong>{name}</strong><small>{r.is_local ? "手动上传" : r.repo}</small></span>
            </button>
            <div className="state"><button className="badge" data-state={state} disabled={disabled} onClick={detail} title={r.last_error || state}>{state}</button></div>
            <div className="version">{r.version || <span className="no-version">—</span>}{r.build && <small>Build {r.build}</small>}</div>
            <div className="updated">{r.ipa_date ? `更新于 ${fmtTime(r.ipa_date)}` : <span className="muted">{r.checked_at ? `检查于 ${fmtTime(r.checked_at)}` : "等待首次检查"}</span>}</div>
            <div className="size">{fmtSize(r.ipa_size)}</div>
            <div className="actions tools">
              {!!r.download_key && <a className="icon" title="下载 IPA" aria-label={`下载 ${name}`} href={`/dl/${r.download_key}/${encodeURIComponent(name.replace(/\//g, "-"))}.ipa`}><Icon name="download" /></a>}
              {!r.is_local && <button className="icon" disabled={disabled} onClick={() => refresh(r)} aria-busy={busy === `refresh-${r.id}`} title="刷新" aria-label={`刷新 ${name}`}><Icon name="refresh" /></button>}
              <button className="icon" disabled={disabled} title="应用详情与管理" aria-label={`管理 ${name}`} onClick={detail}><Icon name="more" size={19} /></button>
            </div>
          </article>;
        })}
      </section>
    </main>
    {panel && <Modal title={panel} close={() => open(null)} busy={disabled}>
      {panel === "导入软件源" ? <div className="links">
        <a href={`esign://addsource?url=${encoded}`}>添加到轻松签<Icon name="external" /></a>
        <a href={`nsk-sign://addsource?url=${encoded}`}>添加到全能签<Icon name="external" /></a>
        <a href={`wnq-signtool://addsource?url=${encoded}`}>添加到全能签（备用）<Icon name="external" /></a>
        <a href="/source.json" target="_blank" rel="noreferrer">查看源 JSON<Icon name="external" /></a>
      </div> : <form onSubmit={submit}>
        {panel === "添加仓库" && <><label>GitHub 仓库<input required name="repo" placeholder="owner/repo 或完整仓库地址" /></label>{pattern}</>}
        {panel === "上传 IPA" && <>
          <label className="picker"><Icon name="upload" size={26} /><strong>{file ? file.name : "选择 IPA 文件"}</strong>
            <small>{file ? `${fmtSize(file.size)} · 点击重新选择` : "从手机或电脑选择 .ipa 文件"}</small>
            <input type="file" aria-label="选择 IPA 文件" accept=".ipa" required disabled={disabled} onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          </label>
          <small>同一 Bundle ID 的手动包会更新到同一应用，最多保留 {settings?.keep_versions || 3} 个版本。已由 GitHub 管理的应用不会被覆盖。</small>
        </>}
        {selected && <>
          <div className="detail"><Avatar repo={selected} /><div><strong>{appName(selected)}</strong><small>{selected.bundle_id || "暂无 Bundle ID"}</small></div></div>
          {selected.last_error && <div role="alert">
            {selected.last_error.startsWith("没有可用的 .ipa") ? "未找到匹配的 IPA，请检查构建结果、产物有效期和匹配规则。" : selected.last_error}
            {selected.download_key && " 本地版本仍可下载。"}
            {!selected.is_local && <a className="build-link" href={`https://github.com/${selected.repo}/actions`} target="_blank" rel="noreferrer">查看构建记录 <Icon name="external" size={13} /></a>}
          </div>}
          <dl>
            <dt>来源</dt><dd>{selected.is_local ? "手动上传" : <a target="_blank" rel="noreferrer" href={`https://github.com/${selected.repo}`}>{selected.repo} <Icon name="external" size={13} /></a>}</dd>
            {!!selected.ipa_size && <>
              <dt>IPA 大小</dt><dd>{fmtSize(selected.ipa_size)}</dd>
              <dt>最低系统</dt><dd>{selected.min_os ? `iOS ${selected.min_os}` : "—"}</dd>
              <dt>本地版本</dt><dd>{selected.versions_count} 个 · {fmtSize(selected.versions_size)}</dd>
              <dt>更新时间</dt><dd>{fmtTime(selected.ipa_date)}</dd>
            </>}
            {!selected.is_local && <><dt>上次检查</dt><dd>{fmtTime(selected.checked_at)}</dd></>}
          </dl>
          {!selected.is_local && pattern}
        </>}
        {panel === "设置" && settings && <>
          <h3>同步与存储</h3>
          <div className="fields">
            <label>轮询间隔（分钟）<input name="poll_minutes" type="number" min="1" defaultValue={settings.poll_minutes || 30} required /></label>
            <label>每个应用保留版本数<input name="keep_versions" type="number" min="1" defaultValue={settings.keep_versions || 3} required /></label>
          </div>
          <label>GitHub Token（私有仓库必填）<input name="github_token" type="password" autoComplete="new-password" placeholder={settings.github_token_set ? "已设置，留空不修改" : "ghp_... 或 github_pat_..."} /></label>
          {settings.github_token_set && <button type="button" className="danger" disabled={disabled} onClick={() => {
            if (window.confirm("清除 Token 后将无法同步私有仓库，确定清除？")) run("clear", async () => {
              setSettings(await api.saveSettings({ clear_github_token: true }));
              return "Token 已清除";
            });
          }}>清除 Token</button>}
          <h3>软件源信息</h3>
          <label>源名称<input name="source_name" defaultValue={settings.source_name} /></label>
          <label>源标识<input name="source_identifier" defaultValue={settings.source_identifier} /></label>
          <label>源公告<textarea name="source_message" rows={2} defaultValue={settings.source_message} /></label>
          <label>源图标 URL<input name="source_icon" defaultValue={settings.source_icon} /></label>
          <label>对外源地址<input name="public_base_url" defaultValue={settings.public_base_url} placeholder="留空使用当前访问地址" /></label>
        </>}
        {feedback}
        <footer>
          {selected && <>
            <button type="button" disabled={disabled} className="danger" onClick={() => manage(selected, true)}>删除</button>
            <button type="button" disabled={disabled} onClick={() => manage(selected)}>{selected.enabled ? "停用" : "启用"}</button>
          </>}
          {!selected?.is_local && <button className="primary" type="submit" disabled={disabled || (panel === "上传 IPA" && !file)}>
            {panel === "上传 IPA" ? (disabled ? "上传中…" : "确认上传") : panel === "添加仓库" ? "添加仓库" : "保存设置"}
          </button>}
        </footer>
      </form>}
    </Modal>}
  </>;
}
