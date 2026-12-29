#!/bin/sh
set -eu
exec /usr/local/bin/python3 -EsB /opt/bilayers/wrapper.py "$@"
