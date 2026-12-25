"""Run the real worker under the local Node and check what each exit code means."""

import os
import shutil
import signal
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.execution import workload

WORKER = Path(__file__).resolve().parents[1] / "src/roplu/worker.cjs"


def local_node() -> str | None:
    """Return a local Node 22 or later. An older one cannot run the worker."""
    tool = shutil.which("node")
    if tool is None:
        return None
    found = subprocess.run(
        [tool, "--version"], capture_output=True, text=True, timeout=30, check=False
    )
    major = found.stdout.strip().removeprefix("v").partition(".")[0]
    return tool if major.isdigit() and int(major) >= 22 else None


NODE = local_node()
# Report that the test file runs, then keep it running.
SLOW = "require('node:fs').writeFileSync('../started', ''); setTimeout(() => {}, 30000)"
# Loaded before the worker. A deadline of 7 s, its first timer, then passes as
# soon as something reports a start. The speed of this machine decides nothing.
DEADLINE = """
const { existsSync } = require('node:fs');
const wait = setTimeout;
if (process.env.ROPLU_TIMEOUT_S === '7') globalThis.setTimeout = (fire, ms) => {
  globalThis.setTimeout = wait;
  if (ms !== 7000) throw new Error('not the deadline');
  const poll = setInterval(() => {
    if (!existsSync('started')) return;
    clearInterval(poll);
    fire();
  }, 5);
  return poll;
};
"""
# Loaded into the worker and by it into Node's test runner, but not into a test.
IN_RUNNER = """
const child = require('node:child_process');
const { spawn } = child;
child.spawn = (file, args, options) => spawn(file, ['--require', __filename, ...args], options);
if (process.execArgv.includes('--test')) %s;
"""
# In a test file: the script that reports its start. The marks are next to it.
START = "Object.keys(require.cache).find(name => name.endsWith('.start.cjs'))"


def one_test(source: str) -> bytes:
    return workload.encode({"job.test.cjs": source})


@unittest.skipUnless(NODE, "Node 22+ required")
class WorkerExitCodeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cwd = self.enterContext(TemporaryDirectory())

    def start(self, timeout_s: int = 30, runner: str = "0") -> subprocess.Popen:
        Path(self.cwd, "started").unlink(missing_ok=True)
        preload = Path(self.cwd, "preload.cjs")
        preload.write_text(DEADLINE + IN_RUNNER % runner)
        process = subprocess.Popen(
            [str(NODE), "--require", str(preload), str(WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=self.cwd,
            env={"ROPLU_TIMEOUT_S": str(timeout_s)},
            start_new_session=True,
        )
        self.addCleanup(process.communicate)
        self.addCleanup(self.stop_group, process.pid)
        return process

    def stop_group(self, group: int) -> None:
        """Outside a container, a test process can outlive the worker."""
        try:
            os.killpg(group, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def check(self, payload: bytes, code: int, **options) -> None:
        process = self.start(**options)
        output, _ = process.communicate(payload, timeout=60)
        self.assertEqual((process.returncode, output), (code, b""))

    def test_code_of_a_finished_test_run(self) -> None:
        self.check(one_test("console.log('test output')"), 0)
        self.check(one_test("throw new Error('test output')"), 1)
        # A helper file has no process of its own that could report a start.
        files = {"a.test.cjs": "require('./helper.cjs')", "helper.cjs": "0"}
        self.check(workload.encode(files), 0)

    def test_rejected_input_never_looks_like_a_test_result(self) -> None:
        for payload in (
            b"",
            b"{",
            one_test("0")[:-3],
            b"[]",
            b'{"job.cjs":"0"}',
            b'{"../job.test.cjs":"0"}',
            b'{"job.test.cjs":0}',
            b'{"job.test.cjs":"\xff"}',
        ):
            with self.subTest(payload=payload):
                self.check(payload, 2)

    def test_lost_test_runner_is_not_a_test_failure(self) -> None:
        # The test runner is the parent of each test file.
        self.check(one_test("process.kill(process.ppid, 'SIGKILL')"), 2)

    def test_failure_before_a_test_file_starts_is_not_a_test_failure(self) -> None:
        self.check(one_test("0"), 1, runner="process.exitCode = 1")
        # The runner then fails to start a process and exits with 1 as well.
        self.check(one_test("0"), 2, runner="process.execPath = '/missing'")
        # Each test file needs its own process. Here only the first one gets it.
        first = f"require('node:fs').unlinkSync({START})"
        files = {"a.test.cjs": first, "b.test.cjs": "0"}
        self.check(workload.encode(files), 2)
        # With a mark left, even a passing run does not count.
        mark = f"require('node:path').join({START}, '../job.test.cjs')"
        self.check(one_test(f"require('node:fs').writeFileSync({mark}, '')"), 2)

    def test_deadline_counts_as_a_timeout_only_after_a_test_file_started(self) -> None:
        files = workload.encode({"a.test.cjs": SLOW, "b.test.cjs": "0"})
        self.check(files, 124, timeout_s=7)
        hang = """{
          require('node:fs').writeFileSync('../started', '');
          Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0);
        }"""
        self.check(one_test("0"), 2, timeout_s=7, runner=hang)
        process = self.start(timeout_s=1)
        assert process.stdin is not None
        process.stdin.write(one_test("0"))
        process.stdin.flush()
        # Without an end of input, the worker cannot know that it has all of it.
        self.assertEqual(process.wait(timeout=60), 2)

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory modes")
    def test_failed_cleanup_keeps_the_test_result(self) -> None:
        source = (
            "const fs = require('node:fs');"
            "fs.mkdirSync('kept'); fs.writeFileSync('kept/file', '');"
            "fs.chmodSync('kept', 0o555);"
        )
        self.addCleanup(self.unlock)
        self.check(one_test(source), 0)
        self.check(one_test(source + "throw new Error()"), 1)

    def unlock(self) -> None:
        for path in Path(self.cwd).rglob("kept"):
            path.chmod(0o755)
