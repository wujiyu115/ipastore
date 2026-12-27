import { useEffect, useRef, useState } from "react";
import { api, Repo, Settings, Telegram } from "./api";
import { Icon } from "./Icon";

const pageSize = 10;
const tabs = ["全部", "已入源", "需关注", "已停用"] as const;
type Tab = typeof tabs[number];
type Panel = "Telegram" | "添加仓库" | "上传 IPA" | "设置" | "导入软件源" | "应用详情";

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

function sourceName(r: Repo) {
  if (!r.is_local) return "GitHub";
  return r.repo.startsWith("telegram:") ? "Telegram" : "手动上传";
}

function appName(r: Repo) {
  return r.app_name || r.repo.split("/").pop() || r.repo;
}

const nameOrder = new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" });
const sortRules = {
  添加顺序: (a, b) => a.id - b.id,
  最近添加: (a, b) => b.id - a.id,
  最近更新: (a, b) => b.ipa_date - a.ipa_date,
  应用名称: (a, b) => nameOrder.compare(appName(a), appName(b)),
  大包优先: (a, b) => b.ipa_size - a.ipa_size,
  需关注优先: (a, b) => Number(!!matches(b, "需关注")) - Number(!!matches(a, "需关注")),
} satisfies Record<string, (a: Repo, b: Repo) => number>;
const sortOptions = Object.keys(sortRules) as (keyof typeof sortRules)[];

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

const jobLabels: Record<string, string> = {
  queued: "排队中", working: "处理中", waiting: "待确认", confirmed: "已确认", done: "成功", failed: "失败", skipped: "跳过",
};

function telegramPayload(data: FormData) {
  return { ...Object.fromEntries(data), enabled: data.has("enabled"), use_proxy: data.has("use_proxy"),
    clear_token: data.has("clear_token"), clear_api_hash: data.has("clear_api_hash") };
}

