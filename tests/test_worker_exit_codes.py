"""Run the real worker under the local Node. Check each exit code and its line."""

import os
import shutil
import signal
import subprocess
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Timer
from typing import IO

from fake_engine import worker_line
from roplu.execution import workload

WORKER = Path(__file__).resolve().parents[1] / "src/roplu/worker.cjs"
ATTEMPT = "a" * 32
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
# Loaded before the worker. Report each new timer and fire the oldest on demand.
CLOCK = """
const { writeSync } = require('node:fs');
const timers = [];
globalThis.setTimeout = (fire, ms) => {
  timers.push(fire);
  writeSync(2, `${ms} ms\\n`);
};
process.on('SIGUSR2', () => {
  timers.shift()();
  writeSync(2, 'fired\\n');
});
"""
# Pass as soon as the host creates the file go.
WAITING = """
const fs = require('node:fs');
fs.writeFileSync('../started', '');
const poll = setInterval(() => {
  if (fs.existsSync('../go')) clearInterval(poll);
}, 5);
"""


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


def one_test(source: str) -> bytes:
    return workload.encode({"job.test.cjs": source})


def fill(writer: int) -> None:
    """Leave no room for even one more byte in a pipe."""
    os.set_blocking(writer, False)
    for size in (4096, 1):
        try:
            while True:
                os.write(writer, b"x" * size)
        except BlockingIOError:
            pass
    os.set_blocking(writer, True)


