// Roplu worker v1. The container starts node -e in its private /tmp tmpfs.
'use strict';

const { spawn } = require('node:child_process');
const { createHash } = require('node:crypto');
const { once } = require('node:events');
const { existsSync, mkdtempSync, rmSync, writeFileSync } = require('node:fs');
const { join, resolve } = require('node:path');

const MAX_BYTES = 256 * 1024;
const MAX_FILES = 32;
const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,93}\.cjs$/;
// The longest that a log which takes no data can delay the exit.
const LOG_MS = 1000;
// The process of each test file loads this first and deletes the file's mark.
// The test runner loads it too, but only test files have a test context.
const START = `
const { unlinkSync } = require('node:fs');
const { basename, join } = require('node:path');
try {
  if (process.env.NODE_TEST_CONTEXT) unlinkSync(join(__dirname, basename(process.argv[1])));
} catch {}
`;

// One mark per test file. Node's test runner exits with 1 when a test fails, but
// also when it cannot start a test file. A mark that is left tells them apart.
let marks = [];
const started = mark => !existsSync(mark);

// The digest of the input, set only after all of it was read and accepted.
let accepted;
let finished = false;

// An exit code can also come from a signal or from an engine that lost track of
// the container. This line tells the host which code the worker itself chose, for
// which attempt and which input. The code never depends on the line: if the log
// is closed or full, the worker exits without it. Without a test result there is
// no code to confirm, so the worker exits with 2 and writes no line.
//
// Only the first call counts. While a full log delays the exit, the deadline can
// pass or the test run can end, and a second line would confirm another code.
function finish(code) {
  if (finished) return;
  finished = true;
  const leave = () => process.exit(code ?? 2);
  const attempt = process.env.ROPLU_ATTEMPT;
  if (code === undefined || !attempt) return leave();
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
  const waiting = mkdtempSync('roplu-');
  try {
    for (const name of names) {
      writeFileSync(join(cwd, name), files[name], { flag: 'wx', mode: 0o600 });
    }
    const start = resolve(waiting, '.start.cjs');
    writeFileSync(start, START);
    for (const name of tests) writeFileSync(join(waiting, name), '');
    marks = tests.map(name => join(waiting, name));
    // Run one file at a time even when the host exposes many CPUs.
    const options = ['--require', start, '--test', '--test-concurrency=1'];
    const child = spawn(process.execPath, [...options, ...tests], {
      cwd,
      env: {},
      stdio: 'ignore',
    });
    const [code] = await once(child, 'exit');
    // Something killed the test runner. That is a result only if a test had begun.
    if (code === null) return marks.some(started) ? 2 : undefined;
    return marks.every(started) ? code : undefined;
  } finally {
    // The container is discarded. A cleanup error must not replace the result.
    for (const directory of [cwd, waiting]) {
      try {
        rmSync(directory, { recursive: true, force: true });
      } catch {}
    }
  }
}

async function run() {
  const seconds = process.env.ROPLU_TIMEOUT_S ?? '30';
  if (!/^[1-9][0-9]{0,3}$/.test(seconds) || Number(seconds) > 3600) return undefined;

  // Cover a stalled stdin as well as the test runner. When this entrypoint
  // exits, Docker's init exits too, ending the private PID namespace. Before
  // the first test file starts, that deadline is not a test timeout.
  const expire = () => finish(marks.some(started) ? 124 : undefined);
  setTimeout(expire, Number(seconds) * 1000);
  return runTests(await readSnapshot());
}

// Only the exit status and the line above leave the worker, no test output.
run().then(finish, () => finish());
