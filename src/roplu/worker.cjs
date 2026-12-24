// Roplu worker v1. The container starts node -e in its private /tmp tmpfs.
'use strict';

const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { mkdtempSync, rmSync, writeFileSync } = require('node:fs');
const { join } = require('node:path');

const MAX_BYTES = 256 * 1024;
const MAX_FILES = 32;
const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,93}\.cjs$/;

async function readSnapshot() {
  const input = Buffer.alloc(MAX_BYTES);
  let used = 0;
  for await (const chunk of process.stdin) {
    if (used + chunk.length > MAX_BYTES) throw new Error();
    used += chunk.copy(input, used);
  }
  const text = new TextDecoder('utf-8', { fatal: true }).decode(input.subarray(0, used));
  const files = JSON.parse(text);
  if (!files || typeof files !== 'object' || Array.isArray(files)) throw new Error();
  const names = Object.keys(files).sort();
  if (names.length > MAX_FILES) throw new Error();
  for (const name of names) {
    if (!NAME.test(name) || typeof files[name] !== 'string' || !files[name].isWellFormed()) {
      throw new Error();
    }
  }
  const tests = names.filter(name => name.endsWith('.test.cjs'));
  if (!tests.length) throw new Error();
  return { files, names, tests };
}

async function runTests({ files, names, tests }) {
  const cwd = mkdtempSync('roplu-');
  try {
    for (const name of names) {
      writeFileSync(join(cwd, name), files[name], { flag: 'wx', mode: 0o600 });
    }
    // Run one file at a time even when the host exposes many CPUs.
    const child = spawn(process.execPath, ['--test', '--test-concurrency=1', ...tests], {
      cwd,
      env: {},
      stdio: 'ignore',
    });
    const [code] = await once(child, 'exit');
    return code ?? 2;
  } finally {
    // The container is discarded. A cleanup error must not replace the result.
    try {
      rmSync(cwd, { recursive: true, force: true });
    } catch {}
  }
}

async function run() {
  const seconds = process.env.ROPLU_TIMEOUT_S ?? '30';
  if (!/^[1-9][0-9]{0,3}$/.test(seconds) || Number(seconds) > 3600) return 2;

  // Cover a stalled stdin as well as the test runner. When this entrypoint
  // exits, Docker's init exits too, ending the private PID namespace. Until the
  // input is accepted no test runs, so that deadline is not a test timeout.
  let accepted = false;
  const deadline = setTimeout(() => process.exit(accepted ? 124 : 2), Number(seconds) * 1000);
  try {
    const snapshot = await readSnapshot();
    accepted = true;
    return await runTests(snapshot);
  } finally {
    clearTimeout(deadline);
  }
}

// Only exit status crosses the wrapper boundary.
run().then(code => { process.exitCode = code; }).catch(() => { process.exitCode = 2; });
