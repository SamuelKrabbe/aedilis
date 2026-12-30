#!/bin/sh
# Starts Aedilis from wherever this folder is.
here="$(dirname "$(readlink -f "$0")")"
PYTHONPATH="$here${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m aedilis "$@"