function TelegramFields({ disabled, proxy }: { disabled: boolean; proxy?: string }) {
  const [bot, setBot] = useState<Telegram>();
  const [loadError, setLoadError] = useState("");
  const [test, setTest] = useState("");
  const [testing, setTesting] = useState(false);
  useEffect(() => {
    let active = true;
    let timer: number;
    async function refresh() {
      try {
        const data = await api.telegram();
        if (active) { setBot(data); setLoadError(""); }
      } catch (e) {
        if (active) setLoadError((e as Error).message);
      }
      if (active) timer = window.setTimeout(refresh, 5000);
    }
    refresh();
    return () => { active = false; clearTimeout(timer); };
  }, []);
  async function check(form: HTMLFormElement) {
    setTesting(true);
    setTest("连接中…");
    try {
      const me = await api.testTelegram(telegramPayload(new FormData(form)));
      setTest(`已连接 @${me.username}`);
    } catch (e) { setTest((e as Error).message); }
    finally { setTesting(false); }
  }
  if (!bot) return <p role="status">{loadError || "加载中…"}</p>;
  return <>
    <div className="between">
      <label className="proxy-choice"><input type="checkbox" name="enabled" defaultChecked={bot.enabled} />启用机器人收包</label>
      <small role="status">{loadError || bot.status}</small>
    </div>
    <small>内置 Bot API 随机器人启停。应用凭据从 <a href="https://my.telegram.org/apps" target="_blank" rel="noreferrer">my.telegram.org</a> 获取。</small>
    <label>API ID<input name="api_id" inputMode="numeric" defaultValue={bot.api_id} placeholder="应用的数字 ID" onChange={() => setTest("")} /></label>
    <label>API Hash<input name="api_hash" type="password" autoComplete="new-password" onChange={() => setTest("")}
      placeholder={bot.api_hash_set ? "已设置，留空不修改" : "32 位应用密钥"} /></label>
    <label className="proxy-choice"><input type="checkbox" name="use_proxy" defaultChecked={bot.use_proxy} onChange={() => setTest("")} />使用代理
      <small>{proxy ? `Telegram 连接将使用 ${proxy}（支持 HTTP CONNECT 或 SOCKS5）` : "勾选前请在全局设置中填写 HTTP 或 SOCKS5 代理地址。"}</small></label>
    <label htmlFor="bot-token">Bot Token</label>
    <div className="actions proxy-input">
      <input id="bot-token" name="token" type="password" autoComplete="new-password"
        placeholder={bot.token_set ? "已设置，留空不修改" : "从 @BotFather 获取"} onChange={() => setTest("")} />
      <button type="button" disabled={disabled || testing} onClick={(e) => check(e.currentTarget.form!)}>测试连接</button>
    </div>
    {test && <small role="status">{test}</small>}
    {bot.token_set && <label className="proxy-choice"><input type="checkbox" name="clear_token" />保存时清除 Token（请先停用）</label>}
    {bot.api_hash_set && <label className="proxy-choice"><input type="checkbox" name="clear_api_hash" />保存时清除 API Hash（请先停用）</label>}
    <label>用户 ID 白名单<input name="users" defaultValue={bot.users.join(", ")} placeholder="123456789" />
      <small>填写数字 ID，多个用逗号分隔。首位用户接收频道通知并确认版本冲突。</small></label>
    <label>群组 ID（可选）<input name="groups" defaultValue={bot.groups.join(", ")} placeholder="-1001234567890" />
      <small>只接收这些群内白名单用户发送的文件。</small></label>
    <label>信任的频道 ID（可选）<input name="channels" defaultValue={bot.channels.join(", ")} placeholder="-1001234567890" />
      <small>频道消息无法校验个人身份。填入后信任该频道的全部发帖人。</small></label>
    <div className="fields">
      <label>文件名或说明关键词<input name="keywords" defaultValue={bot.keywords} placeholder="逗号分隔，留空不限" /></label>
      <label>单文件上限（MB）<input type="number" name="max_mb" defaultValue={bot.max_mb} min={1} max={4096} required /></label>
    </div>
    <footer>
      {bot.enabled && <button type="button" disabled={disabled || testing} onClick={async () => {
        try { await api.restartTelegram(); setTest("已请求按已保存的配置重启"); }
        catch (e) { setTest((e as Error).message); }
      }}>重启服务</button>}
      <button className="primary" type="submit" disabled={disabled || testing}>保存设置</button>
    </footer>
    <h3>最近收包任务</h3>
    {!bot.jobs.length && <small>暂无任务。发送或转发 .ipa 文件后，任务会显示在这里。</small>}
    {bot.jobs.map((job) => <div className="bot-job" key={job.id}>
      <div className="between"><strong>{job.filename}</strong><span>{jobLabels[job.state]}</span></div>
      <small>{fmtTime(job.updated_at)} · {fmtSize(job.size)}</small>
      {job.detail && <small>{job.detail}</small>}
    </div>)}
  </>;
}

