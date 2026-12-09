#!/usr/bin/env bash
# Same as: sudo ./cloudy restore "$@"   (see ./cloudy help)
exec "$(dirname "$0")/cloudy" restore "$@"
