#!/bin/sh
set -eu

/usr/local/bin/kalip-init --mode 0600
exec "$@"
