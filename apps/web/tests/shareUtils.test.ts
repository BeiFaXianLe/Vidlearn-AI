/** 分享链接纯逻辑单测（Node 内置 node:test，无第三方依赖）。 */
import test from "node:test";
import assert from "node:assert/strict";

import {
  buildShareUrl,
  copyShareUrl,
  COPY_FAILED_MESSAGE,
  COPY_OK_MESSAGE,
  formatShareExpiry,
  shareState,
  shareStateLabel,
} from "../src/shareUtils.ts";

const base = { url: "/s/abc_DEF-123", expires_at: 1_700_003_600, revoked_at: null };

test("相对分享路径拼成完整 URL", () => {
  assert.equal(buildShareUrl("/s/tok", "http://127.0.0.1:8000"), "http://127.0.0.1:8000/s/tok");
  assert.equal(buildShareUrl("/s/tok", "https://example.com"), "https://example.com/s/tok");
});

test("有效期状态：有效 / 已过期 / 已撤销", () => {
  const beforeExpiry = 1_700_003_599 * 1000;
  const atExpiry = 1_700_003_600 * 1000;
  assert.equal(shareState(base, beforeExpiry), "active");
  assert.equal(shareStateLabel(base, beforeExpiry), "有效");
  assert.equal(shareState(base, atExpiry), "expired");
  assert.equal(shareStateLabel(base, atExpiry), "已过期");
  const revoked = { ...base, revoked_at: base.expires_at - 10 };
  assert.equal(shareState(revoked, beforeExpiry), "revoked");
  assert.equal(shareStateLabel(revoked, beforeExpiry), "已撤销");
});

test("有效期展示标注 1 小时", () => {
  const text = formatShareExpiry(base);
  assert.match(text, /有效期 1 小时/);
  assert.match(text, /过期时间/);
});

test("复制成功与 clipboard 不存在 / writeText 拒绝两条失败路径", async () => {
  let copied = "";
  const ok = await copyShareUrl("http://x/s/tok", {
    writeText: async (t: string) => {
      copied = t;
    },
  });
  assert.deepEqual(ok, { ok: true, message: COPY_OK_MESSAGE });
  assert.equal(copied, "http://x/s/tok");

  const missing = await copyShareUrl("http://x/s/tok", undefined);
  assert.deepEqual(missing, { ok: false, message: COPY_FAILED_MESSAGE });

  const nullClipboard = await copyShareUrl("http://x/s/tok", null);
  assert.deepEqual(nullClipboard, { ok: false, message: COPY_FAILED_MESSAGE });

  const rejected = await copyShareUrl("http://x/s/tok", {
    writeText: async () => {
      throw new Error("denied");
    },
  });
  assert.deepEqual(rejected, { ok: false, message: COPY_FAILED_MESSAGE });
});
