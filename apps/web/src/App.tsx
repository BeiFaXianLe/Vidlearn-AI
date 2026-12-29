import Extensions from "./Extensions";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, askQa, fmtSize, fmtTime, mergeCues, type Video, type MediaAsset, type Segment, type Collection, type VideoShare } from "./api";
import { mergeDyPage } from "./douyinFavPaging";
import {
  buildShareUrl,
  copyShareUrl,
  legacyCopyToClipboard,
  formatShareExpiry,
  formatShareTime,
  shareState,
  shareStateLabel,
  SHARE_TTL_LABEL,
  type ClipboardLike,
} from "./shareUtils";
import SettingsPage from "./SettingsPage";

function platLabel(p?: string): string {
  return p === "bilibili" ? "B站" : p === "douyin" ? "抖音" : p === "document" ? "文档" : "本地";
}

type View = { name: "home" } | { name: "detail"; id: string } | { name: "tasks" } | { name: "settings" } | { name: "library" };

export default function App() {
  const [view, setView] = useState<View>({ name: "home" });
  const [videos, setVideos] = useState<Video[]>([]);
  const [toast, setToast] = useState("");
  const [importOpen, setImportOpen] = useState(false);
  const [favMode, setFavMode] = useState(false);
  const [favCount, setFavCount] = useState(0);
  const [collections, setCollections] = useState<Collection[]>([]);
  const [tasks, setTasks] = useState<any[]>([]);

  const show = (m: string) => {
    setToast(m);
    window.clearTimeout((show as any)._t);
    (show as any)._t = window.setTimeout(() => setToast(""), 2400);
  };

  async function refresh() {
    try {
      setVideos(await api.listVideos());
      const c = await fetch("/api/favorites/count").then((r) => r.json()).catch(() => null);
      if (c) setFavCount(c.count || 0);
      const col = await api.collections().catch(() => null);
      if (col) setCollections(col.collections || []);
    } catch (e: any) {
      show("加载视频列表失败: " + e.message);
    }
  }
  useEffect(() => {
    refresh();
  }, []);

  // 从其它位置（如导入弹窗）跳转到设置页
  useEffect(() => {
    const go = () => { setImportOpen(false); setView({ name: "settings" }); };
    window.addEventListener("vl:open-settings", go as EventListener);
    return () => window.removeEventListener("vl:open-settings", go as EventListener);
  }, []);

  // 后台任务：全局轮询（供侧边栏徽章 + 任务管理页使用）
  const loadTasks = async () => {
    try {
      const r = await api.tasks(60);
      setTasks(r.tasks || []);
    } catch {}
  };
  useEffect(() => {
    loadTasks();
    const t = window.setInterval(loadTasks, 2500);
    return () => window.clearInterval(t);
  }, []);
  const activeTaskCount = tasks.filter(
    (t) => t.status === "running" || t.status === "queued" || t.status === "paused"
  ).length;
  const openTasks = () => {
    setView({ name: "tasks" });
    window.history.pushState({ name: "tasks" }, "");
  };

  const openDetail = (id: string) => {
    window.history.pushState({ name: "detail", id }, "");
    setView({ name: "detail", id });
  };

  // 支持浏览器/鼠标回退键在「详情 ↔ 首页」之间切换
  useEffect(() => {
    window.history.replaceState({ name: "home" }, "");
    const onPop = (e: PopStateEvent) => {
      const st = e.state as { name?: string; id?: string } | null;
      if (st && st.name === "detail" && st.id) {
        setView({ name: "detail", id: st.id });
      } else {
        setView({ name: "home" });
        refresh();
      }
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <div className="logo">V</div>
          <span>VidLearn AI</span>
        </div>
        <div className="navlabel">工作空间</div>
        <button
          className={"nav" + (view.name === "home" && !favMode ? " active" : "")}
          onClick={() => { setFavMode(false); setView({ name: "home" }); }}
        >
          <span className="ico">▦</span>
          <span className="navtext">视频首页</span>
        </button>
        <button
          className={"nav" + (view.name === "home" && favMode ? " active" : "")}
          onClick={() => { setFavMode(true); setView({ name: "home" }); }}
        >
          <span className="ico">★</span>
          <span className="navtext">我的收藏</span>
          {favCount > 0 && <span className="count">{favCount}</span>}
        </button>
        <button className={"nav" + (view.name === "library" ? " active" : "")} onClick={() => setView({ name: "library" })}>
          <span className="ico">▤</span>
          <span className="navtext">我的知识库</span>
        </button>
        <button className="nav" onClick={() => show("学习记录将在后续版本开放")}>
          <span className="ico">◷</span>
          <span className="navtext">学习记录</span>
        </button>
        <button
          className={"nav" + (view.name === "tasks" ? " active" : "")}
          onClick={openTasks}
        >
          <span className="ico">⇅</span>
          <span className="navtext">任务管理</span>
          {activeTaskCount > 0 && <span className="count">{activeTaskCount}</span>}
        </button>
        <div className="navlabel">管理</div>
        <button
          className={"nav" + (view.name === "settings" ? " active" : "")}
          onClick={() => setView({ name: "settings" })}
        >
          <span className="ico">⚙</span>
          <span className="navtext">设置</span>
        </button>
        <div className="side-bottom">
          <div className="profile">
            <div className="avatar">Y</div>
            <div>
              <b style={{ fontSize: 12 }}>我的学习空间</b>
              <small>本地知识库 · 私有部署</small>
            </div>
          </div>
        </div>
      </aside>

      <main className="main">
        <div className="topbar">
          <div className="crumb">
            工作空间　/　<span>{view.name === "home" ? "视频首页" : view.name === "tasks" ? "任务管理" : view.name === "settings" ? "设置" : view.name === "library" ? "我的知识库" : "学习工作台"}</span>
          </div>
          <div className="top-actions">
            <button className="btn primary" onClick={() => setImportOpen(true)}>
              ＋ 导入资料
            </button>
          </div>
        </div>

        {view.name === "home" ? (
          <Home
            videos={videos}
            favMode={favMode}
            collections={collections}
            activeTaskCount={activeTaskCount}
            onOpen={openDetail}
            onOpenTasks={openTasks}
            onRefresh={refresh}
            show={show}
          />
        ) : view.name === "tasks" ? (
          <TasksPage
            tasks={tasks}
            loadTasks={loadTasks}
            onOpenVideo={openDetail}
            show={show}
          />
        ) : view.name === "settings" ? (
          <SettingsPage show={show} />
        ) : view.name === "library" ? (
          <div className="setmain" style={{maxWidth: 820, margin: "24px auto", padding: "0 20px"}}>
            <Extensions slot="library" manage={() => setView({ name: "settings" })} />
          </div>
        ) : (
          <Detail id={view.id} onBack={() => window.history.back()} show={show} />
        )}
      </main>

      {importOpen && (
        <ImportModal
          onClose={() => setImportOpen(false)}
          onDone={() => {
            setImportOpen(false);
            refresh();
          }}
          show={show}
        />
      )}
      <div className={"toast" + (toast ? " show" : "")}>{toast}</div>
    </div>
  );
}

function Home({
  videos,
  favMode,
  collections,
  activeTaskCount,
  onOpen,
  onOpenTasks,
  onRefresh,
  show,
}: {
  videos: Video[];
  favMode: boolean;
  collections: Collection[];
  activeTaskCount: number;
  onOpen: (id: string) => void;
  onOpenTasks: () => void;
  onRefresh: () => void;
  show: (m: string) => void;
}) {
  const [q, setQ] = useState("");
  const [pf, setPf] = useState("all");
  const [activeCol, setActiveCol] = useState<string>("all");
  const [pickerVideo, setPickerVideo] = useState<Video | null>(null);
  const [storage, setStorage] = useState<any>(null);
  const timerRef = useRef<number | null>(null);

  const colIds = (v: Video) => (v.collection_ids || "").split(",").filter(Boolean);
  const inFav = (v: Video) => colIds(v).length > 0;
  const base = favMode ? videos.filter(inFav) : videos;
  const filtered = base.filter(
    (v) =>
      (pf === "all" || v.platform === pf) &&
      (activeCol === "all" || colIds(v).includes(activeCol)) &&
      (v.title.toLowerCase().includes(q.toLowerCase()) ||
        (v.author || "").toLowerCase().includes(q.toLowerCase()))
  );
  const totalMin = Math.round(videos.reduce((a, v) => a + v.duration_ms, 0) / 60000);

  const loadStorage = async () => {
    try {
      setStorage(await api.storage());
    } catch {}
  };
  useEffect(() => {
    loadStorage();
    timerRef.current = window.setInterval(loadStorage, 2000);
    return () => {
      if (timerRef.current) window.clearInterval(timerRef.current);
    };
  }, []);

  const pct = storage ? storage.used_pct : 0;
  const warnThreshold = storage ? storage.threshold : 85;
  const isWarn = storage ? storage.warn : false;
  const isDanger = storage ? storage.danger : false;

  function openPicker(v: Video, e: React.MouseEvent) {
    e.stopPropagation();
    setPickerVideo(v);
  }

  async function cycleThreshold() {
    if (!storage) return;
    const next = storage.threshold >= 95 ? 80 : storage.threshold + 5;
    try {
      await api.setThreshold(next);
      await loadStorage();
      show(`告警阈值已调整为 ${next}%`);
    } catch {}
  }

  const coverPalette = ["linear-gradient(130deg,#23415e,#6c8da7)", "linear-gradient(130deg,#392d66,#a47ec4)",
    "linear-gradient(130deg,#205d5a,#75aaa0)", "linear-gradient(130deg,#254a81,#6e9cce)",
    "linear-gradient(130deg,#7c3d4f,#ce8d8a)", "linear-gradient(130deg,#755a29,#c7a45e)"];

  return (
    <div className={favMode ? "favmode" : ""}>
      <div className="pagehead">
        <div>
          <div className="eyebrow">YOUR PERSONAL VIDEO LIBRARY</div>
          <h1>把看过的视频，变成自己的知识</h1>
          <p className="sub">集中管理视频内容，用 AI 总结、章节和笔记构建可搜索的知识库。</p>
        </div>
        <button className="btn" onClick={onRefresh}>刷新</button>
      </div>

      <div className="stats">
        <div className="stat"><div className="label">已收录资料</div><strong>{videos.length}</strong><em>本地媒体库</em></div>
        <div className="stat"><div className="label">累计时长</div><strong>{totalMin}m</strong><em>本地保存</em></div>
        <div className="stat"><div className="label">字幕就绪</div><strong>{videos.filter((v) => v.transcript_status === "complete").length}</strong><em>可生成总结</em></div>
        <div className="stat clickable" onClick={onOpenTasks}><span className="goarrow">任务管理 →</span><div className="label">待处理任务</div><strong>{activeTaskCount}</strong><em style={{ color: "var(--orange)" }}>{activeTaskCount ? "处理中" : "暂无排队"}</em></div>
      </div>

      {storage && (
        <div className="storage">
          <div className="scard">
            <div className="sectionline">
              <h2>磁盘容量</h2>
              <span className="muted">
                本地磁盘
                <button className="threshold" onClick={cycleThreshold}>告警阈值 {storage.threshold}%</button>
              </span>
            </div>
            {isWarn && (
              <div className={"storage-warn" + (isDanger ? " danger" : "")}>
                <span>⚠</span>
                <div><b>磁盘使用率 {pct}%</b>，已超过告警阈值 {warnThreshold}%，建议清理旧视频或扩容。</div>
              </div>
            )}
            <div className="sfig">
              <b>{fmtSize(storage.used_bytes)}</b>
              <span className="muted">已用 / 共 {fmtSize(storage.total_bytes)}</span>
              <span className="pct">{pct}% 已用</span>
            </div>
            <div className="sbar">
              <i className="s1" style={{ width: `${Math.min(100, (storage.breakdown.video / storage.used_bytes) * 100 * (pct / 100))}%` }} />
              <i className="s2" style={{ width: `${Math.min(100, (storage.breakdown.subtitle / storage.used_bytes) * 100 * (pct / 100))}%` }} />
              <i className="s3" style={{ width: `${Math.min(100, (storage.breakdown.ai / storage.used_bytes) * 100 * (pct / 100))}%` }} />
              <i className="s4" style={{ width: `${Math.min(100, (storage.breakdown.other / storage.used_bytes) * 100 * (pct / 100))}%` }} />
            </div>
            <div className="slegend">
              <span><i className="sdot" style={{ background: "#536dfe" }} />视频文件 {fmtSize(storage.breakdown.video)}</span>
              <span><i className="sdot" style={{ background: "#8b9bff" }} />字幕与转写 {fmtSize(storage.breakdown.subtitle)}</span>
              <span><i className="sdot" style={{ background: "#b9c3ff" }} />AI 总结与索引 {fmtSize(storage.breakdown.ai)}</span>
              <span><i className="sdot" style={{ background: "#d8dffb" }} />缩略图与其他 {fmtSize(storage.breakdown.other)}</span>
            </div>
            <div className="meta" style={{ marginTop: 13 }}>
              剩余可用 <span>{fmtSize(storage.free_bytes)}</span>　·　空间不足时新导入任务会被暂停
            </div>
          </div>

          <div className="scard">
            <div className="sectionline"><h2>占用空间最多的视频</h2><span className="muted">Top 5</span></div>
            <div className="slist">
              {(storage.top_videos || []).length === 0 && <div className="muted" style={{ padding: "10px 0" }}>暂无媒体文件</div>}
              {(storage.top_videos || []).map((t: any) => {
                const max = storage.top_videos[0]?.size_bytes || 1;
                return (
                  <div key={t.id} className="srow" onClick={() => onOpen(t.id)} style={{ cursor: "pointer" }}>
                    <b title={t.title}>{t.title}</b>
                    <div className="smini"><i style={{ width: `${Math.max(4, (t.size_bytes / max) * 100)}%` }} /></div>
                    <span className="ssize">{fmtSize(t.size_bytes)}</span>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      )}


      {favMode && (
        <div className="chiprow" style={{ marginTop: 4 }}>
          <button className={"chip" + (activeCol === "all" ? " active" : "")} onClick={() => setActiveCol("all")}>
            全部收藏 <b>{videos.filter(inFav).length}</b>
          </button>
          {collections.map((col) => (
            <span key={col.id} className="colwrap">
              <button
                className={"chip" + (activeCol === col.id ? " active" : "")}
                style={{ borderLeft: `3px solid ${col.color || "#536dfe"}` }}
                onClick={() => setActiveCol(col.id)}
              >
                {col.name} <b>{col.count ?? 0}</b>
              </button>
              <button className="coledit" title="重命名" onClick={async () => {
                const name = prompt("重命名收藏夹", col.name);
                if (!name || name === col.name) return;
                try { await api.renameCollection(col.id, name); onRefresh(); show("已重命名"); }
                catch (e: any) { show("重命名失败: " + e.message); }
              }}>✎</button>
              <button className="coledit danger" title="删除收藏夹" onClick={async () => {
                if (!confirm(`删除收藏夹「${col.name}」？视频本身不会被删除。`)) return;
                try {
                  await api.deleteCollection(col.id);
                  if (activeCol === col.id) setActiveCol("all");
                  onRefresh(); show("已删除收藏夹");
                } catch (e: any) { show("删除失败: " + e.message); }
              }}>×</button>
            </span>
          ))}
          <button className="chip" onClick={async () => {
            const name = prompt("新建收藏夹名称");
            if (!name) return;
            try { const r = await api.createCollection(name); onRefresh(); setActiveCol(r.collection.id); show("已创建：" + name); }
            catch (e: any) { show("创建失败: " + e.message); }
          }}>＋ 新建收藏夹</button>
        </div>
      )}

      <div className="sectionline" style={favMode ? { marginTop: 0 } : undefined}>
        <h2>{favMode ? "我的收藏" : "我的视频"}</h2>
        <span className="muted">共 {filtered.length} 个</span>
      </div>
      <div className="toolbar">
        <div className="search">
          <span>⌕</span>
          <input placeholder="搜索视频标题、作者..." value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        {["all", "bilibili", "douyin", "local", "document"].map((p) => (
          <button key={p} className={"chip" + (pf === p ? " selected" : "")} onClick={() => setPf(p)}>
            {p === "all" ? "全部" : p === "bilibili" ? "B站" : p === "douyin" ? "抖音" : p === "document" ? "文档" : "本地"}
          </button>
        ))}
      </div>

      {filtered.length === 0 ? (
        <div className="empty">{favMode ? "还没有收藏的视频。在卡片右上角点 ☆ 收藏。" : "还没有资料。点击右上角「导入资料」开始。"}</div>
      ) : (
        <div className="grid">
          {filtered.map((v, i) => (
            <article key={v.id} className={"video-card" + (v.favorite ? " faved" : "")} onClick={() => onOpen(v.id)}>
              <div className="cover" style={{ background: coverPalette[i % coverPalette.length] }}>
                <span className="platform">{platLabel(v.platform)}</span>
                <span>{v.title.slice(0, 28)}</span>
                <span className="duration">{v.platform === "document" ? "文档" : fmtTime(v.duration_ms)}</span>
                <button
                  className={"favbtn" + (v.favorite ? " on" : "")}
                  title={v.favorite ? "取消收藏" : "加入收藏"}
                  onClick={(e) => openPicker(v, e)}
                >
                  {v.favorite ? "★" : "☆"}
                </button>
              </div>
              <div className="cardbody">
                <h3>{v.title}</h3>
                <div className="meta">
                  {v.platform === "document" ? "本地文档" : (v.author || "未知作者")}
                  {v.platform !== "document" && <>　·　{fmtTime(v.duration_ms)}</>}
                  {v.size_bytes ? `　·　${fmtSize(v.size_bytes)}` : ""}
                </div>
                <div className="tags">
                  {v.platform === "document" ? (
                    <span className="tag ai">文档 已解析</span>
                  ) : (
                    <span className={"tag" + (v.transcript_status === "complete" ? " ai" : " warn")}>
                      字幕 {v.transcript_status}
                    </span>
                  )}
                  {v.platform !== "document" && <span className="tag">媒体 {v.media_status}</span>}
                </div>
              </div>
              <button
                className="card-del"
                title="删除视频"
                onClick={async (e) => {
                  e.stopPropagation();
                  if (!confirm(`确定删除「${v.title}」？将同时删除本地媒体与知识资产。`)) return;
                  try {
                    await api.deleteVideo(v.id, true, true);
                    onRefresh();
                  } catch (err: any) {
                    alert("删除失败: " + err.message);
                  }
                }}
              >
                ×
              </button>
            </article>
          ))}
        </div>
      )}

      {pickerVideo && (
        <CollectionPicker
          video={pickerVideo}
          collections={collections}
          onClose={() => setPickerVideo(null)}
          onChanged={async () => { await onRefresh(); }}
          show={show}
        />
      )}
    </div>
  );
}

function Detail({ id, onBack, show }: { id: string; onBack: () => void; show: (m: string) => void }) {
  const [data, setData] = useState<any>(null);
  const [tab, setTab] = useState<"summary" | "chapters" | "qa" | "notes">("summary");
  const [summary, setSummary] = useState<any>(null);
  const [chapters, setChapters] = useState<any[]>([]);
  const [points, setPoints] = useState<any[]>([]);
  const [segments, setSegments] = useState<Segment[]>([]);
  const [busy, setBusy] = useState("");
  const [asrBusy, setAsrBusy] = useState(false);
  const [asrStage, setAsrStage] = useState("");
  const [punctBusy, setPunctBusy] = useState(false);
  const [punctStage, setPunctStage] = useState("");
  const [qaMsgs, setQaMsgs] = useState<any[]>([
    { role: "bot", text: "你好，我已经看完了这段视频。可以问我里面的概念、配置细节，或让我对比不同方案——回答会附上对应时间点，点一下就能跳到原片。" },
  ]);
  const [qaInput, setQaInput] = useState("");
  const [qaBusy, setQaBusy] = useState(false);
  const qaListRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (qaListRef.current) qaListRef.current.scrollTop = qaListRef.current.scrollHeight;
  }, [qaMsgs]);
  const videoRef = useRef<HTMLVideoElement>(null);
  const [now, setNow] = useState(0);
  const [note, setNote] = useState("");
  const [reimportBusy, setReimportBusy] = useState(false);
  const [reimportStage, setReimportStage] = useState("");
  const [mediaError, setMediaError] = useState(false);
  // ---- 字幕校准（S9）----
  const [qc, setQc] = useState<any>(null);
  const [calibBusy, setCalibBusy] = useState(false);
  const [calibStage, setCalibStage] = useState("");
  const [changes, setChanges] = useState<any[]>([]);
  const [reviewOpen, setReviewOpen] = useState(false);
  const [glossOpen, setGlossOpen] = useState(false);
  const [glossTerms, setGlossTerms] = useState<any[]>([]);
  const [useLlm, setUseLlm] = useState(true);
  const [useAlign, setUseAlign] = useState(true);
  const [menuOpen, setMenuOpen] = useState(false);
  const [replaceOpen, setReplaceOpen] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const [expandedChapter, setExpandedChapter] = useState<string | null>(null);
  const [chipsCollapsed, setChipsCollapsed] = useState(false);
  const [chapterUiLoadedFor, setChapterUiLoadedFor] = useState<string | null>(null);
  const prevActiveChapterRef = useRef(-1);

  async function loadDetail() {
    try {
      const d = await api.detail(id);
      setData(d);
      setMediaError(false);
      // 字幕取全量（detail 接口只返回前 200 条做摘要）
      try {
        const all = await api.transcript(id);
        setSegments(all || []);
      } catch {
        setSegments(d.segments || []);
      }
      const [s, c, p] = await Promise.all([
        fetch(`/api/videos/${id}/summary`).then((r) => r.json()).catch(() => null),
        fetch(`/api/videos/${id}/chapters`).then((r) => r.json()).catch(() => null),
        fetch(`/api/videos/${id}/knowledge-points`).then((r) => r.json()).catch(() => null),
      ]);
      setSummary(s?.summary || null);
      setChapters(c?.chapters || []);
      setPoints(p?.knowledge_points || []);
      setNote(localStorage.getItem("note:" + id) || "");
      fetch(`/api/videos/${id}/subtitle-qc`).then((r) => r.json()).then(setQc).catch(() => {});
    } catch (e: any) {
      show("加载详情失败: " + e.message);
    }
  }

  useEffect(() => {
    loadDetail();
  }, [id]);

  useEffect(() => {
    setChapterUiLoadedFor(null);
    prevActiveChapterRef.current = -1;
    try {
      const raw = localStorage.getItem("chapters-ui:" + id);
      const saved = raw ? JSON.parse(raw) : null;
      setExpandedChapter(typeof saved?.expandedChapter === "string" ? saved.expandedChapter : null);
      setChipsCollapsed(!!saved?.chipsCollapsed);
    } catch {
      setExpandedChapter(null);
      setChipsCollapsed(false);
    }
    setChapterUiLoadedFor(id);
  }, [id]);

  useEffect(() => {
    if (chapterUiLoadedFor !== id) return;
    try {
      localStorage.setItem("chapters-ui:" + id, JSON.stringify({ expandedChapter, chipsCollapsed }));
    } catch {}
  }, [id, expandedChapter, chipsCollapsed, chapterUiLoadedFor]);

  async function loadQC() {
    try {
      const r = await fetch(`/api/videos/${id}/subtitle-qc`).then((x) => x.json());
      setQc(r);
    } catch {}
  }

  async function runCalibrate() {
    if (calibBusy) return;
    setCalibBusy(true);
    setCalibStage("提交校准任务…");
    try {
      const r = await fetch(`/api/videos/${id}/calibrate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ do_llm: useLlm, do_align: useAlign }),
      }).then((x) => x.json());
      if (!r.task_id) throw new Error(r.detail || "提交失败");
      for (let i = 0; i < 1200; i++) {
        await new Promise((res) => setTimeout(res, 700));
        const t = await fetch(`/api/tasks/${r.task_id}`).then((x) => x.json());
        setCalibStage(t.stage || "");
        if (t.status === "done") {
          show(`校准完成：${t.result?.changes ?? 0} 处修改，质量 ${t.result?.qc_before ?? "?"} → ${t.result?.qc_after ?? "?"}`);
          await loadDetail();
          await loadQC();
          const ch = await fetch(`/api/videos/${id}/caption-changes`).then((x) => x.json());
          setChanges(ch.changes || []);
          setReviewOpen(true);
          break;
        }
        if (t.status === "error") throw new Error(t.error?.message || "校准失败");
      }
    } catch (e: any) {
      show("校准失败: " + e.message);
    } finally {
      setCalibBusy(false);
      setCalibStage("");
    }
  }

  async function openReview() {
    try {
      const ch = await fetch(`/api/videos/${id}/caption-changes`).then((x) => x.json());
      setChanges(ch.changes || []);
      setReviewOpen(true);
    } catch (e: any) {
      show("读取变更失败: " + e.message);
    }
  }

  async function revertCalibration(captionId: string) {
    if (!confirm("撤销后该视频将回退到校准前的字幕。确定？")) return;
    try {
      await fetch(`/api/videos/${id}/captions/${captionId}`, { method: "DELETE" });
      show("已撤销校准");
      setReviewOpen(false);
      await loadDetail();
      await loadQC();
    } catch (e: any) {
      show("撤销失败: " + e.message);
    }
  }

  async function openGlossary() {
    try {
      const r = await fetch(`/api/glossary?video_id=${id}`).then((x) => x.json());
      setGlossTerms(r.terms || []);
      setGlossOpen(true);
    } catch (e: any) {
      show("读取术语表失败: " + e.message);
    }
  }

  async function extractTerms() {
    try {
      const r = await fetch(`/api/glossary/extract`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ video_id: id, save: true, scope: "video" }),
      }).then((x) => x.json());
      show(`已抽取 ${r.saved?.length ?? 0} 个候选术语，请核对`);
      await openGlossary();
    } catch (e: any) {
      show("抽取失败: " + e.message);
    }
  }

  // 媒体资产按创建时间升序返回，取最新一条（重新导入后旧资产仍在）
  const media: MediaAsset | undefined = data?.media_assets?.length
    ? data.media_assets[data.media_assets.length - 1]
    : undefined;
  const lastSave = useRef(0);
  const [startAt, setStartAt] = useState(0);

  useEffect(() => {
    (async () => {
      try {
        const p = await api.getProgress(id);
        if (p?.progress?.position_ms) setStartAt(p.progress.position_ms);
      } catch {}
    })();
  }, [id]);

  const onLoadedMeta = (e: React.SyntheticEvent<HTMLVideoElement>) => {
    const v = e.currentTarget;
    if (startAt > 0 && startAt < (v.duration * 1000) - 3000) v.currentTime = startAt / 1000;
  };

  const onTimeUpdate = (e: React.SyntheticEvent<HTMLVideoElement>) => {
    const v = e.currentTarget;
    setNow(v.currentTime * 1000);
    const t = Date.now();
    if (t - lastSave.current > 5000) {
      lastSave.current = t;
      api.saveProgress(id, Math.round(v.currentTime * 1000), Math.round((v.duration || 0) * 1000)).catch(() => {});
    }
  };

  const activeIdx = useMemo(() => {
    let idx = -1;
    for (let i = 0; i < segments.length; i++) {
      if (segments[i].start_ms <= now && now < segments[i].end_ms) idx = i;
    }
    return idx;
  }, [now, segments]);

  // 展示用：逐句合并成段（库中仍保留细粒度，用于精确定位）
  const paragraphs = useMemo(() => mergeCues(segments), [segments]);
  const activePara = useMemo(() => {
    let idx = -1;
    for (let i = 0; i < paragraphs.length; i++) {
      if (paragraphs[i].start_ms <= now && now < paragraphs[i].end_ms) idx = i;
    }
    return idx;
  }, [now, paragraphs]);

  // 章节分组：把字幕按章节切分（无章节时整段归入第一组）
  const chapterGroups = useMemo(() => {
    if (!paragraphs.length) return [];
    if (!chapters.length) {
      return [{ id: "all", title: "全部字幕", start_ms: paragraphs[0].start_ms, cues: paragraphs }];
    }
    const sorted = [...chapters]
      .filter((c: any) => c.start_ms != null)
      .sort((a: any, b: any) => a.start_ms - b.start_ms);
    if (!sorted.length) {
      return [{ id: "all", title: "全部字幕", start_ms: paragraphs[0].start_ms, cues: paragraphs }];
    }
    const groups: any[] = [];
    sorted.forEach((ch: any, i: number) => {
      const next = sorted[i + 1];
      const end = next ? next.start_ms : Infinity;
      const cues = paragraphs.filter((p) => p.start_ms >= ch.start_ms && p.start_ms < end);
      groups.push({ id: ch.id, title: ch.title, start_ms: ch.start_ms, cues });
    });
    // 早于第一个章节的字幕并入首章
    if (groups.length && paragraphs.some((p) => p.start_ms < groups[0].start_ms)) {
      const head = paragraphs.filter((p) => p.start_ms < groups[0].start_ms);
      groups[0] = { ...groups[0], cues: [...head, ...groups[0].cues] };
    }
    return groups;
  }, [chapters, paragraphs]);

  // 当前播放位置对应的章节
  const activeChapter = useMemo(() => {
    let idx = -1;
    for (let i = 0; i < chapterGroups.length; i++) {
      const g = chapterGroups[i];
      const next = chapterGroups[i + 1];
      if (now >= g.start_ms && (next ? now < next.start_ms : true)) idx = i;
    }
    return idx;
  }, [now, chapterGroups]);

  // 章节折叠：按起始时间作稳定键（章节 id 可能缺失）
  const chapterKey = (g: any) => String(g.start_ms);
  const autoChapterKey = activeChapter >= 0 && chapterGroups[activeChapter]
    ? chapterKey(chapterGroups[activeChapter])
    : chapterGroups[0] ? chapterKey(chapterGroups[0]) : null;
  const storedKeyValid = expandedChapter !== null && expandedChapter !== "" && chapterGroups.some((g) => chapterKey(g) === expandedChapter);
  const visibleExpandedKey = expandedChapter === null || (expandedChapter !== null && expandedChapter !== "" && !storedKeyValid)
    ? autoChapterKey
    : expandedChapter;
  const isChapterOpen = (g: any) => visibleExpandedKey === chapterKey(g);

  const toggleChapter = (g: any) => {
    setExpandedChapter((prev) => {
      const current = prev === null ? autoChapterKey : prev;
      return current === chapterKey(g) ? "" : chapterKey(g);
    });
  };

  // 播放进入新章节时，只展开当前章节
  useEffect(() => {
    if (chapterUiLoadedFor !== id || activeChapter < 0) return;
    if (prevActiveChapterRef.current === -1) { prevActiveChapterRef.current = activeChapter; return; }
    if (prevActiveChapterRef.current !== activeChapter) {
      prevActiveChapterRef.current = activeChapter;
      setExpandedChapter(null);
    }
  }, [activeChapter, chapterUiLoadedFor, id]);

  // 点击章节：跳转视频 + 滚动到对应字幕块
  const jumpChapter = (gi: number) => {
    const g = chapterGroups[gi];
    if (!g) return;
    setExpandedChapter(chapterKey(g));
    seek(g.start_ms);
    const el = document.getElementById("tsec-" + gi);
    if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const seek = (ms: number | null) => {
    if (ms == null || !videoRef.current) return;
    videoRef.current.currentTime = ms / 1000;
    videoRef.current.play().catch(() => {});
  };

  async function runAsr() {
    setAsrBusy(true);
    setAsrStage("提交 ASR 任务…");
    try {
      const r = await api.runAsr(id);
      if (!r.task_id) throw new Error(r.detail || "提交失败");
      const taskId = r.task_id;
      for (;;) {
        await new Promise((res) => setTimeout(res, 1000));
        const t = await api.getTask(taskId);
        setAsrStage(`${t.stage || ""} ${t.progress || 0}%`);
        if (t.status === "done") {
          show(`字幕已生成：${t.result?.asr?.cues ?? 0} 段`);
          const segs = await api.transcript(id);
          setSegments(segs);
          setAsrBusy(false);
          return;
        }
        if (t.status === "error") {
          throw new Error(t.error?.message || "ASR 失败");
        }
      }
    } catch (e: any) {
      show("ASR 失败: " + e.message);
      setAsrBusy(false);
    }
  }

  async function runPunctuate() {
    setPunctBusy(true);
    setPunctStage("提交标点恢复任务…");
    try {
      const r = await api.punctuate(id);
      if (!r.task_id) throw new Error(r.detail || "提交失败");
      const taskId = r.task_id;
      for (;;) {
        await new Promise((res) => setTimeout(res, 1000));
        const t = await api.getTask(taskId);
        setPunctStage(`${t.stage || ""} ${t.progress || 0}%`);
        if (t.status === "done") {
          show(`标点已补齐：${t.result?.changed}/${t.result?.total} 条`);
          const segs = await api.transcript(id);
          setSegments(segs);
          try { const q = await fetch(`/api/videos/${id}/subtitle-qc`).then((x) => x.json()); setQc(q); } catch {}
          setPunctBusy(false);
          return;
        }
        if (t.status === "error") {
          throw new Error(t.error?.message || "标点恢复失败");
        }
      }
    } catch (e: any) {
      show("标点恢复失败: " + e.message);
      setPunctBusy(false);
    }
  }

  // 生成章节 + 补标点 合为一步：若当前是未标点的 ASR 轨，先补标点再生成章节
  // 判断字幕是否基本没有标点（用于生成章节前自动补标点）
  function needsPunctuation(cues: Segment[]): boolean {
    if (!cues.length) return false;
    const punct = /[，。！？、；：,.!?;:]/;
    const withP = cues.filter((c) => punct.test(c.text || "")).length;
    return withP / cues.length < 0.3;
  }

  async function generateChaptersAndPunct() {
    if (busy || punctBusy) return;
    try {
      // 只要当前字幕基本没标点，就先补标点，再生成章节（无论来源）
      if (segments.length > 0 && needsPunctuation(segments)) {
        await runPunctuate();          // 内部会刷新 segments / qc
      }
      await analyze("chapters");
    } catch (e: any) {
      show("生成章节失败: " + e.message);
    }
  }

  async function reimport() {
    if (reimportBusy) return;
    setReimportBusy(true);
    setReimportStage("提交重新导入任务…");
    try {
      const r = await api.reimportVideo(id);
      if (!r.task_id) throw new Error(r.detail || "提交失败");
      for (;;) {
        await new Promise((res) => setTimeout(res, 1000));
        const t = await api.getTask(r.task_id);
        setReimportStage(`${t.stage || ""} ${t.progress || 0}%`);
        if (t.status === "done") {
          show("重新导入完成");
          await loadDetail();
          setReimportBusy(false);
          setReimportStage("");
          return;
        }
        if (t.status === "error") throw new Error(t.error?.message || "重新导入失败");
      }
    } catch (e: any) {
      show("重新导入失败: " + e.message);
      setReimportBusy(false);
    }
  }

  async function ask(question?: string) {
    const q = (question ?? qaInput).trim();
    if (!q || qaBusy) return;
    setQaInput("");
    setQaBusy(true);
    setQaMsgs((prev) => [...prev, { role: "me", text: q }, { role: "bot", text: "", streaming: true }]);
    try {
      let acc = "";
      const citations = await askQa(id, q, (delta) => {
        acc += delta;
        setQaMsgs((prev) => {
          const next = [...prev];
          // 更新最后一条 bot 消息
          for (let i = next.length - 1; i >= 0; i--) {
            if (next[i].role === "bot" && next[i].streaming) {
              next[i] = { ...next[i], text: acc };
              break;
            }
          }
          return next;
        });
      });
      setQaMsgs((prev) => {
        const next = [...prev];
        for (let i = next.length - 1; i >= 0; i--) {
          if (next[i].role === "bot" && next[i].streaming) {
            next[i] = { role: "bot", text: acc || "（没有返回内容）", citations };
            break;
          }
        }
        return next;
      });
    } catch (e: any) {
      setQaMsgs((prev) => {
        const next = [...prev];
        for (let i = next.length - 1; i >= 0; i--) {
          if (next[i].role === "bot" && next[i].streaming) {
            next[i] = { role: "bot", text: "回答失败：" + e.message, error: true };
            break;
          }
        }
        return next;
      });
    } finally {
      setQaBusy(false);
    }
  }

  function renderAnswerText(text: string) {
    // 把【mm:ss】渲染为可点击时间点
    const parts: any[] = [];
    const re = /【(\d{1,3}):([0-5]\d)】/g;
    let last = 0, m: RegExpExecArray | null, key = 0;
    while ((m = re.exec(text))) {
      if (m.index > last) parts.push(text.slice(last, m.index));
      const ms = (parseInt(m[1]) * 60 + parseInt(m[2])) * 1000;
      parts.push(
        <button key={"c" + key++} className="cite" onClick={() => seek(ms)}>{m[1]}:{m[2]}</button>
      );
      last = m.index + m[0].length;
    }
    if (last < text.length) parts.push(text.slice(last));
    return parts;
  }

  async function analyze(kind: "summary" | "chapters" | "points") {    setBusy(kind);
    try {
      const url =
        kind === "summary" ? "/api/analysis/summary" : kind === "chapters" ? "/api/analysis/chapters" : "/api/analysis/points";
      const body = kind === "summary" ? { video_id: id, mode: "deep", content_scope: data?.video?.content_scope || "unknown" } : { video_id: id };
      const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const j = await r.json();
      if (!r.ok) throw new Error(j.detail || "分析失败");
      if (kind === "summary") setSummary(j.summary);
      if (kind === "chapters") setChapters(j.chapters);
      if (kind === "points") setPoints(j.knowledge_points);
      show("生成完成");
    } catch (e: any) {
      show("生成失败: " + e.message + "（需配置 LLM API Key）");
    } finally {
      setBusy("");
    }
  }

  if (data?.video?.platform === "document") {
    return <DocumentDetail id={id} onBack={onBack} show={show} />;
  }

  return (
    <>
      <div className="detail-head">
        <button className="back" onClick={onBack}>
          ← 返回视频库
        </button>
        <span className="detail-title">{data?.video?.title || "加载中..."}</span>
        <span className="detail-meta">
          {platLabel(data?.video?.platform)} · {fmtTime(data?.video?.duration_ms || 0)}
        </span>
      </div>

      <div className="workspace">
        <div className="leftcol">
          <div className="player">
            {media && !mediaError ? (
              <video
                ref={videoRef}
                controls
                src={api.mediaUrl(id, media.id)}
                onLoadedMetadata={onLoadedMeta}
                onTimeUpdate={onTimeUpdate}
                onError={() => setMediaError(true)}
              />
            ) : (
              <div className="player-empty" style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 12 }}>
                <div>{media ? "本地媒体文件已失效，无法播放" : "暂无本地媒体，无法本地播放"}</div>
                <button className="btn soft" disabled={reimportBusy} onClick={reimport}>
                  {reimportBusy ? <span className="spin" /> : "重新导入"}
                </button>
                {reimportBusy && reimportStage && <div className="meta">{reimportStage}</div>}
              </div>
            )}
          </div>
          <div className="source-note">
            ⓘ 本地播放（HTTP Range 支持拖动）· 编码 {media?.video_codec || "?"} {media ? `${media.width}x${media.height}` : ""}
          </div>

          <Extensions key={id} slot="player" videoId={id} seek={media && !mediaError ? seek : undefined} />
          <div className="sectionline">
            <h2>学习信息</h2>
            <span className="muted">自动保存学习进度</span>
          </div>
          <div className="panel">
            <div className="panelcontent">
              <div className="meta">
                媒体资产 {data?.media_assets?.length || 0} 个 · 字幕轨 {data?.caption_tracks?.length || 0} 条
              </div>
              <div className="right-actions">
                <button className="btn soft" onClick={() => show("已加入收藏")}>
                  ☆ 收藏
                </button>
                <button className="btn soft" onClick={() => setShareOpen(true)}>
                  分享
                </button>
                <button
                  className="btn"
                  onClick={() => {
                    const url = data?.video?.source_url;
                    if (!url) {
                      show("该视频没有可跳转的原平台链接");
                      return;
                    }
                    const w = window.open(url, "_blank", "noopener,noreferrer");
                    if (!w) show("浏览器拦截了新窗口，请允许弹窗后重试");
                  }}
                >
                  ↗ 原平台
                </button>
                <button
                  className="btn"
                  onClick={async () => {
                    if (!confirm("确定删除该视频？（将同时删除媒体与知识资产）")) return;
                    await api.deleteVideo(id, true, true);
                    show("已删除");
                    onBack();
                  }}
                >
                  删除
                </button>
              </div>
            </div>
          </div>
          <div className="sectionline">
            <h2>学习笔记</h2>
            <span className="muted">自动保存到本地</span>
          </div>
          <div className="panel">
            <div className="panelcontent">
              <textarea
                className="notearea"
                value={note}
                placeholder="记录你的理解、疑问、命令或代码片段……"
                onChange={(e) => setNote(e.target.value)}
              />
              <div className="right-actions">
                <button
                  className="btn primary"
                  onClick={async () => {
                    try {
                      if (note.trim()) await api.saveNote(id, note.trim());
                      localStorage.setItem("note:" + id, note);
                      show("笔记已保存到数据库");
                    } catch (e: any) {
                      show("保存失败: " + e.message);
                    }
                  }}
                >
                  保存笔记
                </button>
                <a className="btn" href={api.exportUrl(id)} target="_blank" rel="noreferrer">
                  导出 Markdown
                </a>
              </div>
            </div>
          </div>
        </div>

        <div className="rightcol">
          <div className="panel">
            <div className="tabs">
              {(
                [
                  ["summary", "AI 总结"],
                  ["chapters", "章节与字幕"],
                  ["qa", "AI 问答"],
                  ["notes", "笔记"],
                ] as const
              ).map(([k, label]) => (
                <button key={k} className={"tab" + (tab === k ? " active" : "")} onClick={() => setTab(k as any)}>
                  {label}
                </button>
              ))}
            </div>

            <div className="panelcontent">
              {tab === "summary" && (
                <div>
                  <div className="summary-top">
                    <h3>核心内容总结</h3>
                    <span className="mode">{summary?.mode || "未生成"}</span>
                  </div>
                  {summary ? (
                    <>
                      <div className="summary-intro">
                        <strong>一句话概括</strong>
                        <br />
                        {summary.content?.one_liner}
                      </div>
                      <div className="content-block">
                        <h4>核心要点</h4>
                        <ul>
                          {(summary.content?.key_points || []).map((p: string, i: number) => (
                            <li key={i}>{p}</li>
                          ))}
                        </ul>
                      </div>
                      {summary.content?.career_advice ? (
                        <div className="career-note">
                          <span className="career-note-label">这对你的职业有什么用</span>
                          <p>{summary.content.career_advice}</p>
                        </div>
                      ) : null}
                      {summary.content?.terms?.length ? (
                        <div className="content-block">
                          <h4>关键术语</h4>
                          <div className="tags">
                            {summary.content.terms.map((t: string, i: number) => (
                              <span key={i} className="tag">
                                {t}
                              </span>
                            ))}
                          </div>
                        </div>
                      ) : null}
                    </>
                  ) : (
                    <div className="empty">尚未生成总结</div>
                  )}
                  <div className="right-actions">
                    <button className="btn soft" disabled={!!busy} onClick={() => analyze("summary")}>
                      {busy === "summary" ? <span className="spin" /> : "生成总结"}
                    </button>
                  </div>
                </div>
              )}

              {tab === "chapters" && (
                <div>
                  <div className="summary-top">
                    <h3>章节与字幕</h3>
                    <div className="tsec-tools">
                      <span className="mode">
                        {chapters.length} 个章节 · {paragraphs.length} 段字幕
                      </span>
                      <div className="kebab-wrap">
                        <button className="kebab" title="更多操作" onClick={() => setMenuOpen((v) => !v)}>⋮</button>
                        {menuOpen && (
                          <div className="kebab-menu" onMouseLeave={() => setMenuOpen(false)}>
                            <button onClick={() => { setMenuOpen(false); runCalibrate(); }}>校准字幕</button>
                            <button onClick={() => { setMenuOpen(false); openGlossary(); }}>术语表</button>
                            <button onClick={() => { setMenuOpen(false); openReview(); }}>查看改动</button>
                            <button onClick={() => { setMenuOpen(false); setReplaceOpen(true); }}>名词替换…</button>
                          </div>
                        )}
                      </div>
                    </div>
                  </div>

                  {segments.length > 0 && (
                    <div className="calib-bar">
                      <button className="btn soft" disabled={!!busy || punctBusy} onClick={() => generateChaptersAndPunct()}>
                        {busy === "chapters" || punctBusy ? <span className="spin" /> : "生成章节"}
                      </button>
                      {chapterGroups.length > 0 && (
                        <>
                          <button className="btn soft" onClick={() => setExpandedChapter(null)} title="只展开当前播放章节">
                            只看当前章节
                          </button>
                          <button className="btn soft" onClick={() => setChipsCollapsed((v) => !v)}>
                            {chipsCollapsed ? "显示章节标签" : "隐藏章节标签"}
                          </button>
                        </>
                      )}
                      {punctBusy && <span className="meta">{punctStage}</span>}
                      {calibBusy && <span className="meta">{calibStage}</span>}
                      {busy === "chapters" && <span className="meta">生成章节中…</span>}
                    </div>
                  )}

                  {/* 章节 chip 行：点击跳转并定位到对应字幕块 */}
                  {chapterGroups.length > 0 && !chipsCollapsed && (
                    <div className="chiprow">
                      {chapterGroups.map((g, gi) => (
                        <button
                          key={g.id || gi}
                          className={"chip" + (activeChapter === gi ? " active" : "")}
                          onClick={() => jumpChapter(gi)}
                        >
                          {fmtTime(g.start_ms)} {g.title}
                        </button>
                      ))}
                    </div>
                  )}

                  {segments.length === 0 && (
                    <div className="empty">
                      暂无字幕
                      <div style={{ marginTop: 12 }}>
                        <button className="btn soft" disabled={asrBusy} onClick={() => runAsr()}>
                          {asrBusy ? <span className="spin" /> : "运行本地 ASR 生成字幕"}
                        </button>
                      </div>
                      {asrBusy && <div className="meta" style={{ marginTop: 8 }}>{asrStage}</div>}
                    </div>
                  )}

                  {/* 按章节分组展示字幕 */}
                  {chapterGroups.map((g, gi) => (
                    <div key={g.id || gi} id={"tsec-" + gi} className={"tsec" + (activeChapter === gi ? " active" : "")}>
                      <div className="tsec-head">
                        <button className="tsec-jump" onClick={() => jumpChapter(gi)} title="跳转到本章节">
                          <span className="time">{fmtTime(g.start_ms)}</span>
                        </button>
                        <button className="tsec-toggle" onClick={() => toggleChapter(g)} aria-expanded={isChapterOpen(g)}>
                          <b>{g.title}</b>
                          <small className="muted">{g.cues.length} 段</small>
                          <span className={"chev" + (isChapterOpen(g) ? "" : " closed")} aria-hidden="true">▾</span>
                        </button>
                      </div>
                      {isChapterOpen(g) && (
                        <div className="tsec-body">
                          {g.cues.map((p, i) => (
                            <p
                              key={p.id || i}
                              onClick={() => seek(p.start_ms)}
                              style={{
                                cursor: "pointer",
                                color: paragraphs[activePara]?.id === p.id ? "var(--blue)" : undefined,
                              }}
                            >
                              <span className="time">{fmtTime(p.start_ms)}</span> {p.text}
                            </p>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}

                  {chapterGroups.length === 0 && segments.length > 0 && (
                    <div className="transcript">
                      {paragraphs.map((p, i) => (
                        <button
                          key={p.id || i}
                          className={"line" + (paragraphs[activePara]?.id === p.id ? " active" : "")}
                          onClick={() => seek(p.start_ms)}
                        >
                          <span className="time">{fmtTime(p.start_ms)}</span> {p.text}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {tab === "qa" && (
                <div>
                  <div className="summary-top">
                    <h3>视频问答</h3>
                    <span className="mode">基于本视频内容 · 会标注时间点</span>
                  </div>
                  <div className="qa-list" ref={qaListRef}>
                    {qaMsgs.map((m, i) => (
                      <div key={i} className={"qa " + (m.role === "me" ? "me" : "bot")}>
                        <div className="qa-av">{m.role === "me" ? "我" : "AI"}</div>
                        <div className="qa-bub">
                          {m.role === "me" ? m.text : (
                            m.streaming && !m.text
                              ? <span className="qa-thinking"><i /><i /><i /></span>
                              : <>
                                  {renderAnswerText(m.text)}
                                  {m.streaming && <span className="typing-cursor" />}
                                </>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                  <div className="qa-sugs">
                    {["这个视频主要讲了什么？", "有没有关键结论或数据？", "有哪些值得注意的坑？", "总结一下核心观点"].map((s) => (
                      <button key={s} className="chip" disabled={qaBusy} onClick={() => ask(s)}>{s}</button>
                    ))}
                  </div>
                  <div className="qa-input">
                    <input
                      placeholder="输入你的问题，回车发送…"
                      value={qaInput}
                      disabled={qaBusy}
                      onChange={(e) => setQaInput(e.target.value)}
                      onKeyDown={(e) => { if (e.key === "Enter") ask(); }}
                    />
                    <button className="btn primary" disabled={qaBusy} onClick={() => ask()}>
                      {qaBusy ? <span className="spin" /> : "发送"}
                    </button>
                  </div>
                  {segments.length === 0 && (
                    <p className="muted" style={{ marginTop: 10 }}>该视频还没有字幕，问答不可用。请先在「章节与字幕」里生成字幕。</p>
                  )}
                </div>
              )}

              {tab === "notes" && (
                <div>
                  <div className="summary-top"><h3>知识点与来源</h3><span className="mode">{points.length} 条</span></div>
                  <div className="right-actions" style={{ marginTop: 0, marginBottom: 12 }}>
                    <button className="btn soft" disabled={!!busy} onClick={() => analyze("points")}>
                      {busy === "points" ? <span className="spin" /> : "生成知识点"}
                    </button>
                  </div>
                  {points.length === 0 && <div className="empty">尚未生成知识点</div>}
                  {points.map((p) => (
                    <div key={p.id} className="kp" onClick={() => seek(p.start_ms)}>
                      <b>{p.title}</b>
                      <p>{p.content}</p>
                    </div>
                  ))}
                  <div className="content-block" style={{ marginTop: 18 }}>
                    <h4>来源与状态</h4>
                    <p className="muted">来源：{data?.video?.source_url || "本地文件"}</p>
                    <p className="muted">媒体：{data?.video?.media_status}　字幕：{data?.video?.transcript_status}</p>
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      {reviewOpen && (
        <CalibrationReview
          changes={changes}
          captionId={qc?.caption_id}
          onRevert={revertCalibration}
          onClose={() => setReviewOpen(false)}
        />
      )}
      {replaceOpen && (
        <ReplaceModal
          videoId={id}
          onClose={() => setReplaceOpen(false)}
          onDone={async () => { setReplaceOpen(false); await loadDetail(); await loadQC(); }}
          show={show}
        />
      )}
      {glossOpen && (
        <GlossaryManager
          videoId={id}
          terms={glossTerms}
          onExtract={extractTerms}
          onRefresh={openGlossary}
          onClose={() => setGlossOpen(false)}
          show={show}
        />
      )}
      {shareOpen && (
        <ShareModal videoId={id} onClose={() => setShareOpen(false)} show={show} />
      )}
    </>
  );
}

function ShareModal({ videoId, onClose, show }: {
  videoId: string;
  onClose: () => void;
  show: (m: string) => void;
}) {
  const [shares, setShares] = useState<VideoShare[] | null>(null);
  const [current, setCurrent] = useState<VideoShare | null>(null);
  const [busy, setBusy] = useState("");
  const [copyMsg, setCopyMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const shareInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .listShares(videoId)
      .then((list) => {
        if (cancelled) return;
        const sorted = Array.isArray(list) ? list : [];
        setShares(sorted);
        const active = sorted.find((s) => shareState(s) === "active") || sorted[0] || null;
        setCurrent(active);
      })
      .catch((e: any) => {
        if (cancelled) return;
        setShares([]);
        show("加载分享记录失败: " + e.message);
      });
    return () => {
      cancelled = true;
    };
  }, [videoId]);

  async function createShare() {
    setBusy("create");
    try {
      const share = await api.createShare(videoId);
      setShares((prev) => [share, ...(prev || [])]);
      setCurrent(share);
      setCopyMsg(null);
    } catch (e: any) {
      show("创建分享失败: " + e.message);
    } finally {
      setBusy("");
    }
  }

  async function copyLink(share: VideoShare) {
    const url = buildShareUrl(share.url, window.location.origin);
    let clipboard: ClipboardLike | undefined;
    try {
      clipboard = typeof navigator !== "undefined" ? (navigator.clipboard as ClipboardLike | undefined) : undefined;
    } catch {
      clipboard = undefined;
    }
    const outcome = await copyShareUrl(url, clipboard, legacyCopyToClipboard);
    setCopyMsg({ ok: outcome.ok, text: outcome.message });
    if (!outcome.ok && shareInputRef.current) {
      shareInputRef.current.focus();
      shareInputRef.current.select();
    }
    show(outcome.message);
  }

  async function revoke(share: VideoShare) {
    setBusy(share.id);
    try {
      await api.revokeShare(share.id);
      const revokedAt = Date.now() / 1000;
      const mark = (s: VideoShare): VideoShare =>
        s.id === share.id ? { ...s, revoked_at: s.revoked_at ?? revokedAt } : s;
      setShares((prev) => (prev || []).map(mark));
      setCurrent((c) => (c ? mark(c) : c));
      show("分享链接已撤销");
    } catch (e: any) {
      show("撤销分享失败: " + e.message);
    } finally {
      setBusy("");
    }
  }

  const currentState = current ? shareState(current) : null;

  return (
    <div className="modalback" onClick={(ev) => ev.target === ev.currentTarget && onClose()}>
      <div className="modal share-modal">
        <div className="fdm-head">
          <div>
            <div className="eyebrow">SHARE</div>
            <h2>分享视频</h2>
          </div>
          <button className="im-x" onClick={onClose} aria-label="关闭">×</button>
        </div>

        <p className="share-desc">
          打开分享链接可免登录观看该视频，链接{SHARE_TTL_LABEL}，过期后自动失效；也可随时手动撤销。
        </p>

        <div className="share-create-row">
          <button className="btn primary" disabled={busy === "create"} onClick={createShare}>
            {busy === "create" ? "生成中..." : "生成分享链接"}
          </button>
        </div>

        {current && (
          <div className="share-current">
            <div className="share-url-row">
              <input
                ref={shareInputRef}
                className="share-url"
                readOnly
                value={buildShareUrl(current.url, window.location.origin)}
                aria-label="分享链接"
                onFocus={(e) => e.currentTarget.select()}
              />
              <button
                className="btn primary"
                disabled={currentState !== "active"}
                onClick={() => copyLink(current)}
              >
                复制链接
              </button>
            </div>
            <div className="share-meta">
              <span className={`share-badge ${currentState}`}>{shareStateLabel(current)}</span>
              <span>{formatShareExpiry(current)}</span>
            </div>
            {copyMsg && (
              <div className={`share-copymsg ${copyMsg.ok ? "ok" : "fail"}`} role="status">
                {copyMsg.text}
              </div>
            )}
          </div>
        )}

        <div className="share-list">
          <div className="fdm-sub">当前视频的分享记录</div>
          {shares === null ? (
            <div className="muted">加载中...</div>
          ) : shares.length === 0 ? (
            <div className="muted">暂无分享链接</div>
          ) : (
            shares.map((s) => {
              const st = shareState(s);
              return (
                <div key={s.id} className={`share-row${current?.id === s.id ? " active" : ""}`}>
                  <button
                    className="share-row-main"
                    onClick={() => {
                      setCurrent(s);
                      setCopyMsg(null);
                    }}
                  >
                    <span>{formatShareTime(s.created_at)} 创建</span>
                    <span className={`share-badge ${st}`}>{shareStateLabel(s)}</span>
                  </button>
                  {st !== "revoked" && (
                    <button className="btn small" disabled={busy === s.id} onClick={() => revoke(s)}>
                      撤销
                    </button>
                  )}
                </div>
              );
            })
          )}
        </div>

        <div className="modalfoot" style={{ marginTop: 14 }}>
          <button className="btn" onClick={onClose}>关闭</button>
        </div>
      </div>
    </div>
  );
}

function DocumentDetail({ id, onBack, show }: { id: string; onBack: () => void; show: (m: string) => void }) {
  const [doc, setDoc] = useState<any>(null);
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        setDoc(await api.getDocument(id));
      } catch (e: any) {
        setErr(e.message || "加载失败");
      }
      setNote(localStorage.getItem("note:" + id) || "");
    })();
  }, [id]);

  async function saveNote() {
    setBusy(true);
    try {
      if (note.trim()) await api.saveNote(id, note.trim());
      localStorage.setItem("note:" + id, note);
      show("笔记已保存到数据库");
    } catch (e: any) {
      show("保存失败: " + e.message);
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!confirm("确定删除该文档资料？将同时删除解析文本与源文件。")) return;
    try {
      await api.deleteVideo(id, true, true);
      show("已删除");
      onBack();
    } catch (e: any) {
      show("删除失败: " + e.message);
    }
  }

  const v = doc?.video;
  const d = doc?.document;
  return (
    <>
      <div className="detail-head">
        <button className="back" onClick={onBack}>← 返回资料库</button>
        <span className="detail-title">{v?.title || "加载中..."}</span>
        <span className="detail-meta">
          文档 · {d?.format_label || "?"}{d ? ` · ${d.char_count} 字` : ""}
        </span>
      </div>

      <div className="workspace">
        <div className="leftcol">
          <div className="sectionline">
            <h2>文档原文</h2>
            <span className="muted">{d?.format_label || ""}</span>
          </div>
          <div className="panel">
            <div className="panelcontent">
              {err ? (
                <div className="muted">加载失败：{err}</div>
              ) : (
                <pre className="doc-content">{doc?.content || "加载中…"}</pre>
              )}
            </div>
          </div>
        </div>

        <div className="rightcol">
          <div className="panel">
            <div className="sectionline">
              <h2>学习笔记</h2>
              <span className="muted">自动保存到本地</span>
            </div>
            <div className="panelcontent">
              <textarea
                className="notearea"
                value={note}
                placeholder="记录你的理解、疑问、要点……"
                onChange={(e) => setNote(e.target.value)}
              />
              <div className="right-actions">
                <button className="btn primary" disabled={busy} onClick={saveNote}>保存笔记</button>
                <button className="btn" onClick={remove}>删除资料</button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}

function ImportModal({ onClose, onDone, show }: { onClose: () => void; onDone: () => void; show: (m: string) => void }) {
  const [mode, setMode] = useState<"link" | "local" | "doc">("link");
  const [text, setText] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const [docFiles, setDocFiles] = useState<File[]>([]);
  const [docDragging, setDocDragging] = useState(false);
  const [maxHeight, setMaxHeight] = useState<number | "">("");
  const [autoAsr, setAutoAsr] = useState(true);
  const [autoPunct, setAutoPunct] = useState(true);
  const [bg, setBg] = useState(true);
  const [advOpen, setAdvOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [stage, setStage] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);


  const [favUser, setFavUser] = useState("");
  const [favFolders, setFavFolders] = useState<any[]>([]);
  const [favLoading, setFavLoading] = useState(false);
  const [activeFolder, setActiveFolder] = useState<any | null>(null);
  const [favItems, setFavItems] = useState<any[]>([]);
  const [favSel, setFavSel] = useState<string[]>([]);
  const [favPage, setFavPage] = useState(1);
  const [favHasMore, setFavHasMore] = useState(false);

  // 抖音收藏
  const [dyUser, setDyUser] = useState("");
  const [dyFolders, setDyFolders] = useState<any[]>([]);
  const [dyLoading, setDyLoading] = useState(false);
  const [dyActiveFolder, setDyActiveFolder] = useState<any | null>(null);
  const [dyItems, setDyItems] = useState<any[]>([]);
  const [dySel, setDySel] = useState<string[]>([]);
  const [dyCursor, setDyCursor] = useState(0);
  const [dyHasMore, setDyHasMore] = useState(false);
  // 切换收藏夹时忽略旧请求的迟到响应，避免覆盖当前收藏夹内容
  const favReqRef = useRef(0);
  const dyReqRef = useRef(0);

  const sources = text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  const totalMB = files.reduce((a, f) => a + f.size, 0) / 1024 / 1024;
  const docTotalMB = docFiles.reduce((a, f) => a + f.size, 0) / 1024 / 1024;
  const docRef = useRef<HTMLInputElement>(null);

  async function loadFavFolders() {
    setFavLoading(true);
    try {
      const r = await api.biliFavFolders();
      if (!r.ok) throw new Error(r.error?.message || "读取失败");
      setFavUser(r.uname || "");
      setFavFolders(r.folders || []);
      if (!(r.folders || []).length) show("该账号没有收藏夹");
    } catch (e: any) {
      show("读取收藏夹失败: " + e.message);
    } finally {
      setFavLoading(false);
    }
  }

  async function openFolder(f: any, page = 1) {
    const reqId = ++favReqRef.current;
    setActiveFolder(f);
    setFavPage(page);
    if (page === 1) {
      setFavItems([]);
      setFavHasMore(false);
    }
    setFavLoading(true);
    try {
      const r = await api.biliFavItems(String(f.id), page);
      if (reqId !== favReqRef.current) return;
      if (!r.ok) throw new Error(r.error?.message || "读取失败");
      setFavItems(page === 1 ? r.items : [...favItems, ...r.items]);
      setFavHasMore(!!r.has_more);
    } catch (e: any) {
      if (reqId !== favReqRef.current) return;
      show("读取收藏夹内容失败: " + e.message);
    } finally {
      if (reqId === favReqRef.current) setFavLoading(false);
    }
  }

  function toggleFavItem(bvid: string) {
    setFavSel((prev) => (prev.includes(bvid) ? prev.filter((x) => x !== bvid) : [...prev, bvid]));
  }

  function importFavSelected() {
    const list = favSel.map((b) => `https://www.bilibili.com/video/${b}`);
    if (!list.length) return show("请先勾选要导入的视频");
    submit(false, list);
  }

  async function loadDyFolders() {
    setDyLoading(true);
    try {
      const r = await api.douyinFavFolders();
      if (!r.ok) throw new Error(r.error?.message || "读取失败");
      setDyUser(r.user || "");
      setDyFolders(r.folders || []);
      if (!(r.folders || []).length) show("该账号没有收藏夹");
    } catch (e: any) {
      show("读取抖音收藏夹失败: " + e.message);
    } finally {
      setDyLoading(false);
    }
  }

  async function openDyFolder(f: any, cursor = 0) {
    const reqId = ++dyReqRef.current;
    setDyActiveFolder(f);
    if (cursor === 0) {
      setDyItems([]);
      setDyCursor(0);
      setDyHasMore(false);
    }
    setDyLoading(true);
    try {
      const r = await api.douyinFavItems(String(f.id), cursor);
      if (reqId !== dyReqRef.current) return;
      if (!r.ok) throw new Error(r.error?.message || "读取失败");
      // 「加载更多」是分页追加：按 aweme_id 去重，空页/无新条目时收口（逻辑见 douyinFavPaging.ts）
      const next = mergeDyPage({ items: dyItems, cursor: dyCursor, hasMore: dyHasMore }, r, cursor);
      setDyItems(next.items);
      setDyCursor(next.cursor);
      setDyHasMore(next.hasMore);
    } catch (e: any) {
      if (reqId !== dyReqRef.current) return;
      show("读取抖音收藏夹内容失败: " + e.message);
    } finally {
      if (reqId === dyReqRef.current) setDyLoading(false);
    }
  }

  function toggleDyItem(awemeId: string) {
    setDySel((prev) => (prev.includes(awemeId) ? prev.filter((x) => x !== awemeId) : [...prev, awemeId]));
  }

  function importDySelected() {
    const list = dySel.map((id) => `https://www.douyin.com/video/${id}`);
    if (!list.length) return show("请先勾选要导入的视频");
    if (list.length > 20) return show("单次最多 20 条，请分批导入");
    submit(false, list);
  }

  function addFiles(fl: FileList | null) {
    if (!fl) return;
    const ok = Array.from(fl).filter((f) => f.type.startsWith("video/") || /\.(mp4|mkv|mov|webm|m4v|avi|flv|wmv|m4a|mp3|wav|aac)$/i.test(f.name));
    if (!ok.length) return show("请选择视频文件");
    setFiles((prev) => [...prev, ...ok]);
  }

  function addDocFiles(fl: FileList | null) {
    if (!fl) return;
    const ok = Array.from(fl).filter((f) => /\.(html?|md|markdown|txt)$/i.test(f.name));
    if (!ok.length) return show("请选择 HTML / Markdown / TXT 文档");
    setDocFiles((prev) => [...prev, ...ok]);
  }

  async function submit(force = false, explicit?: string[]) {
    if (busy) return;
    setBusy(true);
    try {
      if (mode === "doc" && !(explicit && explicit.length)) {
        if (!docFiles.length) { show("请选择文档文件"); return; }
        setStage("解析并导入文档…");
        const r = await api.importDocuments(docFiles);
        const n = r.count || 0;
        const failed = r.failed || [];
        if (failed.length) {
          show(`成功 ${n} 个，失败 ${failed.length} 个：${failed[0]?.error?.message || ""}`);
        } else {
          show(`已导入 ${n} 个文档`);
        }
        if (n) onDone();
        return;
      }
      let list: string[] = [];
      if (explicit && explicit.length) list = explicit;
      else if (mode === "local") {
        if (!files.length) { show("请选择本地视频文件"); return; }
        setStage("上传文件…");
        const up = await api.uploadFiles(files);
        list = (up.files || []).map((f: any) => f.path);
      } else {
        list = sources;
      }
      if (!list.length) { show(mode === "local" ? "请选择本地视频文件" : "请至少粘贴一个链接"); return; }
      if (list.length > 20) { show("单次最多 20 条，请分批导入"); return; }
      setStage("提交导入…");
      const opts: any = {
        max_height: maxHeight === "" ? undefined : maxHeight,
        auto_asr: autoAsr,
        auto_punctuate: autoPunct,
        allow_over_threshold: force,
      };
      const r = await api.intakeBatch(list, opts);
      show(`已加入后台队列：${r.count} 个视频`);
      onDone();
    } catch (e: any) {
      const msg = String(e.message || "");
      if (msg.includes("超过阈值") && !force) {
        if (confirm(msg + "\n\n仍要强制导入吗？")) {
          setBusy(false); setStage("");
          return submit(true, explicit);
        }
      } else {
        show("导入失败: " + msg);
      }
    } finally {
      setBusy(false);
      setStage("");
    }
  }

  const activeCount = mode === "local" ? files.length : mode === "doc" ? docFiles.length : sources.length;

  return (
    <div className="modalback" onClick={(e) => e.target === e.currentTarget && !busy && onClose()}>
      <div className="modal im-modal">
        <div className="im-head">
          <h2>导入资料</h2>
          <button className="im-x" onClick={onClose} disabled={busy} aria-label="关闭">×</button>
        </div>

        <div className="im-seg">
          <button className={"im-seg-btn" + (mode === "link" ? " on" : "")} onClick={() => setMode("link")} disabled={busy}>链接导入</button>
          <button className={"im-seg-btn" + (mode === "local" ? " on" : "")} onClick={() => setMode("local")} disabled={busy}>本地文件</button>
          <button className={"im-seg-btn" + (mode === "doc" ? " on" : "")} onClick={() => setMode("doc")} disabled={busy}>文档导入</button>
        </div>

        {mode === "link" ? (
          <div className="im-canvas">
            <textarea
              className="im-input"
              placeholder={"每行一个链接，支持 B站 / 抖音\nhttps://www.bilibili.com/video/BV1xx411c7mD\nhttps://v.douyin.com/iRxAbcDe/"}
              value={text}
              disabled={busy}
              onChange={(e) => setText(e.target.value)}
              autoFocus
            />
            <div className="im-summary">已识别 <b>{sources.length}</b> 个链接（单次最多 20 个）</div>
          </div>
        ) : mode === "doc" ? (
          <div className="im-canvas">
            <div
              className={"im-drop" + (docDragging ? " drag" : "")}
              onClick={() => docRef.current?.click()}
              onDragOver={(e) => { e.preventDefault(); setDocDragging(true); }}
              onDragLeave={() => setDocDragging(false)}
              onDrop={(e) => { e.preventDefault(); setDocDragging(false); addDocFiles(e.dataTransfer.files); }}
            >
              <div className="im-drop-icon">⤓</div>
              <div className="im-drop-title">拖拽文档到这里，或点击选择文件</div>
              <div className="im-drop-sub">支持 HTML / Markdown(.md) / TXT，可多选</div>
              <input
                ref={docRef}
                type="file"
                multiple
                accept=".html,.htm,.md,.markdown,.txt,text/html,text/markdown,text/plain"
                style={{ display: "none" }}
                onChange={(e) => { addDocFiles(e.target.files); e.target.value = ""; }}
              />
            </div>
            {docFiles.length > 0 && (
              <div className="im-summary">
                已选 <b>{docFiles.length}</b> 个文档 · 共 {docTotalMB.toFixed(1)} MB
                <button className="im-clear" onClick={() => setDocFiles([])} disabled={busy}>清空</button>
              </div>
            )}
          </div>
        ) : (
          <div className="im-canvas">
            <div
              className={"im-drop" + (dragging ? " drag" : "")}
              onClick={() => fileRef.current?.click()}
              onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => { e.preventDefault(); setDragging(false); addFiles(e.dataTransfer.files); }}
            >
              <div className="im-drop-icon">⤓</div>
              <div className="im-drop-title">拖拽视频到这里，或点击选择文件</div>
              <div className="im-drop-sub">支持 mp4 / mkv / mov / webm 等，可多选</div>
              <input
                ref={fileRef}
                type="file"
                multiple
                accept="video/*,.mkv,.mov,.m4v"
                style={{ display: "none" }}
                onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }}
              />
            </div>
            {files.length > 0 && (
              <div className="im-summary">
                已选 <b>{files.length}</b> 个文件 · 共 {totalMB.toFixed(1)} MB
                <button className="im-clear" onClick={() => setFiles([])} disabled={busy}>清空</button>
              </div>
            )}
          </div>
        )}

        <button className="im-adv-toggle" onClick={() => setAdvOpen((v) => !v)}>
          {advOpen ? "▾" : "▸"} 更多选项（清晰度 / 后台执行 / 识别与标点 / B站收藏夹 / 抖音收藏）
        </button>

        {advOpen && (
          <div className="im-adv">
            <div className="im-row">
              <label>最高清晰度</label>
              <select value={maxHeight} disabled={busy}
                onChange={(e) => setMaxHeight(e.target.value === "" ? "" : Number(e.target.value))}>
                <option value="">自动</option>
                <option value={1080}>1080P</option>
                <option value={720}>720P</option>
                <option value={480}>480P</option>
                <option value={360}>360P</option>
              </select>
            </div>
            <label className="im-check"><input type="checkbox" checked={bg} disabled={busy} onChange={(e) => setBg(e.target.checked)} /> 后台执行（可离开页面）</label>
            <label className="im-check"><input type="checkbox" checked={autoAsr} disabled={busy} onChange={(e) => setAutoAsr(e.target.checked)} /> 无字幕时自动用本地 faster-whisper 识别</label>
            <label className="im-check"><input type="checkbox" checked={autoPunct} disabled={busy} onChange={(e) => setAutoPunct(e.target.checked)} /> 自动补标点（云端 AI，仅发送字幕文本）</label>

            <div className="im-divider">从 B站收藏夹导入</div>
            <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <button className="btn" onClick={loadFavFolders} disabled={busy || favLoading}>
                {favLoading ? <span className="spin" /> : "读取我的收藏夹"}
              </button>
              {favUser && <span className="meta">已登录：{favUser}</span>}
              <span className="meta" style={{ marginLeft: "auto" }}>
                需要先认证 B 站账号？
                <button className="linkbtn" style={{ marginLeft: 4 }}
                  onClick={() => window.dispatchEvent(new CustomEvent("vl:open-settings"))}>
                  去设置
                </button>
              </span>
            </div>
            {favFolders.length > 0 && (
              <div className="chiprow" style={{ marginTop: 8 }}>
                {favFolders.map((f) => (
                  <button key={f.id} className={"chip" + (activeFolder?.id === f.id ? " active" : "")}
                    disabled={favLoading}
                    onClick={() => { setFavSel([]); openFolder(f, 1); }}>
                    {f.title} <b>{f.count ?? 0}</b>
                  </button>
                ))}
              </div>
            )}
            {activeFolder && (
              <div style={{ marginTop: 8 }}>
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 6 }}>
                  <span className="meta">共 {activeFolder.count ?? favItems.length} 个 · 已选 {favSel.length}</span>
                  <button className="chip" onClick={() => setFavSel(favItems.map((x) => x.bvid))}>全选本页</button>
                  <button className="chip" onClick={() => setFavSel([])}>清空</button>
                  <button className="btn soft" disabled={busy || !favSel.length} onClick={importFavSelected}>
                    导入选中（{favSel.length}）
                  </button>
                </div>
                <div style={{ maxHeight: 180, overflowY: "auto" }}>
                  {favItems.map((it) => (
                    <label key={it.bvid} className="checkline" title={it.title}>
                      <input type="checkbox" checked={favSel.includes(it.bvid)} disabled={busy} onChange={() => toggleFavItem(it.bvid)} />
                      <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{it.title}</span>
                      <span className="meta" style={{ marginLeft: 8 }}>{fmtTime((it.duration_s || 0) * 1000)}</span>
                    </label>
                  ))}
                  {favItems.length === 0 && <div className="muted" style={{ padding: "6px 0" }}>{favLoading ? "加载中…" : "该收藏夹为空"}</div>}
                </div>
                {favHasMore && (
                  <button className="chip" disabled={favLoading} onClick={() => openFolder(activeFolder, favPage + 1)}>
                    {favLoading ? "加载中…" : "加载更多"}
                  </button>
                )}
              </div>
            )}

            <div className="im-divider">从抖音收藏导入</div>
            <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <button className="btn" onClick={loadDyFolders} disabled={busy || dyLoading}>
                {dyLoading ? <span className="spin" /> : "读取我的抖音收藏"}
              </button>
              {dyUser && <span className="meta">已登录：{dyUser}</span>}
              <span className="meta" style={{ marginLeft: "auto" }}>
                需要先登录抖音？
                <button className="linkbtn" style={{ marginLeft: 4 }}
                  onClick={() => window.dispatchEvent(new CustomEvent("vl:open-settings"))}>
                  去设置
                </button>
              </span>
            </div>
            {dyFolders.length > 0 && (
              <div className="chiprow" style={{ marginTop: 8 }}>
                {dyFolders.map((f) => (
                  <button key={f.id} className={"chip" + (dyActiveFolder?.id === f.id ? " active" : "")}
                    disabled={dyLoading}
                    onClick={() => { setDySel([]); openDyFolder(f, 0); }}>
                    {f.title} <b>{f.count ?? 0}</b>
                  </button>
                ))}
              </div>
            )}
            {dyActiveFolder && (
              <div style={{ marginTop: 8 }}>
                <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 6 }}>
                  <span className="meta">共 {dyActiveFolder.count ?? dyItems.length} 个 · 已选 {dySel.length}</span>
                  <button className="chip" onClick={() => setDySel(dyItems.slice(0, 20).map((x) => x.aweme_id))}>全选本页</button>
                  <button className="chip" onClick={() => setDySel([])}>清空</button>
                  <button className="btn soft" disabled={busy || !dySel.length} onClick={importDySelected}>
                    导入选中（{dySel.length}）
                  </button>
                </div>
                <div style={{ maxHeight: 180, overflowY: "auto" }}>
                  {dyItems.map((it) => (
                    <label key={it.aweme_id} className="checkline" title={it.title}>
                      <input type="checkbox" checked={dySel.includes(it.aweme_id)} disabled={busy} onChange={() => toggleDyItem(it.aweme_id)} />
                      <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{it.title}</span>
                      <span className="meta" style={{ marginLeft: 8 }}>{it.author ? it.author + " · " : ""}{fmtTime(it.duration_ms || 0)}</span>
                    </label>
                  ))}
                  {dyItems.length === 0 && <div className="muted" style={{ padding: "6px 0" }}>{dyLoading ? "加载中…" : "该收藏夹为空"}</div>}
                </div>
                {dyHasMore && (
                  <button className="chip" disabled={dyLoading} onClick={() => openDyFolder(dyActiveFolder, dyCursor)}>
                    {dyLoading ? "加载中…" : "加载更多"}
                  </button>
                )}
              </div>
            )}
          </div>
        )}

        <div className="im-foot">
          <span className="im-stage">{busy ? <><span className="spin" /> {stage}</> : ""}</span>
          <button className="btn" onClick={onClose} disabled={busy}>取消</button>
          <button className="btn primary" onClick={() => submit(false)} disabled={busy || activeCount === 0}>
            {busy ? "处理中…" : (activeCount ? `开始导入（${activeCount}）` : "开始导入")}
          </button>
        </div>
      </div>
    </div>
  );
}

