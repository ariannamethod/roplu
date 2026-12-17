"""Bounded, opt-in guest JSON transported over the provider serial console."""

import base64
import json
import re
from roplu.state.documents import _object, load_object
from roplu.provisioning.core import Context, digest, write
from roplu.evidence.records import canonical

LIMIT = 2048


def emit(marker: str) -> str:
    # Send one short record at a time. Never evaluate output from the guest.
    return f"""if [ "$status" = PASS ]; then
  size=$(wc -c <output)
  if [ "$size" -gt 0 ] && [ "$size" -le {LIMIT} ]; then
    checksum=$(sha256sum output | cut -d' ' -f1)
    for copy in 1 2; do
      base64 -w 96 output | awk -v p='{marker}' -v s="$checksum" '{{print p,"DATA",s,NR,$0}}' >/dev/ttyS0
      printf '%s END %s %s\\n' '{marker}' "$checksum" "$size" >/dev/ttyS0
    done
  else
    status=FAIL
  fi
fi
"""


def receive(ctx: Context, console: str, marker: str) -> bool:
    """Require an exact, consistent byte sequence before passing a job."""
    pattern = re.compile(
        re.escape(marker)
        + r" (DATA|END) ([a-f0-9]{64}) ([0-9]{1,4})(?: ([A-Za-z0-9+/=]{1,96}))?$"
    )
    hashes = set()
    lengths = set()
    chunks: dict[int, str] = {}
    for line in console.splitlines():
        match = pattern.search(line.strip())
        if not match:
            continue
        kind, sha, pos, chunk = match.groups()
        hashes.add(sha)
        index = int(pos)
        if kind == "END" and chunk is None and 1 <= index <= LIMIT:
            lengths.add(index)
        elif kind == "DATA" and chunk and 1 <= index <= (LIMIT + 71) // 72:
            if chunks.setdefault(index, chunk) != chunk:
                raise ValueError("conflicting output chunks")
        else:
            raise ValueError("invalid output frame")
    if len(hashes) > 1 or len(lengths) > 1:
        raise ValueError("conflicting output markers")
    if not lengths:
        return False
    (size,) = lengths
    expected = (size + 71) // 72
    if len(chunks) < expected:
        return False
    if set(chunks) != set(range(1, expected + 1)):
        raise ValueError("invalid output offsets")
    data = base64.b64decode("".join(chunks[n] for n in sorted(chunks)), validate=True)
    if len(data) != size or digest(data) not in hashes:
        raise ValueError("guest result checksum mismatch")
    value = json.loads(data.decode("utf-8"), object_pairs_hook=_object)
    if not isinstance(value, dict) or not value:
        raise ValueError("guest report must be a nonempty JSON object")
    report = canonical(value)
    if len(report) > LIMIT:
        raise ValueError("guest report too large")
    path = ctx.directory / "output.json"
    if path.is_symlink() or path.exists() and path.read_bytes() != report:
        raise ValueError("existing output differs")
    if not path.exists():
        write(path, report)
    ctx.save(output_sha256=digest(report), wire_sha256=digest(data))
    return True


def verified(ctx: Context) -> dict:
    expected = ctx.state.get("output_sha256")
    if ctx.config.get("output") != "json" or not expected:
        raise ValueError("no output digest")
    return load_object(ctx.directory / "output.json", LIMIT, expected_sha256=expected)
