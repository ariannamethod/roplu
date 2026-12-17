// Cloudflare Workers module. Bind RECEIPTS to an operator-curated KV namespace.
// Only return a compact, digest-addressed receipt. Never fetch an upstream URL.
const digest = /^sha256:[0-9a-f]{64}$/;

export default {
  async fetch(request, env) {
    if (request.method !== "GET") {
      return new Response(null, { status: 405, headers: { Allow: "GET" } });
    }
    const url = new URL(request.url);
    const match = /^\/v1\/receipts\/([0-9a-f]{64})$/.exec(url.pathname);
    if (!match || url.search) return new Response(null, { status: 404 });
    try {
      const data = await env.RECEIPTS.get(match[1], "arrayBuffer");
      if (data === null) return new Response(null, { status: 404 });
      if (!(data instanceof ArrayBuffer) || data.byteLength > 512) throw Error();
      const hash = await crypto.subtle.digest("SHA-256", data);
      const hex = Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, "0")).join("");
      if (hex !== match[1]) throw Error();
      const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(data);
      const doc = JSON.parse(text);
      const expected = {
        artifact_digest: doc.artifact_digest,
        outcome: "SUCCEEDED",
        record_digest: doc.record_digest,
        released: true,
        schema: "roplu.verified-test.v1",
      };
      if (JSON.stringify(expected) !== text ||
          typeof doc.record_digest !== "string" || !digest.test(doc.record_digest) ||
          typeof doc.artifact_digest !== "string" || !digest.test(doc.artifact_digest)) throw Error();
      return new Response(text, {
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          "Cache-Control": "no-store",
          "X-Content-Type-Options": "nosniff",
        },
      });
    } catch {
      return new Response(null, { status: 502 });
    }
  },
};
