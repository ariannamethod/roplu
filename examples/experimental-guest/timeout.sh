#!/bin/bash
# Run with --timeout 2. The child ignores TERM to exercise escalation.
set -eu
echo "Timeout fixture started"
( trap '' TERM; exec /bin/sleep 300 ) &
wait "$!"
echo "Timeout fixture exceeded expected test window" >&2
exit 1
