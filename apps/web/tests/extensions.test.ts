import test from "node:test";
import assert from "node:assert/strict";
import { configuration, ExtensionError, requestExtension } from "../src/extensionApi.ts";

const plugin = {
  id: "outline", name: "章节", version: "1", enabled: false, permissions: ["subtitles"],
  optional: ["match.v1"], grants: [], actions: [],
};

test("启用只授予必需权限和用户勾选的可选权限，停用撤销全部权限", () => {
  assert.deepEqual(configuration(plugin, "a", true, []), {
    id: "outline", revision: "a", enabled: true, grants: ["subtitles"],
  });
  assert.deepEqual(configuration(plugin, "b", true, ["match.v1", "storage"]).grants, ["subtitles", "match.v1"]);
  assert.deepEqual(configuration(plugin, "c", false, ["match.v1"]).grants, []);
});

test("插件调用使用同源私有通道，冲突交给页面刷新", async t => {
  const controller = new AbortController();
  const body = { id: "outline", revision: "old", action: "search", values: { query: "转写" } };
  t.mock.method(globalThis, "fetch", async (url: string, options: RequestInit) => {
    assert.equal(url, "/api/extensions/run");
    assert.equal(options.method, "POST");
    assert.equal(options.mode, "same-origin");
    assert.equal(options.cache, "no-store");
    assert.equal(new Headers(options.headers).get("X-VidLearn-Extension"), "1");
    assert.equal(options.signal, controller.signal);
    assert.deepEqual(JSON.parse(String(options.body)), body);
    return Response.json({detail: "已变化"}, {status: 409});
  });
  await assert.rejects(requestExtension("run", body, controller.signal),
    (error: unknown) => error instanceof ExtensionError && error.status === 409);
});
