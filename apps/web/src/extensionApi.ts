export type Action = {
  id: string;
  title: string;
  library?: boolean;
  slot: "settings" | "player";
  fields: { id: string; label: string; required: boolean }[];
};

export type Extension = {
  id: string;
  name: string;
  version: string;
  enabled: boolean;
  permissions: string[];
  optional: string[];
  grants: string[];
  actions: Action[];
};

export type Catalog = { revision: string; plugins: Extension[]; invalid?: number };
export type Panel = {
  message: string;
  keep_input?: boolean;
  rows: { text: string; start_ms?: number; remove_id?: string; confirm?: string }[];
};

export class ExtensionError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function requestExtension<T>(
  operation: "list" | "configure" | "run",
  body: object,
  signal: AbortSignal,
): Promise<T> {
  const response = await fetch("/api/extensions/" + operation, {
    method: "POST",
    mode: "same-origin",
    cache: "no-store",
    signal,
    headers: { "Content-Type": "application/json", "X-VidLearn-Extension": "1" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new ExtensionError(response.status, typeof error?.detail === "string" ? error.detail : "插件暂不可用");
  }
  return response.json();
}

export function configuration(plugin: Extension, revision: string, enabled: boolean, optional: string[]) {
  const grants = enabled ? [...plugin.permissions, ...plugin.optional.filter(key => optional.includes(key))] : [];
  return { id: plugin.id, revision, enabled, grants };
}
