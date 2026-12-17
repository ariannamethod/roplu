// Real local workerd, Workers RPC, SQLite and alarms. Only the container is simulated.
// No request leaves the local process. Uses the sibling provider-edge lockfile.
import { createRequire, stripTypeScriptTypes } from "node:module";
import { readFile } from "node:fs/promises";
import { once } from "node:events";
const require = createRequire(new URL("../provider-edge/package.json", import.meta.url));
const { Miniflare, convertV4MiniflareOptions } = require("miniflare");
const code = await readFile(new URL("./worker.ts", import.meta.url),"utf8");
const simulation = String.raw`
export class FixtureLease extends Lease {
  get runtime() {
    const kv = this.ctx.storage.kv;
    return {
      get running() {return Boolean(kv.get("fixture"));},
      images:{base:"local-digest"},
      start(opts) {
        if (opts.enableInternet!==false || opts.image!=="local-digest") throw Error();
        kv.put("fixture",opts);
      },
      async inspect() {
        return kv.get("fixture") ?? null;
      },
      async destroy() {kv.delete("fixture");},
      async setInactivityTimeout() {},
      async exec(cmd,opts) {
        if (!this.running || cmd[0]!=="node") throw Error();
        if (cmd[1]==="--version") return {exitCode:Promise.resolve(0)};
        if(cmd[1]!=="-e" || opts.user!=="node" || opts.stdout!=="ignore" || opts.stderr!=="ignore") throw Error();
        const source = await new Response(opts.stdin).text();
        return {exitCode:Promise.resolve(source==="require('node:test')('ok',()=>{});" ? 0 : 1)};
      }
    };
  }
}
`;
const worker = new Miniflare(convertV4MiniflareOptions({
  script:stripTypeScriptTypes(code)+simulation,modules:true,host:"127.0.0.1",port:0,
  compatibilityDate:"2026-12-01",
  durableObjects:{LEASES:{className:"FixtureLease",useSQLite:true}},
  bindings:{APPROVED_SHA256:process.argv[2],ROPLU_CONTAINER_SIGNING_KEY:process.env.ROPLU_CONTAINER_SIGNING_KEY},
  outboundService:()=>new Response(null,{status:403}),
}));
try {
  const url=await worker.ready;
  if(url.hostname!=="127.0.0.1") throw Error("expected loopback");
  console.log(url.port);
  process.stdin.resume();
  await once(process.stdin,"end");
} finally {
  await worker.dispose();
}
