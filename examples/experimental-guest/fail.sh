#!/bin/bash
echo "Intentional failure fixture on stdout"
echo "Intentional failure fixture on stderr" >&2
exit 42