function CollectionPicker({ video, collections, onClose, onChanged, show }: {
  video: Video;
  collections: Collection[];
  onClose: () => void;
  onChanged: () => Promise<void> | void;
  show: (m: string) => void;
}) {
  const initial = (video.collection_ids || "").split(",").filter(Boolean);
  const [selected, setSelected] = useState<string[]>(initial);
  const [busy, setBusy] = useState(false);
  const [list, setList] = useState<Collection[]>(collections);

  async function reload() {
    const r = await api.collections().catch(() => null);
    if (r) setList(r.collections || []);
  }

  async function toggle(id: string) {
    setBusy(true);
    try {
      await api.toggleVideoCollection(video.id, id);
      const r = await api.videoCollections(video.id);
      setSelected(r.collection_ids || []);
      await reload();
      await onChanged();
    } catch (e: any) {
      show("操作失败: " + e.message);
    } finally {
      setBusy(false);
    }
  }

  async function createNew() {
    const name = prompt("新建收藏夹名称");
    if (!name) return;
    try {
      const r = await api.createCollection(name);
      await reload();
      await toggle(r.collection.id);
    } catch (e: any) {
      show("创建失败: " + e.message);
    }
  }

  return (
    <div className="modalback" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" style={{ width: "min(460px,100%)" }}>
        <h2>加入收藏夹</h2>
        <p style={{ marginBottom: 12 }}>{video.title}</p>
        <div className="collist">
          {list.length === 0 && <div className="muted" style={{ padding: "8px 0" }}>还没有收藏夹，点下方新建。</div>}
          {list.map((col) => {
            const on = selected.includes(col.id);
            return (
              <label key={col.id} className="colitem">
                <input type="checkbox" checked={on} disabled={busy} onChange={() => toggle(col.id)} />
                <span className="coldot" style={{ background: col.color || "#536dfe" }} />
                <span className="colname">{col.name}</span>
                <span className="muted">{col.count ?? 0}</span>
              </label>
            );
          })}
        </div>
        <div className="modalfoot" style={{ marginTop: 14 }}>
          <button className="btn" onClick={createNew} disabled={busy}>＋ 新建收藏夹</button>
          <button className="btn primary" onClick={onClose} disabled={busy}>完成</button>
        </div>
      </div>
    </div>
  );
}

