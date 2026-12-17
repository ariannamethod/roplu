// Runs reviewed test modules on loopback. Never opens a provider account.
import { Miniflare, convertV4MiniflareOptions } from 'miniflare'
import { build } from 'esbuild'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
const [platform, root, expected] = process.argv.slice(2)
if (!/^roplu-[a-f0-9]{16}$/.test(expected)) throw Error('Expected a run ID')
const source = await readFile(join(root,'test.js'), 'utf8')
let observed
if (platform === 'netlify') {
  // Exercise the Web handler contract locally. No Netlify packaging or deployment.
  const outfile = join(root, 'out', 'test.mjs')
  await build({
    stdin: {
      contents: source + '\nexport default async request => Response.json(await check(request.headers.get("x-run")));',
      sourcefile: 'function.mjs',
      loader: 'js',
      resolveDir: root,
    },
    bundle: true,
    platform: 'node',
    format: 'esm',
    outfile,
  })
  const fn = await import(pathToFileURL(outfile))
  const response = await fn.default(new Request('https://example.invalid/',{headers:{'x-run':expected}}))
  if (!(response instanceof Response) || !response.ok) throw Error('Unexpected function response')
  observed = await response.json()
} else {
  const pages = platform === 'cf-pages'
  const handler = pages
    ? 'export const onRequest = async ({request}) => Response.json(await check(request.headers.get("x-run"))); export default { fetch(request) { return onRequest({request}) } };'
    : 'export default {async fetch(request) {return Response.json(await check(request.headers.get("x-run")))}};'
  const worker = new Miniflare(convertV4MiniflareOptions({
    script: source + '\n' + handler, modules:true, host:'127.0.0.1', port:0,
    compatibilityDate:'2025-09-01', outboundService: () => new Response(null,{status:403})
  }))
  try {
    const response=await worker.dispatchFetch('https://example.invalid/test',{headers:{'x-run':expected}})
    observed=await response.json()
  } finally {
    await worker.dispose()
  }
}
if (observed !== expected) throw Error('Test failed')
console.log(JSON.stringify({run:expected, result:'passed'}))
