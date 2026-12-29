import { useEffect, useRef, useState } from "react";
import { fmtTime } from "./api";
import { configuration, ExtensionError, requestExtension, type Action, type Catalog, type Extension, type Panel } from "./extensionApi";
import "./extensions.css";

const labels: Record<string, string> = {
  storage: "读写插件自己的数据目录",
  subtitles: "读取当前视频字幕",
  "match.v1": "与其他已启用的插件匹配知识点",
};
const locked = "请启用登录并配置至少 32 个字符的独立密钥 VIDLEARN_AUTH_SECRET，再从同一站点登录。";
const channel = "vidlearn-extension-reset";

type Slot = { slot: "library"; manage: () => void } | { slot: "settings" } | { slot: "player"; videoId: string; seek?: (ms: number) => void };

export default function Extensions(props: Slot) {
  const [catalog, setCatalog] = useState<Catalog>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const controller = useRef<AbortController>();
  const updates = useRef<BroadcastChannel>();

  async function refresh(body?: ReturnType<typeof configuration>, message = ""): Promise<void> {
    controller.current?.abort();
    const request = new AbortController();
    controller.current = request;
    setBusy(true);
    setNotice(message);
    if (!body) setCatalog(undefined);
    try {
      const result = await requestExtension<Catalog>(body ? "configure" : "list", body ?? {}, request.signal);
      if (body) updates.current?.postMessage("reset");
      if (!request.signal.aborted) setCatalog(result);
    } catch (error) {
      if (request.signal.aborted) return;
      setCatalog(undefined);
      if (error instanceof ExtensionError && error.status === 409 && body) {
        return refresh(undefined, "插件配置已更新，请重新确认。");
      }
      setNotice(error instanceof ExtensionError && [401, 403].includes(error.status)
        ? locked : "无法读取插件配置，请检查安装目录或稍后重试。");
    } finally {
      if (controller.current === request) setBusy(false);
    }
  }

  useEffect(() => {
    const reset = () => { void refresh(); };
    if (typeof BroadcastChannel !== "undefined") {
      updates.current = new BroadcastChannel(channel);
      updates.current.onmessage = reset;
    }
    const restore = (event: PageTransitionEvent) => { if (event.persisted) reset(); };
    window.addEventListener("pageshow", restore);
    reset();
    return () => {
      controller.current?.abort();
      updates.current?.close();
      window.removeEventListener("pageshow", restore);
    };
  }, []);

  const settings = props.slot === "settings";
  const visible = (action: Action) => props.slot === "library" ? action.library : action.slot === props.slot;
  const list = catalog?.plugins.filter(p => settings || (p.enabled && p.actions.some(visible)));
  if (props.slot === "player" && !list?.length) return null;

  return (
    <section className="extensions" aria-label="插件">
      {props.slot === "library" && (
        <div className="sec-head">
          <h2>我的知识库</h2>
          {!!list?.length && <p>记录你亲手做过的项目和想学的内容。只有明确确认的做法才会标为已掌握。</p>}
          {busy && <p>读取中…</p>}
          {!busy && !notice && !list?.length && <p>请在设置的「插件管理」中启用知识库插件，再来记录项目和学习目标。</p>}
          {!list?.length && <button className="btn small" onClick={props.manage}>前往设置</button>}
        </div>
      )}
      {settings && (
        <>
          <div className="ext-head sec-head">
            <h2>插件管理</h2>
            <button className="btn small" disabled={busy} onClick={() => refresh()}>{busy ? "更新中…" : "刷新列表"}</button>
          </div>
          <p>按需启用管理员安装的插件。停用会撤销授权，保留插件的独立数据。</p>
        </>
      )}
      {notice && <p role="status">{notice}</p>}
      {settings && !!catalog?.invalid && <p role="alert">{catalog.invalid} 个插件未通过清单检查，已跳过。</p>}
      {settings && list?.length === 0 && (
        <div className="ext-box">
          <strong>尚无可用插件</strong>
          <p>将受信任的插件安装到服务器的 VIDLEARN_PLUGIN_DIR 目录，再刷新列表。</p>
        </div>
      )}
      {catalog && list?.map(plugin => (
        <article key={catalog.revision + ":" + plugin.id} className="ext-box">
          {settings && (
            <Management plugin={plugin} busy={busy}
              apply={(enabled, selected) => refresh(configuration(plugin, catalog.revision, enabled, selected))} />
          )}
          {plugin.enabled && plugin.actions.filter(visible).map(action => (
            <ActionForm key={action.id} action={action} plugin={plugin} context={props}
              revision={catalog.revision} busy={busy} invalidate={() => refresh(undefined, "内容有更新，请重新操作。")} />
          ))}
        </article>
      ))}
    </section>
  );
}