function CalibrationReview({ changes, captionId, onRevert, onClose }: {
  changes: any[];
  captionId?: string | null;
  onRevert: (captionId: string) => void;
  onClose: () => void;
}) {
  const [filter, setFilter] = useState<"all" | "low">("all");
  const shown = filter === "low" ? changes.filter((c) => (c.confidence ?? 1) < 0.8) : changes;
  const reasonLabel: Record<string, string> = {
    pinyin: "同音纠错", variant: "已知错写", "variant+pinyin": "术语纠错",
    llm: "AI 纠错", align: "时间轴微调", manual: "手工",
  };
  function fmt(ms: any) {
    if (ms == null) return "";
    const s = Math.floor(ms / 1000);
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }
  return (
    <div className="modalback" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" style={{ width: "min(760px,96%)" }}>
        <h2>校准结果复核</h2>
        <p>共 <b>{changes.length}</b> 处改动。低置信改动建议人工确认；不满意可整体撤销（原始字幕始终保留）。</p>
        <div className="toolbar" style={{ margin: "6px 0 10px" }}>
          <button className={"chip" + (filter === "all" ? " selected" : "")} onClick={() => setFilter("all")}>全部 {changes.length}</button>
          <button className={"chip" + (filter === "low" ? " selected" : "")} onClick={() => setFilter("low")}>
            仅低置信 {changes.filter((c) => (c.confidence ?? 1) < 0.8).length}
          </button>
        </div>
        <div className="changelist">
          {shown.length === 0 && <div className="empty">没有需要显示的改动（可能已回退或无需修改）。</div>}
          {shown.map((ch, i) => {
            const isTime = ch.reason === "align" && ch.time_from_ms != null;
            return (
              <div key={i} className="change-item">
                <div className="change-head">
                  <span className={"reason " + ch.reason}>{reasonLabel[ch.reason] || ch.reason}</span>
                  <span className="muted">{fmt(ch.start_ms)}</span>
                  {ch.confidence != null && (
                    <span className={"conf " + ((ch.confidence ?? 1) < 0.8 ? "low" : "ok")}>
                      {Math.round((ch.confidence ?? 1) * 100)}%
                    </span>
                  )}
                </div>
                {isTime ? (
                  <div className="diff-line">
                    <span className="t-old">{fmt(ch.time_from_ms)}</span> →
                    <span className="t-new">{fmt(ch.time_to_ms)}</span>
                    <span className="muted"> {ch.after}</span>
                  </div>
                ) : (
                  <div className="diff-line">
                    <del>{ch.before}</del>
                    <ins>{ch.after}</ins>
                  </div>
                )}
              </div>
            );
          })}
        </div>
        <div className="modalfoot" style={{ marginTop: 14 }}>
          {captionId && (
            <button className="btn" onClick={() => onRevert(captionId)}>撤销本次校准</button>
          )}
          <button className="btn primary" onClick={onClose}>保留校准结果</button>
        </div>
      </div>
    </div>
  );
}

