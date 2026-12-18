#!/bin/bash
set -eu
python3 /tests/score.py /evidence /logs/verifier
test -s /logs/verifier/reward.json