@unittest.skipUnless(NODE, "Node 22+ required")
class WorkerExitCodeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cwd = self.enterContext(TemporaryDirectory())

    def start(
        self,
        timeout_s: int = 30,
        attempt: str = ATTEMPT,
        stdout: int | IO[bytes] = subprocess.PIPE,
        preload: str = "",
    ) -> subprocess.Popen:
        for name in ("started", "go"):
            Path(self.cwd, name).unlink(missing_ok=True)
        env = {"ROPLU_TIMEOUT_S": str(timeout_s)}
        if attempt:
            env["ROPLU_ATTEMPT"] = attempt
        options = []
        if preload:
            script = Path(self.cwd, "preload.cjs")
            script.write_text(preload)
            options = ["--require", str(script)]
        process = subprocess.Popen(
            [str(NODE), *options, str(WORKER)],
            stdin=subprocess.PIPE,
            stdout=stdout,
            stderr=subprocess.PIPE,
            cwd=self.cwd,
            env=env,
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

    def check(self, payload: bytes, code: int, line: bool, **options) -> None:
        process = self.start(**options)
        output, errors = process.communicate(payload, timeout=60)
        expected = worker_line(ATTEMPT, payload, code) if line else b""
        self.assertEqual((process.returncode, output, errors), (code, expected, b""))

    def test_line_confirms_the_code_of_a_finished_test_run(self) -> None:
        self.check(one_test("console.log('test output')"), 0, line=True)
        self.check(one_test("throw new Error('test output')"), 1, line=True)
        # A helper file has no process of its own that could report a start.
        files = {"a.test.cjs": "require('./helper.cjs')", "helper.cjs": "0"}
        self.check(workload.encode(files), 0, line=True)

    def test_line_names_the_input_as_received(self) -> None:
        # Valid, but not the way Roplu or JSON.stringify would write it.
        self.check(b' { "job.test.cjs" : "\\u0030" }\n', 0, line=True)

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
                self.check(payload, 2, line=False)

    def test_killed_test_runner_is_a_result_only_after_a_test_started(self) -> None:
        # The test runner is the parent of each test file. Here the second never runs.
        kill = "process.kill(process.ppid, 'SIGKILL')"
        files = {"a.test.cjs": kill, "b.test.cjs": "0"}
        self.check(workload.encode(files), 2, line=True)
        killed = IN_RUNNER % "process.kill(process.pid, 'SIGKILL')"
        self.check(one_test("0"), 2, line=False, preload=killed)

    def test_run_that_could_not_start_leaves_no_line(self) -> None:
        os.chmod(self.cwd, 0o555)
        self.addCleanup(os.chmod, self.cwd, 0o755)
        if os.access(self.cwd, os.W_OK):
            self.skipTest("root ignores directory modes")
        self.check(one_test("0"), 2, line=False)

    def test_failure_before_a_test_file_starts_is_not_a_test_failure(self) -> None:
        failed = IN_RUNNER % "process.exitCode = 1"
        self.check(one_test("0"), 1, line=True, preload=failed)
        # The runner then fails to start a process and exits with 1 as well.
        missing = IN_RUNNER % "process.execPath = '/missing'"
        self.check(one_test("0"), 2, line=False, preload=missing)
        # Each test file needs its own process. Here only the first one gets it.
        first = f"require('node:fs').unlinkSync({START})"
        files = {"a.test.cjs": first, "b.test.cjs": "0"}
        self.check(workload.encode(files), 2, line=False)
        # With a mark left, even a passing run does not count.
        mark = f"require('node:path').join({START}, '../job.test.cjs')"
        left = one_test(f"require('node:fs').writeFileSync({mark}, '')")
        self.check(left, 2, line=False)

    def test_deadline_counts_as_a_timeout_only_after_a_test_file_started(self) -> None:
        files = workload.encode({"a.test.cjs": SLOW, "b.test.cjs": "0"})
        self.check(files, 124, line=True, timeout_s=7, preload=DEADLINE)
        hang = """{
          require('node:fs').writeFileSync('../started', '');
          Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0);
        }"""
        hanging = DEADLINE + IN_RUNNER % hang
        self.check(one_test("0"), 2, line=False, timeout_s=7, preload=hanging)
        process = self.start(timeout_s=1)
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(one_test("0"))
        process.stdin.flush()
        # Without an end of input, the worker cannot know that it has all of it.
        self.assertEqual(process.wait(timeout=60), 2)
        self.assertEqual(process.stdout.read(), b"")

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory modes")
    def test_failed_cleanup_keeps_the_test_result(self) -> None:
        source = (
            "const fs = require('node:fs');"
            "fs.mkdirSync('kept'); fs.writeFileSync('kept/file', '');"
            "fs.chmodSync('kept', 0o555);"
        )
        self.addCleanup(self.unlock)
        self.check(one_test(source), 0, line=True)
        self.check(one_test(source + "throw new Error()"), 1, line=True)

    def unlock(self) -> None:
        for path in Path(self.cwd).rglob("kept"):
            path.chmod(0o755)

    def test_log_that_takes_no_data_changes_no_exit_code(self) -> None:
        for log in ("closed", "full"):
            for source, code in (("0", 0), ("throw new Error()", 1), (SLOW, 124)):
                with self.subTest(log=log, code=code):
                    reader, writer = os.pipe()
                    with (
                        os.fdopen(reader, "rb") as end,
                        os.fdopen(writer, "wb") as pipe,
                    ):
                        if log == "full":
                            fill(writer)
                        else:
                            end.close()
                        process = self.start(7, stdout=pipe, preload=DEADLINE)
                        _, errors = process.communicate(one_test(source), timeout=60)
                        self.assertEqual((process.returncode, errors), (code, b""))

    def wait_until(self, condition: Callable[[], bool]) -> None:
        limit = time.monotonic() + 60
        while not condition():
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.01)

    def test_only_the_first_result_reaches_a_log_that_was_full(self) -> None:
        # The deadline and the end of the test run can both come while a full log
        # delays the exit. A second line would confirm a code that was not chosen.
        cwd, payload = Path(self.cwd), one_test(WAITING)
        for first, code in (("deadline", 124), ("test run", 0)):
            with self.subTest(first=first):
                reader, writer = os.pipe()
                with os.fdopen(reader, "rb") as log, os.fdopen(writer, "wb") as pipe:
                    fill(writer)
                    process = self.start(stdout=pipe, preload=CLOCK)
                    pipe.close()
                    watchdog = Timer(60, self.stop_group, (process.pid,))
                    watchdog.start()
                    self.addCleanup(watchdog.cancel)
                    assert process.stdin is not None and process.stderr is not None
                    said = process.stderr.readline
                    self.assertEqual(said(), b"30000 ms\n")
                    process.stdin.write(payload)
                    process.stdin.close()
                    process.stdin = None  # The cleanup must not flush it again.
                    self.wait_until((cwd / "started").exists)
                    if first == "deadline":
                        process.send_signal(signal.SIGUSR2)
                        self.assertEqual((said(), said()), (b"1000 ms\n", b"fired\n"))
                        (cwd / "go").touch()
                        # The worker removes the test files just before it reports.
                        self.wait_until(lambda: not list(cwd.glob("roplu-*")))
                    else:
                        (cwd / "go").touch()
                        self.assertEqual(said(), b"1000 ms\n")
                        process.send_signal(signal.SIGUSR2)
                        self.assertEqual(said(), b"fired\n")
                    lines = log.read().lstrip(b"x")
                    self.assertEqual(process.wait(timeout=60), code)
                    self.assertEqual(lines, worker_line(ATTEMPT, payload, code))

    def test_worker_without_an_attempt_stays_silent(self) -> None:
        self.check(one_test("0"), 0, line=False, attempt="")


if __name__ == "__main__":
    unittest.main()