function GlossaryManager({ videoId, terms, onExtract, onRefresh, onClose, show }: {
  videoId: string;
  terms: any[];
  onExtract: () => void;
  onRefresh: () => void;
  onClose: () => void;
  show: (m: string) => void;
}) {
  const [term, setTerm] = useState("");
  const [variants, setVariants] = useState("");
  const [busy, setBusy] = useState(false);

  async function addTerm() {
    const t = term.trim();
    if (!t) return show("请输入术语");
    setBusy(true);
    try {
      const vs = variants.split(/[,，;；\s]+/).map((s) => s.trim()).filter(Boolean);
      const r = await fetch("/api/glossary", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ term: t, variants: vs, scope: "video", video_id: videoId, category: "术语" }),
      }).then((x) => x.json());
      if (r.ok === false) throw new Error(r.detail || "失败");
      setTerm(""); setVariants("");
      await onRefresh();
      show("已添加术语：" + t);
    } catch (e: any) {
      show("添加失败: " + e.message);
    } finally {
      setBusy(false);
    }
  }

  async function editTerm(t: any) {
    const name = prompt("编辑术语（正确写法）", t.term);
    if (!name || name === t.term) return;
    try {
      await fetch(`/api/glossary/${t.id}`, { method: "PATCH",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ term: name }) });
      await onRefresh();
      show("已更新术语");
    } catch (e: any) {
      show("更新失败: " + e.message);
    }
  }

  async function del(gid: string) {
    try {
      await fetch(`/api/glossary/${gid}`, { method: "DELETE" });
      await onRefresh();
    } catch (e: any) {
      show("删除失败: " + e.message);
    }
  }

  return (
    <div className="modalback" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" style={{ width: "min(640px,96%)" }}>
        <h2>术语表（用于纠正同音错字）</h2>
        <p>把品牌名、人名、产品名等正确写法加进来；校准时会据此修正如「金州→镜舟」这类同音错误。</p>
        <div className="gloss-add">
          <input placeholder="正确写法，如：镜舟科技" value={term} onChange={(e) => setTerm(e.target.value)} />
          <input placeholder="已知错误写法（可选，逗号分隔）：金州科技,荆州科技" value={variants} onChange={(e) => setVariants(e.target.value)} />
          <button className="btn primary" disabled={busy} onClick={addTerm}>{busy ? <span className="spin" /> : "添加"}</button>
        </div>
        <div className="toolbar" style={{ margin: "10px 0" }}>
          <button className="btn soft" onClick={onExtract}>从标题 / 总结自动抽取</button>
        </div>
        <div className="changelist">
          {terms.length === 0 && <div className="empty">还没有术语。点上方“自动抽取”或手动添加。</div>}
          {terms.map((t) => (
            <div key={t.id} className="gloss-item">
              <b>{t.term}</b>
              {t.scope === "video" ? <span className="tag">本视频</span> : <span className="tag">全局</span>}
              {(t.variants && JSON.parse(t.variants || "[]").length > 0) && (
                <span className="muted">已知错写：{JSON.parse(t.variants).join("、")}</span>
              )}
              <button className="tbtn" onClick={() => editTerm(t)}>编辑</button>
              <button className="tbtn" onClick={() => del(t.id)}>删除</button>
            </div>
          ))}
        </div>
        <div className="modalfoot" style={{ marginTop: 14 }}>
          <button className="btn primary" onClick={onClose}>完成</button>
        </div>
      </div>
    </div>
  );
}

