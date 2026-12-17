import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import worker from "./worker.mjs";

const receipt = {
  artifact_digest: "sha256:" + "a".repeat(64),
  outcome: "SUCCEEDED",
  record_digest: "sha256:" + "b".repeat(64),
  released: true,
  schema: "roplu.verified-test.v1",
};
const raw = JSON.stringify(receipt);
const hash = data => createHash("sha256").update(data).digest("hex");
const url = data => "https://local.invalid/v1/receipts/" + hash(data);
const kv = data => ({
  RECEIPTS: {
    async get(key, type) {
      assert.equal(type, "arrayBuffer");
      assert.match(key, /^[a-f0-9]{64}$/);
      return data === null ? null : new TextEncoder().encode(data).buffer;
    },
  },
});

test("serves only canonical, digest-pinned, released success", async () => {
  const res = await worker.fetch(new Request(url(raw)), kv(raw));
  assert.equal(res.status, 200);
  assert.equal(await res.text(), raw);
  assert.equal(res.headers.get("Cache-Control"), "no-store");
});

test("refuses missing, changed and unexpected data including additional fields", async () => {
  const read = data => worker.fetch(new Request(url(raw)), kv(data));
  assert.equal((await read(null)).status, 404);
  assert.equal((await read(raw + " ")).status, 502);
  for (const body of [
    { ...receipt, extra: "refuse" }, { ...receipt, released: false },
    { ...receipt, outcome: "FAILED" }, { ...receipt, record_digest: ["wrong"] },
    { ...receipt, artifact_digest: "sha256:short" },
  ]) {
    const data = JSON.stringify(body);
    assert.equal((await worker.fetch(new Request(url(data)), kv(data))).status, 502);
  }
});

test("no writes or arbitrary lookup paths", async () => {
  const req = new Request(url(raw), { method: "POST" });
  assert.equal((await worker.fetch(req, {})).status, 405);
  for (const path of ["?data=1", "/", "A"]) {
    assert.equal((await worker.fetch(new Request(url(raw) + path), {})).status, 404);
  }
});
