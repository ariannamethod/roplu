#!/bin/sh
set -eu
unset CDPATH
cd -P -- "$(dirname -- "$0")"
if [ "$#" -eq 0 ]; then
    set -- install
fi
exec /bin/sh ./roplu-kit "$@"
