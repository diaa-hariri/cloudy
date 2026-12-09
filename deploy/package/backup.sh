#!/usr/bin/env bash
# Same as: sudo ./cloudy backup "$@"   (see ./cloudy help)
exec "$(dirname "$0")/cloudy" backup "$@"