export default function App() {
  const [theme, setTheme] = useState(document.documentElement.dataset.theme || "light");
  const [repos, setRepos] = useState<Repo[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [tab, setTab] = useState<Tab>("全部");
  const [sourceFilter, setSourceFilter] = useState("");
  const [sortBy, setSortBy] = useState(() => {
    const saved = localStorage.getItem("repoSort");
    return sortOptions.find((option) => option === saved) ?? "添加顺序";
  });
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [proxyResult, setProxyResult] = useState("");
  const proxyInput = useRef<HTMLInputElement>(null);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [selectedId, setSelectedId] = useState<number>();
  const selected = repos.find((r) => r.id === selectedId);
  const initialCheck = repos.some((r) => r.enabled && !r.is_local && !r.checked_at);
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
    if (!settings?.github_events.enabled && !initialCheck) return;
    let active = true;
    const id = window.setInterval(async () => {
      if (document.hidden) return;
      try {
        const [items, config] = await Promise.all([api.repos(), api.settings()]);
        if (active) { setRepos(items); setSettings(config); }
      } catch { /* A temporary outage should not discard the current list or form. */ }
    }, 20000);
    return () => { active = false; clearInterval(id); };
  }, [settings?.github_events.enabled, initialCheck]);
  useEffect(() => {
    if (!message) return;
    const id = window.setTimeout(() => setMessage(""), 4000);
    return () => window.clearTimeout(id);
  }, [message]);

  const open = (next: Panel | null, repo: Repo | null = null) => {
    setError("");
    setMessage("");
    setFile(null);
    setProxyResult("");
    setSelectedId(repo?.id);
    setPanel(next);
    if (panel === "Telegram" && !next) {
      api.repos().then(setRepos).catch((e) => setError(`刷新应用失败，${e.message}`));
    }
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
  const filtered = repos.filter((r) => {
    const source = sourceName(r);
    return (!sourceFilter || source === sourceFilter) &&
      [r.repo, r.app_name, r.bundle_id, source].some((s) => s.toLowerCase().includes(keyword));
  });
  const visible = filtered.filter((r) => matches(r, tab)).sort(sortRules[sortBy]);
  const pages = Math.max(1, Math.ceil(visible.length / pageSize));
  const currentPage = Math.min(page, pages);
  const start = (currentPage - 1) * pageSize;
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

  async function testProxy() {
    setBusy("proxy");
    setError("");
    setProxyResult("");
    try {
      await api.testProxy(proxyInput.current?.value.trim() ?? "");
      setProxyResult("已通过代理连接 GitHub");
    } catch (e) {
      setProxyResult((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (key: string) => String(data.get(key) ?? "").trim();
    run("save", async () => {
      if (panel === "Telegram") {
        await api.saveTelegram(telegramPayload(data));
        return "Telegram 设置已保存";
      }
      if (panel === "设置") {
        const { cf_account, cf_queue, cf_token, cf_enabled, cf_clear, ...payload } = Object.fromEntries(data);
        if (!value("github_token")) delete payload.github_token;
        setSettings(await api.saveSettings({ ...payload, github_events: {
          enabled: !!cf_enabled, account_id: cf_account, queue_id: cf_queue, token: cf_token, clear_token: !!cf_clear,
        }}));
        setRepos(await api.repos());
        return "设置已保存";
      }
      const use_proxy = Number(data.has("use_proxy"));
      let text = "监控设置已保存";
      let added: Repo | undefined;
      if (panel === "添加仓库") {
        added = await api.addRepo(value("repo"), value("pattern"), use_proxy);
        text = "已添加仓库，正在后台检查最新版本";
      } else if (panel === "上传 IPA") {
        if (!file || !file.name.toLowerCase().endsWith(".ipa")) throw new Error("请选择 .ipa 文件");
        added = await api.upload(file);
        text = `已上传 ${added.app_name} ${added.version}，${added.enabled ? "已加入软件源" : "当前已停用"}`;
      } else if (selected) await api.updateRepo(selected.id, { pattern: value("pattern"), use_proxy });
      const items = await api.repos();
      setRepos(items);
      if (added) {
        setQuery("");
        setSourceFilter("");
        setTab("全部");
        const index = [...items].sort(sortRules[sortBy]).findIndex((r) => r.id === added.id);
        setPage(Math.floor(Math.max(0, index) / pageSize) + 1);
      }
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

  const events = settings?.github_events;
  const eventDriven = events?.connected && selected && !selected.last_error &&
    selected.repo.split("/")[0].toLowerCase() === events.owner;
  const themeLabel = theme === "dark" ? "切换浅色模式" : "切换深色模式";
  const feedback = error && <div role="alert">{error}</div>;
  const monitorFields = <>
    <label>产物匹配规则<input name="pattern" defaultValue={selected?.pattern ?? "ipa,ios"} />
      <small>按产物名称匹配关键字，多个关键字用英文逗号分隔。</small></label>
    <label className="proxy-choice"><input type="checkbox" name="use_proxy"
      defaultChecked={selected ? !!selected.use_proxy : !!settings?.proxy_url}
      disabled={!settings?.proxy_url && !selected?.use_proxy} />使用代理
      <small>{settings?.proxy_url ? "检查更新和下载 IPA 都通过代理，连接失败时不切换为直连。" : "请先在设置中填写代理地址。"}</small>
    </label>
  </>;

  return <>
    <header><div className="wrap between">
      <div className="brand"><span><Icon name="layers" size={22} /></span>IPAStore</div>
      <div className="actions">
        <button className="icon" title={themeLabel} aria-label={themeLabel} onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>
          <Icon name={theme === "dark" ? "sun" : "moon"} size={19} />
        </button>
        <button className="plain" onClick={() => open("Telegram")} disabled={disabled}>Telegram</button>
        <button className="plain" onClick={() => open("设置")} disabled={disabled || !settings}><Icon name="settings" />设置</button>
      </div>
    </div></header>
    <main className="wrap">
      <div className="heading between">
        <div><h1>应用管理</h1>
          <div className="summary"><Icon name="clock" size={15} />{events?.connected ? "GitHub 事件 + 轮询" : `每 ${settings?.poll_minutes || 30} 分钟轮询`}<span>·</span>已用空间 {fmtSize(storage)}</div>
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
          <nav aria-label="按状态筛选">{tabs.map((t) => <button key={t} aria-pressed={t === tab} onClick={() => { setTab(t); setPage(1); }}>
            {t}<span>{filtered.filter((r) => matches(r, t)).length}</span>
          </button>)}</nav>
          <div className="actions">
            <select aria-label="按来源筛选" value={sourceFilter} onChange={(e) => { setSourceFilter(e.target.value); setPage(1); }}>
              <option value="">全部来源</option>
              <option>GitHub</option>
              <option>Telegram</option>
              <option>手动上传</option>
            </select>
            <select aria-label="应用排序" value={sortBy} onChange={(e) => {
              const option = e.target.value as keyof typeof sortRules;
              setSortBy(option);
              localStorage.setItem("repoSort", option);
              setPage(1);
            }}>
              {sortOptions.map((option) => <option key={option}>{option}</option>)}
            </select>
            <label className="search"><Icon name="search" />
              <input type="search" aria-label="搜索应用" placeholder="搜索应用、仓库或 ID" value={query} onChange={(e) => { setQuery(e.target.value); setPage(1); }} />
            </label>
            <button disabled={disabled} onClick={() => refresh()} aria-busy={busy === "refresh"}><Icon name="refresh" size={16} />{busy === "refresh" ? "刷新中" : "全部刷新"}</button>
          </div>
        </div>
        <div className="grid columns" aria-hidden="true"><span>应用 / 来源</span><span>状态</span><span>版本</span><span>最近动态（北京时间）</span><span>IPA 大小</span><span>操作</span></div>
        {!visible.length && <div className="empty">{!settings ? (error ? "加载失败" : "正在加载…") : !repos.length ? "添加 GitHub 仓库、配置 Telegram 或上传 IPA 即可开始" : "没有符合条件的应用"}</div>}
        {visible.slice(start, start + pageSize).map((r) => {
          const name = appName(r);
          const detail = () => open("应用详情", r);
          const state = status(r);
          return <article className="grid repo" key={r.id}>
            <button className="identity" onClick={detail} disabled={disabled} title={r.bundle_id || r.repo}>
              <Avatar repo={r} />
              <span><strong>{name}</strong><small>{r.is_local ? sourceName(r) : `${r.use_proxy ? "代理" : "直连"} · ${r.repo}`}</small></span>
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
        {pages > 1 && <div className="pagination between" role="navigation" aria-label="应用列表分页">
          <span aria-live="polite">共 {visible.length} 项 · {currentPage} / {pages} 页</span>
          <div className="actions">
            <button disabled={currentPage === 1} onClick={() => setPage(currentPage - 1)}>上一页</button>
            <button disabled={currentPage === pages} onClick={() => setPage(currentPage + 1)}>下一页</button>
          </div>
        </div>}
      </section>
    </main>
    {panel && <Modal title={panel} close={() => open(null)} busy={disabled}>
      {panel === "导入软件源" ? <div className="links">
        <a href={`esign://addsource?url=${encoded}`}>添加到轻松签<Icon name="external" /></a>
        <a href={`nsk-sign://addsource?url=${encoded}`}>添加到全能签<Icon name="external" /></a>
        <a href={`wnq-signtool://addsource?url=${encoded}`}>添加到全能签（备用）<Icon name="external" /></a>
        <a href="/source.json" target="_blank" rel="noreferrer">查看源 JSON<Icon name="external" /></a>
      </div> : <form onSubmit={submit}>
        {panel === "Telegram" && <TelegramFields disabled={disabled} proxy={settings?.proxy_url} />}
        {panel === "添加仓库" && <><label>GitHub 仓库<input required name="repo" placeholder="owner/repo 或完整仓库地址" /></label>{monitorFields}</>}
        {panel === "上传 IPA" && <>
          <label className="picker"><Icon name="upload" size={26} /><strong>{file ? file.name : "选择 IPA 文件"}</strong>
            <small>{file ? `${fmtSize(file.size)} · 点击重新选择` : "从手机或电脑选择 .ipa 文件"}</small>
            <input type="file" aria-label="选择 IPA 文件" accept=".ipa" required disabled={disabled} onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          </label>
          <small>同一 Bundle ID 的手动包会更新到同一应用，最多保留 {settings?.keep_versions || 3} 个版本。已由 GitHub 或 Telegram 管理的应用不会被覆盖。</small>
        </>}
        {selected && <>
          <div className="detail"><Avatar repo={selected} /><div><strong>{appName(selected)}</strong><small>{selected.bundle_id || "暂无 Bundle ID"}</small></div></div>
          {selected.last_error && <div role="alert">
            {selected.last_error.startsWith("没有可用的 .ipa") ? "未找到匹配的 IPA，请检查构建结果、产物有效期和匹配规则。" : selected.last_error}
            {selected.download_key && " 本地版本仍可下载。"}
            {!selected.is_local && <a className="build-link" href={`https://github.com/${selected.repo}/actions`} target="_blank" rel="noreferrer">查看构建记录 <Icon name="external" size={13} /></a>}
          </div>}
          <dl>
            <dt>来源</dt><dd>{selected.is_local ? sourceName(selected) : <a target="_blank" rel="noreferrer" href={`https://github.com/${selected.repo}`}>{selected.repo} <Icon name="external" size={13} /></a>}</dd>
            {!!selected.ipa_size && <>
              <dt>IPA 大小</dt><dd>{fmtSize(selected.ipa_size)}</dd>
              <dt>最低系统</dt><dd>{selected.min_os ? `iOS ${selected.min_os}` : "—"}</dd>
              <dt>本地版本</dt><dd>{selected.versions_count} 个 · {fmtSize(selected.versions_size)}</dd>
              <dt>更新时间</dt><dd>{fmtTime(selected.ipa_date)}</dd>
            </>}
            {!selected.is_local && <>
              <dt>上次检查</dt><dd>{fmtTime(selected.checked_at)}</dd>
              <dt>检查方式</dt><dd>{!selected.enabled ? "已停用" : !selected.checked_at ? "首次检查中" :
                selected.event_pending ? "收到事件，等待检查" : eventDriven ? "GitHub 事件 + 24 小时兜底" : "定时轮询"}</dd>
              {!!selected.event_at && <><dt>上次事件</dt><dd>{fmtTime(selected.event_at)}</dd></>}
            </>}
          </dl>
          {!selected.is_local && monitorFields}
        </>}
        {panel === "设置" && settings && <>
          <h3>同步与存储</h3>
          <div className="fields">
            <label>轮询间隔（分钟）<input name="poll_minutes" type="number" min="1" defaultValue={settings.poll_minutes || 30} required /></label>
            <label>每个应用保留版本数<input name="keep_versions" type="number" min="1" defaultValue={settings.keep_versions || 3} required /></label>
          </div>
          <label htmlFor="proxy-url">代理地址（HTTP / HTTPS / SOCKS5）</label>
          <div className="actions proxy-input">
            <input ref={proxyInput} id="proxy-url" name="proxy_url" type="url" defaultValue={settings.proxy_url}
              placeholder="http://192.168.1.2:7890" readOnly={disabled} onChange={() => setProxyResult("")} />
            <button type="button" disabled={disabled} onClick={testProxy}>{busy === "proxy" ? "测试中…" : "测试连接"}</button>
          </div>
          <small>{settings.proxy_configured ? "可在应用详情中切换代理。清空地址后，启用代理的仓库将无法同步。" : "首次保存地址会为现有 GitHub 仓库开启代理，可在应用详情中单独关闭。"}</small>
          {proxyResult && <div role="status" className="proxy-result">{proxyResult}</div>}
          <label>GitHub Token（私有仓库必填）<input name="github_token" type="password" autoComplete="new-password" placeholder={settings.github_token_set ? "已设置，留空不修改" : "ghp_... 或 github_pat_..."} /></label>
          {settings.github_token_set && <button type="button" className="danger" disabled={disabled} onClick={() => {
            if (window.confirm("清除 Token 后将无法同步私有仓库，确定清除？")) run("clear", async () => {
              setSettings(await api.saveSettings({ clear_github_token: true }));
              return "Token 已清除";
            });
          }}>清除 Token</button>}
          {events && <>
            <h3>GitHub 事件通知</h3>
            <label className="proxy-choice"><input type="checkbox" name="cf_enabled" defaultChecked={events.enabled} />启用 Cloudflare Queues
              <small>每 20 秒拉取一次。{events.owner} 的仓库每 24 小时兜底检查，请确保 GitHub App 已授权。其他仓库、同步报错或队列异常时按常规间隔轮询。</small>
            </label>
            {events.enabled && <small role="status">{events.error || (events.connected ? `队列已连接 · 上次拉取 ${fmtTime(events.last_ok)}` : "等待队列连接")}</small>}
            <label>Cloudflare Account ID<input name="cf_account" defaultValue={events.account_id} placeholder="32 位账户 ID" /></label>
            <label>Queue ID<input name="cf_queue" defaultValue={events.queue_id} placeholder="已开启 HTTP Pull 的专用队列 ID" /></label>
            <label>Cloudflare API Token<input name="cf_token" type="password" autoComplete="new-password"
              placeholder={events.token_set ? "已设置，留空不修改" : "需要队列读取和写入权限"} /></label>
            {events.token_set && <label className="proxy-choice"><input type="checkbox" name="cf_clear" />保存时清除队列 Token（请先停用）</label>}
          </>}
          <h3>软件源信息</h3>
          <label>源名称<input name="source_name" defaultValue={settings.source_name} /></label>
          <label>源标识<input name="source_identifier" defaultValue={settings.source_identifier} /></label>
          <label>源公告<textarea name="source_message" rows={2} defaultValue={settings.source_message} /></label>
          <label>源图标 URL<input name="source_icon" defaultValue={settings.source_icon} /></label>
          <label>对外源地址<input name="public_base_url" defaultValue={settings.public_base_url} placeholder="留空使用当前访问地址" /></label>
        </>}
        {feedback}
        {panel !== "Telegram" && <footer>
          {selected && <>
            <button type="button" disabled={disabled} className="danger" onClick={() => manage(selected, true)}>删除</button>
            <button type="button" disabled={disabled} onClick={() => manage(selected)}>{selected.enabled ? "停用" : "启用"}</button>
          </>}
          {!selected?.is_local && <button className="primary" type="submit" disabled={disabled || (panel === "上传 IPA" && !file)}>
            {panel === "上传 IPA" ? (disabled ? "上传中…" : "确认上传") : panel === "添加仓库" ? "添加仓库" : "保存设置"}
          </button>}
        </footer>}
      </form>}
    </Modal>}
  </>;
}
