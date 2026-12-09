#!/usr/bin/env bash
# Same as: sudo ./cloudy update "$@"   (see ./cloudy help)
exec "$(dirname "$0")/cloudy" update "$@"
