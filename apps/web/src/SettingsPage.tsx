import Extensions from "./Extensions";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { enablePush, disablePush } from "./push";

/**
 * 设置页：身份认证门户 + 个人职业档案。
 *
 * 设计意图：设置是「配置层」，不该抢主内容区的戏。左侧锚点导航，右侧单列窄栏；
 * 认证渠道用「状态点」表达通没通，而不是堆卡片。
 */

type CredInfo = { ok?: boolean; status?: string; keys?: string[]; backend?: string };

type Profile = { career: string; tags: string[]; goal: string; industry: string };

const CHANNELS = [
  {
    id: "bilibili" as const,
    name: "哔哩哔哩",
    mark: "B",
    hint: "关注列表、收藏夹、1080P 高清等需要登录状态。",
    placeholder: "粘贴 SESSDATA 或完整 Cookie",
  },
  {
    id: "douyin" as const,
    name: "抖音",
    mark: "抖",
    hint: "私密作品、部分高清需要登录态；公开视频不登录也能下载。",
    placeholder: "ttwid / s_v_web_id / odin_tt …（可点右侧扫码）",
  },
];

export default function SettingsPage({ show }: { show: (m: string) => void }) {
  const [section, setSection] = useState<"auth" | "career" | "cost" | "extensions">("auth");
  const [cred, setCred] = useState<Record<string, CredInfo>>({});
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [tab, setTab] = useState<"bilibili" | "douyin">("bilibili");
  const [pending, setPending] = useState<Record<string, string>>({});

  const [profile, setProfile] = useState<Profile>({ career: "", tags: [], goal: "", industry: "" });
  const [careerTags, setCareerTags] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [autoSummaryOn, setAutoSummaryOn] = useState(true);
  const [costBusy, setCostBusy] = useState(false);
  const [pushBusy, setPushBusy] = useState(false);
  const [pushOn, setPushOn] = useState(false);
  const [pushNote, setPushNote] = useState("");
  const [qrOpen, setQrOpen] = useState(false);
  const [qrImg, setQrImg] = useState("");
  const [qrMsg, setQrMsg] = useState("");
  const [qrKind, setQrKind] = useState<"bilibili" | "douyin">("bilibili");
  const qrTimer = useRef<number | null>(null);
  const stopQrPoll = () => {
    if (qrTimer.current) {
      window.clearInterval(qrTimer.current);
      qrTimer.current = null;
    }
  };

  useEffect(() => () => stopQrPoll(), []);

  async function loadCreds() {
    for (const c of CHANNELS) {
      try {
        const r = await api.credentialStatus(c.id);
        setCred((s) => ({ ...s, [c.id]: r }));
      } catch {}
    }
  }
  async function loadProfile() {
    try {
      const r = await api.getProfile();
      if (r?.ok) {
        setProfile({
          career: r.profile?.career || "",
          tags: r.profile?.tags || [],
          goal: r.profile?.goal || "",
          industry: r.profile?.industry || "",
        });
        setCareerTags(r.career_tags || []);
      }
    } catch {}
  }
  async function loadAutoSummary() {
    try {
      const r = await api.getAutoSummary();
      if (r?.ok) setAutoSummaryOn(!!r.enabled);
    } catch {}
  }
  useEffect(() => {
    loadCreds();
    loadProfile();
    loadAutoSummary();
  }, []);

  async function toggleAutoSummary() {
    const next = !autoSummaryOn;
    setCostBusy(true);
    try {
      const r = await api.saveAutoSummary(next);
      if (r?.ok) {
        setAutoSummaryOn(!!r.enabled);
        show(next ? "已开启：导入/导出会自动生成 AI 总结" : "已关闭：导入/导出不再自动生成 AI 总结");
      }
    } catch (e: any) {
      show("保存失败: " + e.message);
    } finally {
      setCostBusy(false);
    }
  }

  async function saveCookie(pf: "bilibili" | "douyin") {
    const raw = (drafts[pf] || "").trim();
    if (!raw) return show("请先粘贴 Cookie");
    setPending((s) => ({ ...s, [pf]: "save" }));
    try {
      await api.setCredential(raw, pf);
      const st = await api.credentialStatus(pf);
      setCred((s) => ({ ...s, [pf]: st }));
      setDrafts((s) => ({ ...s, [pf]: "" }));
      show("已加密保存");
    } catch (e: any) {
      show("保存失败: " + e.message);
    } finally {
      setPending((s) => ({ ...s, [pf]: "" }));
    }
  }
  async function verifyCookie(pf: "bilibili" | "douyin") {
    setPending((s) => ({ ...s, [pf]: "verify" }));
    try {
      const r = await api.verifyCredential(pf);
      show(r.ok ? (r.uname ? "登录有效：" + r.uname : r.message || "检测通过") : "未通过：" + (r.message || ""));
      const st = await api.credentialStatus(pf);
      setCred((s) => ({ ...s, [pf]: st }));
    } catch (e: any) {
      show("检测失败: " + e.message);
    } finally {
      setPending((s) => ({ ...s, [pf]: "" }));
    }
  }
  async function clearCookie(pf: "bilibili" | "douyin") {
    try {
      await api.clearCredential(pf);
      const st = await api.credentialStatus(pf);
      setCred((s) => ({ ...s, [pf]: st }));
      show("已清除");
    } catch (e: any) {
      show("清除失败: " + e.message);
    }
  }
  async function douyinLogin() {
    setPending((s) => ({ ...s, douyin: "login" }));
    try {
      const r = await api.douyinCdpLogin();
      show(r?.ok ? r.message : "启动失败: " + (r?.message || ""));
    } catch (e: any) {
      show("启动浏览器失败: " + e.message);
    } finally {
      setPending((s) => ({ ...s, douyin: "" }));
    }
  }
  async function douyinFetch() {
    setPending((s) => ({ ...s, douyin: "fetch" }));
    try {
      const r = await api.douyinCdpCookie();
      if (r?.ok) {
        setCred((s) => ({ ...s, douyin: r }));
        show(`已采集 ${r.count} 项登录信息`);
      } else show("获取失败：" + (r?.message || ""));
    } catch (e: any) {
      show("获取失败: " + e.message);
    } finally {
      setPending((s) => ({ ...s, douyin: "" }));
    }
  }

  function toggleTag(t: string) {
    setProfile((p) => ({
      ...p,
      tags: p.tags.includes(t) ? p.tags.filter((x) => x !== t) : [...p.tags, t].slice(0, 6),
    }));
  }
  async function saveCareer() {
    setSaving(true);
    try {
      await api.saveProfile(profile);
      show("职业档案已保存，之后的 AI 总结会带上针对你的建议");
    } catch (e: any) {
      show("保存失败: " + e.message);
    } finally {
      setSaving(false);
    }
  }

  const connected = (id: string) => cred[id]?.status === "valid";

  async function startQr(kind: "bilibili" | "douyin") {
    stopQrPoll();
    setQrKind(kind);
    setQrImg("");
    setQrMsg("正在获取二维码…");
    setQrOpen(true);
    try {
      if (kind === "bilibili") {
        const r = await api.biliQr();
        if (!r.ok) {
          setQrMsg(r.message || "获取二维码失败");
          return;
        }
        setQrImg(r.image_data_url);
        setQrMsg("请用 B站 App 扫码");
        qrTimer.current = window.setInterval(async () => {
          try {
            const s = await api.biliQrStatus(r.key);
            if (s.status === "success") {
              stopQrPoll(); setQrOpen(false); setQrImg("");
              show("B站登录已更新"); loadCreds();
            } else if (s.status === "expired") {
              stopQrPoll(); setQrMsg("二维码已过期，请点击「重新获取」");
            } else {
              setQrMsg(s.message || "等待扫码");
            }
          } catch { /* ignore */ }
        }, 2000);
      } else {
        const r = await api.douyinQr();
        if (!r.ok) {
          setQrMsg(r.code === "no_browser"
            ? "服务器没有可用的浏览器，请到电脑端更新抖音登录"
            : (r.message || "获取二维码失败"));
          return;
        }
        setQrImg(r.image_data_url);
        setQrMsg("请用抖音 App 扫码");
        qrTimer.current = window.setInterval(async () => {
          try {
            const s = await api.douyinQrStatus(r.session);
            if (s.status === "success") {
              stopQrPoll(); setQrOpen(false); setQrImg("");
              show("抖音登录已更新"); loadCreds();
            } else if (s.status === "expired" || s.status === "error") {
              stopQrPoll(); setQrMsg("二维码已失效，请点击「重新获取」");
            } else {
              setQrMsg(s.message || "等待扫码");
            }
          } catch { /* ignore */ }
        }, 2000);
      }
    } catch (e: any) {
      setQrImg("");
      setQrMsg("获取失败: " + (e?.message || e));
    }
  }

  async function togglePush() {
    setPushBusy(true);
    setPushNote("");
    try {
      if (pushOn) {
        await disablePush();
        setPushOn(false);
        setPushNote("已关闭通知");
      } else {
        const r = await enablePush();
        if (r === "granted") {
          setPushOn(true);
          setPushNote("已开启，任务完成会通知你");
        } else if (r === "denied") {
          setPushNote("浏览器拒绝了通知权限，已降级为打开 App 查看进度");
        } else {
          setPushNote("当前环境不支持推送（需 HTTPS 且从桌面图标打开）");
        }
      }
    } catch (e: any) {
      setPushNote("操作失败: " + (e?.message || e));
    } finally {
      setPushBusy(false);
    }
  }

  return (
    <div className="setpage">
      <div className="sethead">
        <h1>设置</h1>
        <p className="sub">管理各平台的登录状态，告诉 AI 你是谁。</p>
      </div>

      <div className="setbody">
        <nav className="setnav" aria-label="设置分区">
          <button
            className={"setnav-item" + (section === "auth" ? " active" : "")}
            onClick={() => setSection("auth")}
          >
            <span>身份认证</span>
            <i className="dotrow">
              {CHANNELS.map((c) => (
                <i key={c.id} className={"mini-dot" + (connected(c.id) ? " on" : "")} />
              ))}
            </i>
          </button>
          <button
            className={"setnav-item" + (section === "career" ? " active" : "")}
            onClick={() => setSection("career")}
          >
            <span>个人职业</span>
            {profile.career ? <i className="mini-dot on" /> : null}
          </button>
          <button
            className={"setnav-item" + (section === "cost" ? " active" : "")}
            onClick={() => setSection("cost")}
          >
            <span>费用提醒</span>
            <i className={"mini-dot" + (autoSummaryOn ? " on" : "")} />
          </button>
          <button
            className={"setnav-item" + (section === "extensions" ? " active" : "")}
            onClick={() => setSection("extensions")}
          >
            <span>插件管理</span>
          </button>
        </nav>

        <div className="setmain">
          {section === "extensions" && <Extensions slot="settings" />}
          {section === "auth" && (
            <section aria-labelledby="auth-title">
              <div className="sec-head">
                <h2 id="auth-title">身份认证</h2>
                <p>认证一次，长期有效；不认证也能用，只是部分内容受限。</p>
              </div>

              <div className="chan-tabs" role="tablist">
                {CHANNELS.map((c) => (
                  <button
                    key={c.id}
                    role="tab"
                    aria-selected={tab === c.id}
                    className={"chan-tab" + (tab === c.id ? " on" : "")}
                    onClick={() => setTab(c.id)}
                  >
                    <b className={"chan-mark mark-" + c.id}>{c.mark}</b>
                    {c.name}
                    <i className={"status-dot" + (connected(c.id) ? " on" : "")} />
                  </button>
                ))}
              </div>

              {CHANNELS.filter((c) => c.id === tab).map((c) => (
                <div className="chan-body" key={c.id}>
                  <div className="chan-state">
                    <span className={"status-dot" + (connected(c.id) ? " on" : "")} />
                    <b>{connected(c.id) ? "已连接" : "未连接"}</b>
                    <span className="muted">
                      {connected(c.id)
                        ? `已保存 ${cred[c.id]?.keys?.length || 0} 项，本机加密存储`
                        : "尚未配置登录状态"}
                    </span>
                  </div>

                  <p className="chan-hint">{c.hint}</p>

                  <label className="field">
                    <span>粘贴 Cookie</span>
                    <textarea
                      value={drafts[c.id] || ""}
                      onChange={(e) => setDrafts((s) => ({ ...s, [c.id]: e.target.value }))}
                      placeholder={c.placeholder}
                      spellCheck={false}
                    />
                  </label>

                  <div className="act-row">
                    <button className="btn primary" disabled={!!pending[c.id]}
                      onClick={() => saveCookie(c.id)}>
                      {pending[c.id] === "save" ? "保存中…" : "保存"}
                    </button>
                    <button className="btn" disabled={!!pending[c.id]}
                      onClick={() => verifyCookie(c.id)}>
                      {pending[c.id] === "verify" ? "检测中…" : "检测登录"}
                    </button>
                    {c.id === "bilibili" && (
                      <button className="btn soft" disabled={!!pending[c.id]} onClick={() => startQr("bilibili")}>
                        扫码更新
                      </button>
                    )}
                    {c.id === "douyin" && (
                      <button className="btn soft" onClick={() => startQr("douyin")}>
                        手机扫码
                      </button>
                    )}
                    {c.id === "douyin" && (
                      <>
                        <button className="btn" disabled={!!pending[c.id]} onClick={douyinLogin}>
                          {pending[c.id] === "login" ? "启动中…" : "扫码登录"}
                        </button>
                        <button className="btn soft" disabled={!!pending[c.id]} onClick={douyinFetch}>
                          {pending[c.id] === "fetch" ? "采集…" : "从浏览器获取"}
                        </button>
                      </>
                    )}
                    {connected(c.id) && (
                      <button className="linkbtn" disabled={!!pending[c.id]}
                        onClick={() => clearCookie(c.id)}>
                        解除认证
                      </button>
                    )}
                  </div>

                  {c.id === "douyin" && (
                    <p className="foot-note">
                      扫码登录会打开一个独立浏览器窗口，登录后点「从浏览器获取」把登录状态取回来。
                    </p>
                  )}
                </div>
              ))}
              <div className="act-row" style={{ marginTop: 16, borderTop: "1px solid #eef1f7", paddingTop: 16 }}>
                <b style={{ fontSize: 13 }}>🔔 任务完成通知</b>
                <button className="btn" disabled={pushBusy} onClick={togglePush}>
                  {pushBusy ? "处理中…" : pushOn ? "关闭通知" : "开启通知"}
                </button>
                {pushNote && <span className="foot-note">{pushNote}</span>}
              </div>
              <p className="foot-note">
                开启后，视频生成完成/失败会推送到本机。需在 HTTPS 且从桌面图标打开的 PWA 下使用。
              </p>
            </section>
          )}

          {section === "career" && (
            <section aria-labelledby="career-title">
              <div className="sec-head">
                <h2 id="career-title">个人职业</h2>
                <p>填好之后，每份 AI 总结会多一段「这对你的职业有什么用」。</p>
              </div>

              <label className="field">
                <span>你的职业</span>
                <input
                  value={profile.career}
                  onChange={(e) => setProfile((p) => ({ ...p, career: e.target.value }))}
                  placeholder="例如：前端工程师、产品经理、中学教师"
                />
              </label>

              {careerTags.length > 0 && (
                <div className="field">
                  <span>常用标签（可多选，最多 6 个）</span>
                  <div className="tagpick">
                    {careerTags.map((t) => (
                      <button
                        key={t}
                        className={"tagchip" + (profile.tags.includes(t) ? " on" : "")}
                        onClick={() => toggleTag(t)}
                      >
                        {t}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              <label className="field">
                <span>所在行业 <em>选填</em></span>
                <input
                  value={profile.industry}
                  onChange={(e) => setProfile((p) => ({ ...p, industry: e.target.value }))}
                  placeholder="例如：互联网、教育、医疗"
                />
              </label>

              <label className="field">
                <span>近期想达成的目标 <em>选填</em></span>
                <textarea
                  value={profile.goal}
                  onChange={(e) => setProfile((p) => ({ ...p, goal: e.target.value }))}
                  placeholder="例如：半年内独立负责一个项目；想转做数据分析"
                  style={{ minHeight: 66 }}
                />
              </label>

              <div className="act-row">
                <button className="btn primary" disabled={saving} onClick={saveCareer}>
                  {saving ? "保存中…" : "保存职业档案"}
                </button>
                <span className="muted">只存在本机，不会上传</span>
              </div>
            </section>
          )}

          {section === "cost" && (
            <section aria-labelledby="cost-title">
              <div className="sec-head">
                <h2 id="cost-title">费用提醒</h2>
                <p>自动生成 AI 总结会调用云端 AI，按量计费。这里可以一键关掉它。</p>
              </div>

              <div className="chan-state">
                <span className={"status-dot" + (autoSummaryOn ? " on" : "")} />
                <b>{autoSummaryOn ? "自动生成 AI 总结：已开启" : "自动生成 AI 总结：已关闭"}</b>
                <span className="muted">
                  {autoSummaryOn ? "导入视频、导出资料时会自动生成总结" : "导入与导出都不会再自动生成总结"}
                </span>
              </div>

              <div className="act-row" style={{ marginTop: 16 }}>
                <button className="btn primary" disabled={costBusy} onClick={toggleAutoSummary}>
                  {costBusy ? "保存中…" : autoSummaryOn ? "关闭自动生成" : "开启自动生成"}
                </button>
              </div>

              <p className="foot-note">
                关闭只停止「自动」这一步：视频页的手动「生成总结」按钮仍然可用，字幕校准也不受影响。
                想省钱时关掉，需要时再手动点一次。
              </p>
            </section>
          )}
        </div>
      </div>

      {qrOpen && (
        <div className="pastemask" onClick={() => { stopQrPoll(); setQrOpen(false); }}>
          <div className="pastebox" onClick={(e) => e.stopPropagation()} style={{ textAlign: "center" }}>
            <h3>{qrKind === "bilibili" ? "B站扫码登录" : "抖音扫码登录"}</h3>
            <p className="pastehint">{qrMsg}</p>
            {qrImg && (
              <img src={qrImg} alt="登录二维码"
                style={{ width: 200, height: 200, margin: "8px auto", display: "block" }} />
            )}
            <div className="pasteacts">
              <button className="btn" onClick={() => { stopQrPoll(); setQrOpen(false); }}>关闭</button>
              <button className="btn primary" onClick={() => startQr(qrKind)}>重新获取</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
