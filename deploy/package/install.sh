#!/usr/bin/env bash
# Same as: sudo ./cloudy install "$@"   (see ./cloudy help)
exec "$(dirname "$0")/cloudy" install "$@"
