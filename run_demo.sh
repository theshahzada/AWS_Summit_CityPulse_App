#!/usr/bin/env sh
# Start CityPulse in demo mode (scripted replies, no AWS account needed)
cd "$(dirname "$0")/app/CityPulseAgent" || exit 1
PY=python3; [ -x ../../.venv/bin/python ] && PY=../../.venv/bin/python
CITYPULSE_DEMO=1 exec "$PY" main.py