function TasksPage({ tasks, loadTasks, onOpenVideo, show }: {
  tasks: any[];
  loadTasks: () => Promise<void>;
  onOpenVideo: (id: string) => void;
  show: (m: string) => void;
}) {
  const [filter, setFilter] = useState<"all" | "active" | "done" | "failed">("all");
  const [sel, setSel] = useState<string[]>([]);
  const [failDetail, setFailDetail] = useState<any | null>(null);
  const isDone = (t: any) => t.status === "done";
  const isFailed = (t: any) => t.status === "error" || t.status === "failed";
  const isCancelled = (t: any) => t.status === "cancelled" || t.control === "cancelled";
  const isPaused = (t: any) => !isDone(t) && !isFailed(t) && !isCancelled(t) &&
    (t.control === "paused" || t.status === "paused");
  const isActive = (t: any) => t.status === "running" || t.status === "queued" || isPaused(t);
  const nameOf = (t: any) =>
    t.title || t.result?.video?.title || t.payload?.source || t.payload?.source_url || "导入任务";

  const counts = {
    running: tasks.filter((t) => t.status === "running").length,
    queued: tasks.filter((t) => t.status === "queued").length,
    done: tasks.filter(isDone).length,
    failed: tasks.filter((t) => isFailed(t) || isPaused(t) || isCancelled(t)).length,
  };
  const list = tasks.filter((t) => {
    if (filter === "active") return isActive(t);
    if (filter === "done") return isDone(t);
    if (filter === "failed") return isFailed(t) || isPaused(t) || isCancelled(t);
    return true;
  });

  async function act(id: string, action: "pause" | "resume" | "cancel" | "retry") {
    try {
      await api.taskControl(id, action);
      await loadTasks();
      show(({ pause: "已暂停", resume: "已继续", cancel: "已取消", retry: "已重新排队" } as any)[action]);
    } catch (e: any) {
      show("操作失败: " + e.message);
    }
  }

  // 只有「终态」任务可删除（运行/排队/暂停需先取消，避免删了又被写回）
  const selectable = (t: any) => isDone(t) || isFailed(t) || isCancelled(t);
  const toggleSel = (id: string) =>
    setSel((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  const selectableInList = list.filter(selectable).map((t) => t.id);
  const allSelected = selectableInList.length > 0 && selectableInList.every((id) => sel.includes(id));
  function toggleSelectAll() {
    if (allSelected) setSel((prev) => prev.filter((id) => !selectableInList.includes(id)));
    else setSel((prev) => Array.from(new Set([...prev, ...selectableInList])));
  }

  async function deleteOne(t: any) {
    if (!selectable(t)) return show("请先暂停或取消该任务，再删除");
    if (!confirm(`删除任务「${nameOf(t)}」？仅从任务列表移除，不影响已入库视频。`)) return;
    try {
      await api.taskDelete(t.id);
      setSel((prev) => prev.filter((x) => x !== t.id));
      await loadTasks();
      show("已删除任务");
    } catch (e: any) {
      show("删除失败: " + e.message);
    }
  }

  async function deleteSelected() {
    if (!sel.length) return;
    if (!confirm(`确定删除选中的 ${sel.length} 个任务？仅从任务列表移除，不影响已入库视频。`)) return;
    try {
      const r = await api.tasksBatchDelete(sel);
      setSel([]);
      await loadTasks();
      show(`已删除 ${r.deleted ?? sel.length} 个任务`);
    } catch (e: any) {
      show("批量删除失败: " + e.message);
    }
  }

  function statusOf(t: any) {
    if (isDone(t)) return { state: "完成", cls: "done", pct: 100 };
    if (isFailed(t)) return { state: "失败", cls: "failed", pct: t.progress || 0 };
    if (isCancelled(t)) return { state: "取消", cls: "paused", pct: t.progress || 0 };
    if (isPaused(t)) return { state: "暂停", cls: "paused", pct: t.progress || 0 };
    if (t.status === "queued") return { state: "排队", cls: "", pct: 0 };
    return { state: `${t.progress || 0}%`, cls: "", pct: t.progress || 0 };
  }
  /** 失败原因摘要：一行可读文本，优先取分类标题 + 具体信息。 */
  function reasonOf(t: any): string {
    const e = t.error || {};
    const msg = (e.message || "").trim();
    const title = (e.title || "").trim();
    if (title && msg && title !== msg) return `${title}：${msg}`;
    return title || msg || "任务失败（未记录原因，请查看服务日志）";
  }
  function iconOf(t: any): [string, string] {
    if (isDone(t)) return ["ok", "✓"];
    if (isFailed(t)) return ["bad", "!"];
    const s = (t.stage || "").toLowerCase();
    if (s.includes("总结") || s.includes("章节") || s.includes("分析")) return ["ai", "✨"];
    if (s.includes("asr") || s.includes("字幕") || s.includes("转写") || s.includes("标点") || s.includes("校准")) return ["asr", "✎"];
    return ["", "⬇"];
  }

  return (
    <div>
      <div className="pagehead">
        <div>
          <div className="eyebrow">TASK CENTER</div>
          <h1>任务管理</h1>
          <p className="sub">集中查看导入、转写、AI 处理、字幕校准等后台任务，可随时暂停、重试或取消。</p>
        </div>
        <div className="top-actions">
          <button
            className="btn"
            onClick={async () => {
              for (const t of tasks.filter((x) => x.status === "running")) {
                try { await api.taskControl(t.id, "pause"); } catch {}
              }
              await loadTasks();
              show("已暂停全部进行中任务");
            }}
          >
            全部暂停
          </button>
        </div>
      </div>

      <div className="tstat-row">
        <div className="tstat running"><div className="label">进行中</div><strong>{counts.running}</strong><em>正在处理</em></div>
        <div className="tstat"><div className="label">排队等待</div><strong>{counts.queued}</strong><em>等待开始</em></div>
        <div className="tstat done"><div className="label">已完成</div><strong>{counts.done}</strong><em>可去视频库查看</em></div>
        <div className="tstat failed"><div className="label">失败 / 暂停</div><strong>{counts.failed}</strong><em>需要处理</em></div>
      </div>

      <div className="tasktable">
        <div className="tthead">
          <label className="tsel-all" title="全选可删除的任务（已结束的）">
            <input type="checkbox" checked={allSelected} disabled={selectableInList.length === 0} onChange={toggleSelectAll} />
          </label>
          <h2>全部任务</h2>
          {sel.length > 0 && (
            <div className="tbulk">
              <span>已选 {sel.length} 项</span>
              <button className="btn soft danger" onClick={deleteSelected}>批量删除</button>
              <button className="chip" onClick={() => setSel([])}>取消选择</button>
            </div>
          )}
          <div className="tfilters">
            {([["all", "全部"], ["active", "进行中"], ["done", "已完成"], ["failed", "失败"]] as const).map(([k, l]) => (
              <button key={k} className={"chip" + (filter === k ? " selected" : "")} onClick={() => setFilter(k as any)}>{l}</button>
            ))}
          </div>
        </div>

        {list.length === 0 ? (
          <div className="task-empty">当前没有任务。去「导入视频」新建任务吧。</div>
        ) : (
          list.map((t) => {
            const st = statusOf(t);
            const [ic, glyph] = iconOf(t);
            const nm = nameOf(t);
            return (
              <div key={t.id} className={"task-row " + st.cls + (sel.includes(t.id) ? " picked" : "")}>
                <label className="task-check" title={selectable(t) ? "选择" : "运行中的任务请先取消"}>
                  <input type="checkbox" checked={sel.includes(t.id)} disabled={!selectable(t)} onChange={() => toggleSel(t.id)} />
                </label>
                <div className={"ttype " + ic}>{glyph}</div>
                <div className="rmain">
                  <div className="rname" title={nm}>{nm}</div>
                  <div className="rmeta">
                    <span>{t.payload?.source || t.source_url || "本地 / 批量导入"}</span>
                    <span>{t.stage || (t.status === "queued" ? "排队等待" : t.status)}</span>
                  </div>
                  {isFailed(t) && (
                    <div className="rerr" title={reasonOf(t)}>
                      <span className="rerr-ico">!</span>
                      <span className="rerr-text">{reasonOf(t)}</span>
                      <button className="rerr-more" onClick={() => setFailDetail(t)}>失败详情</button>
                    </div>
                  )}
                </div>
                <div className="rprog">
                  <div className="rbar"><i style={{ width: `${st.pct}%` }} /></div>
                  <div className="rpct">{st.pct}%</div>
                </div>
                <div className="rstate">{st.state}</div>
                <div className="tbtns">
                  {isDone(t) && t.result?.video?.id && (
                    <button className="tbtn" onClick={() => onOpenVideo(t.result.video.id)}>查看</button>
                  )}
                  {!isDone(t) && (isFailed(t) || isCancelled(t)) && (
                    <button className="tbtn warn" onClick={() => act(t.id, "retry")}>重试</button>
                  )}
                  {!isDone(t) && !isFailed(t) && !isCancelled(t) && (
                    isPaused(t)
                      ? <button className="tbtn" onClick={() => act(t.id, "resume")}>继续</button>
                      : <button className="tbtn" onClick={() => act(t.id, "pause")}>暂停</button>
                  )}
                  {!isDone(t) && !isCancelled(t) && (
                    <button className="tbtn" onClick={() => act(t.id, "cancel")}>取消</button>
                  )}
                  <button className="tbtn danger" disabled={!selectable(t)} title={selectable(t) ? "删除任务" : "请先暂停/取消"} onClick={() => deleteOne(t)}>删除</button>
                </div>
              </div>
            );
          })
        )}
      </div>

      {failDetail && (
        <FailDetailModal task={failDetail} onClose={() => setFailDetail(null)} show={show} />
      )}
    </div>
  );
}

/** 失败详情：把「哪一步失败 / 错误码 / 原因 / 处理建议 / 原始输出」摊开，并支持一键复制诊断信息。 */
function FailDetailModal({ task, onClose, show }: {
  task: any;
  onClose: () => void;
  show: (m: string) => void;
}) {
  const e = task.error || {};
  const name = task.title || task.result?.video?.title || task.payload?.source || "导入任务";
  const rows: [string, string][] = [
    ["失败阶段", e.stage || task.stage || "—"],
    ["错误码", e.code || "—"],
    ["原因", e.message || "—"],
    ["发生时间", e.at ? new Date(e.at).toLocaleString() : "—"],
  ];

  function copyAll() {
    const lines = [
      `任务：${name}`,
      `来源：${task.payload?.source || task.source_url || "—"}`,
      `任务ID：${task.id}`,
      ...rows.map(([k, v]) => `${k}：${v}`),
      `处理建议：${e.hint || "—"}`,
      e.detail ? `原始输出：\n${e.detail}` : "",
    ].filter(Boolean);
    const text = lines.join("\n");
    navigator.clipboard?.writeText(text).then(
      () => show("诊断信息已复制"),
      () => show("复制失败，请手动选中文本复制")
    );
  }

  return (
    <div className="modalback" onClick={(ev) => ev.target === ev.currentTarget && onClose()}>
      <div className="modal fdm">
        <div className="fdm-head">
          <div>
            <div className="eyebrow">FAILURE DETAIL</div>
            <h2>失败详情</h2>
          </div>
          <button className="im-x" onClick={onClose} aria-label="关闭">×</button>
        </div>

        <div className="fdm-name" title={name}>{name}</div>

        <div className="fdm-rows">
          {rows.map(([k, v]) => (
            <div key={k} className="fdm-row">
              <span className="fdm-k">{k}</span>
              <span className={"fdm-v" + (k === "错误码" ? " mono" : "")}>{v}</span>
            </div>
          ))}
        </div>

        {e.hint && (
          <div className="fdm-hint">
            <b>处理建议</b>
            <p>{e.hint}</p>
          </div>
        )}

        {e.detail && (
          <>
            <div className="fdm-sub">原始输出（已脱敏）</div>
            <pre className="fdm-detail">{e.detail}</pre>
          </>
        )}

        <div className="modalfoot" style={{ marginTop: 14 }}>
          <button className="btn" onClick={copyAll}>复制诊断信息</button>
          <button className="btn primary" onClick={onClose}>知道了</button>
        </div>
      </div>
    </div>
  );
}

function ReplaceModal({ videoId, onClose, onDone, show }: {
  videoId: string;
  onClose: () => void;
  onDone: () => void | Promise<void>;
  show: (m: string) => void;
}) {
  const [oldS, setOldS] = useState("");
  const [newS, setNewS] = useState("");
  const [busy, setBusy] = useState(false);

  async function apply() {
    if (!oldS.trim()) return show("请输入要替换的旧写法");
    setBusy(true);
    try {
      const r = await fetch(`/api/videos/${videoId}/subtitle-replace`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old: oldS.trim(), new: newS }),
      }).then((x) => x.json());
      if (r.ok === false) throw new Error(r.detail || "替换失败");
      show(`已替换 ${r.replaced} 处`);
      await onDone();
    } catch (e: any) {
      show("替换失败: " + e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modalback" onClick={(e) => e.target === e.currentTarget && !busy && onClose()}>
      <div className="modal" style={{ width: "min(520px,96%)" }}>
        <h2>名词替换（全局）</h2>
        <p>把本视频当前主字幕里的旧写法，全部替换为正确写法。改动可在「查看改动」里追溯。</p>
        <div className="gloss-add">
          <input placeholder="旧写法，如：金州科技" value={oldS} onChange={(e) => setOldS(e.target.value)} />
          <input placeholder="新写法，如：镜舟科技" value={newS} onChange={(e) => setNewS(e.target.value)} />
        </div>
        <div className="meta" style={{ marginTop: 8 }}>提示：仅作用于本视频当前主字幕；替换后如需回退，可在「查看改动」中核对。</div>
        <div className="modalfoot" style={{ marginTop: 14 }}>
          <button className="btn" disabled={busy} onClick={onClose}>取消</button>
          <button className="btn primary" disabled={busy} onClick={apply}>{busy ? <span className="spin" /> : "应用替换"}</button>
        </div>
      </div>
    </div>
  );
}

