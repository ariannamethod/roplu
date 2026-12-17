import { DurableObject } from "cloudflare:workers";

type RequestData = {
  profile: "node-test-v1";
  run: string;
  claim: string;
  sha256: string;
  seconds: number;
  action: "start" | "execute" | "remove" | "status";
  nonce: string;
  issued: number;
  source: string;
};
type Env = {
  LEASES: DurableObjectNamespace<Lease>;
  ROPLU_CONTAINER_SIGNING_KEY: string;
  APPROVED_SHA256: string;
};
type Phase = "arming" | "ready" | "sent" | "finished" | "closing" | "closed";
type State = Pick<RequestData, "claim" | "run" | "sha256" | "seconds"> & { phase: Phase; exit?: number };
const utf8 = new TextEncoder();
const hex = (b: ArrayBuffer) => Array.from(new Uint8Array(b), v => v.toString(16).padStart(2, "0")).join("");
function bytes(s: string) {
  if (!/^[a-f0-9]{64}$/.test(s)) throw Error("invalid request");
  return Uint8Array.from(s.match(/../g)!, v => parseInt(v, 16));
}

// Only this fixed launcher runs. The reviewed test arrives on stdin, never as shell text.
const runner = String.raw`
const fs=require("node:fs"), child=require("node:child_process");
const d=fs.mkdtempSync("/tmp/roplu-");
try {
  fs.writeFileSync(d+"/case.test.cjs",fs.readFileSync(0),{mode:384});
  const p=child.spawnSync(process.execPath,["--test","--test-isolation=none","case.test.cjs"],
    {cwd:d,env:{},timeout:Number(process.argv[1]),killSignal:"SIGKILL",stdio:"ignore"});
  process.exitCode=p.status===0 && !p.error ? 0 : 1;
} finally { fs.rmSync(d,{recursive:true,force:true}); }
`;

export class Lease extends DurableObject<Env> {
  protected get runtime(): Container {
    if (!this.ctx.container) throw Error("container unavailable");
    return this.ctx.container;
  }
  private read() { return this.ctx.storage.kv.get<State>("lease"); }
  private write(row: State) { this.ctx.storage.kv.put("lease", row); }

  private async inspect(row: State): Promise<boolean> {
    const info = await this.runtime.inspect();
    if (!info) {
      if (this.runtime.running) throw Error("container unresolved");
      return false;
    }
    if (info.labels.run !== row.run || info.labels.claim !== row.claim || info.labels.sha256 !== row.sha256) {
      throw Error("wrong owner");
    }
    return true;
  }

  private async close(row: State) {
    const current: State = { ...row, phase: "closing" };
    this.write(current);
    await this.ctx.storage.setAlarm(Date.now() + 60_000);
    if (await this.inspect(current)) await this.runtime.destroy();
    if (await this.inspect(current)) throw Error("still running");
    this.write({ ...current, phase:"closed" });
    // Retain a tombstone past the signature window. No test source is stored.
    await this.ctx.storage.setAlarm(Date.now() + 600_000);
  }

  async alarm() {
    const row = this.read();
    if (!row) return;
    if (row.phase === "closed" && !(await this.inspect(row))) {
      await this.ctx.storage.deleteAll();
      return;
    }
    await this.close(row);
  }

  async handle(input: RequestData) {
    const { run, claim, sha256, seconds, action, source } = input;
    const existing = this.read();
    if (existing && (existing.claim !== claim || existing.run !== run || existing.sha256 !== sha256 || existing.seconds !== seconds)) {
      throw Error("lease mismatch");
    }
    if (action === "start") {
      if (existing || this.runtime.running) throw Error("already claimed");
      const row: State = {run,claim,sha256,seconds,phase:"arming"};
      this.write(row);
      await this.ctx.storage.setAlarm(Date.now()+(seconds+120)*1000);
      if (this.read()?.phase !== "arming") throw Error("cancelled");
      const c=this.runtime;
      if (!c.images.base) throw Error("no approved image");
      c.start({image:c.images.base, enableInternet:false, instance:"lite",
        labels:{run,claim,sha256}, entrypoint:["node","-e","setTimeout(()=>{}, "+String((seconds+120)*1000)+")"]});
      await c.setInactivityTimeout((seconds+120)*1000);
      const ready=await c.exec(["node","--version"],{stdout:"ignore",stderr:"ignore"});
      if ((await ready.exitCode)!==0 || !(await this.inspect(row)) || this.read()?.phase!=="arming") throw Error("not ready");
      this.write({...row,phase:"ready"});
    } else if (action==="execute") {
      if (existing?.phase!=="ready") throw Error("execution already submitted or closed");
      this.write({...existing,phase:"sent"});
      if (!(await this.inspect(existing)) || this.read()?.phase!=="sent") throw Error("not ready");
      const proc=await this.runtime.exec(["node","-e",runner,String(seconds*1000)],{
        stdin:new Response(source).body!, stdout:"ignore",stderr:"ignore",user:"node"
      });
      const exit=await proc.exitCode;
      if (this.read()?.phase!=="sent") throw Error("already closed");
      this.write({...existing,phase:"finished",exit});
    } else if (action==="remove") {
      // A cancelled request that arrived before start must also fence a delayed start.
      await this.close(existing ?? {run,claim,sha256,seconds,phase:"closing"});
    }
    const final=this.read();
    if (!final) throw Error("unknown lease");
    return {phase:final.phase,exit:final.exit,running:await this.inspect(final),inspected:true};
  }
}

export default {
  async fetch(request: Request,env: Env): Promise<Response> {
    try {
      if (request.method!=="POST" || new URL(request.url).pathname!=="/v1/lease") return new Response(null,{status:404});
      const key=await crypto.subtle.importKey("raw",bytes(env.ROPLU_CONTAINER_SIGNING_KEY),
        {name:"HMAC",hash:"SHA-256"},false,["sign","verify"]);
      const body=await request.text();
      if (body.length>450_000 || !(await crypto.subtle.verify("HMAC",key,bytes(request.headers.get("X-Roplu-Mac")??""),
          utf8.encode("request\n"+body)))) throw Error("unauthorized");
      const data: RequestData=JSON.parse(body);
      const {source,...meta}=data;
      if (meta.profile!=="node-test-v1" || !/^roplu-[a-f0-9]{16}$/.test(meta.run)
          || !/^[a-f0-9]{32}$/.test(meta.claim) || !/^[a-f0-9]{32}$/.test(meta.nonce)
          || !/^[a-f0-9]{64}$/.test(meta.sha256)
          || !Number.isInteger(meta.issued) || Math.abs(Date.now()/1000-meta.issued)>60
          || !Number.isInteger(meta.seconds) || meta.seconds<15 || meta.seconds>180
          || !["start","execute","remove","status"].includes(meta.action)) throw Error("invalid request");
      if ((meta.action==="start" || meta.action==="execute") && meta.sha256!==env.APPROVED_SHA256) throw Error("not approved");
      if (meta.action==="execute") {
        const raw=utf8.encode(source);
        if (!raw.length || raw.length>65536 || hex(await crypto.subtle.digest("SHA-256",raw))!==meta.sha256) throw Error("test drift");
      } else if (source!=="") throw Error("unexpected input");
      const report=await env.LEASES.getByName(meta.run).handle(data);
      const payload=JSON.stringify({...meta,...report});
      const mac=hex(await crypto.subtle.sign("HMAC",key,utf8.encode("reply\n"+payload)));
      return new Response(payload,{headers:{"Content-Type":"application/json","X-Roplu-Mac":mac,"Cache-Control":"no-store"}});
    } catch {
      return new Response(null,{status:409});
    }
  }
};
