// Roplu worker v1. The container starts node -e in its private /tmp tmpfs.
'use strict';

const { spawn } = require('node:child_process');
const { createHash } = require('node:crypto');
const { once } = require('node:events');
const { mkdtempSync, rmSync, writeFileSync } = require('node:fs');
const { join } = require('node:path');

const MAX_BYTES = 256 * 1024;
const MAX_FILES = 32;
const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,93}\.cjs$/;
// The longest that a log which takes no data can delay the exit.
const LOG_MS = 1000;

// The digest of the input, set only after all of it was read and accepted.
let accepted;
let finished = false;

// An exit code can also come from a signal or from an engine that lost track of
// the container. This line tells the host which code the worker itself chose, for
// which attempt and which input. The code never depends on the line: if the log
// is closed or full, the worker exits without it.
//
// Only the first call counts. While a full log delays the exit, the deadline can
// pass or the test run can end, and a second line would confirm another code.
function finish(code, confirm = true) {
  if (finished) return;
  finished = true;
  const leave = () => process.exit(code);
  const attempt = process.env.ROPLU_ATTEMPT;
  if (!confirm || !attempt || !accepted) return leave();
  setTimeout(leave, LOG_MS);
  const line = JSON.stringify({ roplu: 1, attempt, input: accepted, exit: code });
  process.stdout.write(line + '\n', leave);
}

async function readSnapshot() {
  const input = Buffer.alloc(MAX_BYTES);
  let used = 0;
  for await (const chunk of process.stdin) {
    if (used + chunk.length > MAX_BYTES) throw new Error();
    used += chunk.copy(input, used);
  }
  const bytes = input.subarray(0, used);
  const files = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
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
  accepted = 'sha256:' + createHash('sha256').update(bytes).digest('hex');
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
  setTimeout(() => finish(accepted ? 124 : 2), Number(seconds) * 1000);
  return runTests(await readSnapshot());
}

// Only the exit status and the line above leave the worker, no test output.
// Without a finished test run there is no result to confirm, so no line either.
run().then(code => finish(code), () => finish(2, false));
