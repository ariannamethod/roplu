#!/bin/bash
# Commit this fixture to the trusted repository. Request smoke-output as an artifact.
set -eu
if [ "$(/usr/bin/uname -s)" != Darwin ] || [ "$(/usr/bin/uname -m)" != x86_64 ]; then
    echo "Expected an Intel macOS guest" >&2
    exit 1
fi
test "$(/usr/bin/git rev-parse --verify HEAD)" = "${MACOS_RUN_SHA:?}"
test -d "${HOME:?}" && test -d "${TMPDIR:?}"
mkdir -p smoke-output
{
    /usr/bin/uname -a
    /usr/bin/sw_vers
    /usr/bin/git --version
    /usr/bin/xcodebuild -version 2>/dev/null || echo "Xcode unavailable"
    printf 'commit=%s\nrun_id=%s\n' "$MACOS_RUN_SHA" "${MACOS_RUN_ID:?}"
} > smoke-output/facts.txt
cat smoke-output/facts.txt
echo "SMOKE OK"