function Management({ plugin, busy, apply }: {
  plugin: Extension; busy: boolean; apply: (enabled: boolean, selected: string[]) => void;
}) {
  const [optional, setOptional] = useState(plugin.optional.filter(k => plugin.grants.includes(k)));
  return (
    <>
      <div className="ext-head">
        <strong>{plugin.name} <small>v{plugin.version}</small></strong>
        <span><i className={"mini-dot" + (plugin.enabled ? " on" : "")} /> {plugin.enabled ? "已启用" : "已停用"}</span>
      </div>
      <p>必需权限 · {plugin.permissions.map(k => labels[k] ?? k).join("、") || "无"}</p>
      {plugin.optional.map(key => (
        <label className="ext-permission" key={key}>
          <input type="checkbox" checked={optional.includes(key)} disabled={busy}
            onChange={event => {
              const next = event.target.checked ? [...optional, key] : optional.filter(k => k !== key);
              setOptional(next);
              if (plugin.enabled) apply(true, next);
            }} />
          {labels[key] ?? key}（可选）
        </label>
      ))}
      <button className={"btn small" + (plugin.enabled ? "" : " primary")} disabled={busy}
        onClick={() => apply(!plugin.enabled, optional)}>{plugin.enabled ? "停用插件" : "授权并启用"}</button>
    </>
  );
}

function ActionForm({ plugin, action, revision, context, invalidate, busy }: {
  plugin: Extension; action: Action; revision: string; context: Slot; invalidate: () => void; busy: boolean;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [panel, setPanel] = useState<Panel>();
  const request = useRef<AbortController>();
  useEffect(() => {
    if (context.slot === "library") void run({});
    return () => request.current?.abort();
  }, []);

  async function run(values: Record<string, string>, form?: HTMLFormElement) {
    if (pending || busy) return;
    const abort = new AbortController();
    request.current = abort;
    setPending(true);
    setError("");
    setPanel(undefined);
    try {
      const result = await requestExtension<Panel>("run", {
        id: plugin.id, revision, action: action.id, values,
        video_id: context.slot === "player" ? context.videoId : undefined,
      }, abort.signal);
      if (!abort.signal.aborted) {
        setPanel(result);
        if (context.slot !== "player" && form && !result.keep_input) HTMLFormElement.prototype.reset.call(form);
      }
    } catch (e) {
      if (abort.signal.aborted) return;
      if (e instanceof ExtensionError && [401, 403, 409].includes(e.status)) invalidate();
      else setError(e instanceof ExtensionError ? e.message : "连接失败，请稍后重试。");
    } finally {
      if (!abort.signal.aborted) setPending(false);
    }
  }

  return (
    <div className="ext-action">
      {context.slot === "player" && <strong>{plugin.name}</strong>}
      <form autoComplete="off" onSubmit={event => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        run(Object.fromEntries(action.fields.map(f => [f.id, String(data.get(f.id) ?? "").trim()])), event.currentTarget);
      }}>
        {action.fields.map(field => (
          <label key={field.id}>{field.label}{!field.required && "（选填）"}
            <input type="text" name={field.id} maxLength={4000} required={field.required} disabled={pending || busy} />
          </label>
        ))}
        <button className="btn soft small" disabled={pending || busy}>{pending ? "处理中…" : action.title}</button>
      </form>
      {error && <p role="alert">{error}</p>}
      {panel && (
        <div aria-live="polite">
          <p>{panel.message || (!panel.rows.length && "暂无结果")}</p>
          <div className="ext-results">
            {panel.rows.map((row, index) => (
              <div key={index}>
                {context.slot === "player" && row.start_ms != null && (
                  <button className="btn small soft" disabled={!context.seek || busy}
                    onClick={() => context.seek?.(row.start_ms!)}>{fmtTime(row.start_ms)}</button>
                )}
                <span>{row.text}</span>
                {row.remove_id && <button className="btn small" disabled={busy}
                  onClick={() => { if (window.confirm(row.confirm || "确定删除这条插件记录吗？")) run({ remove_id: row.remove_id! }); }}>删除</button>}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
