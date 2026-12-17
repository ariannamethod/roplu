"""Wrap a release manifest as inert data in a fixed Node test."""

import argparse
from base64 import b64encode
from pathlib import Path

from roplu.state.documents import load_object
from roplu.evidence.records import canonical
from roplu.execution.workload import encode, revision

_TEST = r"""const assert = require('node:assert/strict');
const test = require('node:test');
const manifest = JSON.parse(Buffer.from('DATA64', 'base64').toString('utf8'));
test('release manifest contains unique names, lengths and SHA-256 values', () => {
  assert.deepEqual(Object.keys(manifest).sort(), ['files', 'version']);
  assert.equal(typeof manifest.version, 'string');
  assert.match(manifest.version, /^[0-9]+\.[0-9]+\.[0-9]+$/);
  assert.ok(Array.isArray(manifest.files) && manifest.files.length > 0);
  const names = new Set();
  for (const file of manifest.files) {
    assert.deepEqual(Object.keys(file).sort(), ['bytes', 'name', 'sha256']);
    assert.match(file.name, /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,126}$/);
    assert.ok(!names.has(file.name));
    names.add(file.name);
    assert.ok(Number.isSafeInteger(file.bytes) && file.bytes >= 0);
    assert.match(file.sha256, /^[a-f0-9]{64}$/);
  }
});
"""


def prepare(source: Path, directory: Path) -> str:
    data = canonical(load_object(source, 65536))
    test = _TEST.replace("DATA64", b64encode(data).decode("ascii"))
    payload = encode({"manifest.test.cjs": test})
    directory.mkdir(mode=0o700)
    (directory / "manifest.test.cjs").write_bytes(test.encode())
    return revision(payload)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(prepare(args.source, args.directory))
