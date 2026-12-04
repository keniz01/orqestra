#!/usr/bin/env bash
set -euo pipefail

docker run --rm \
  -v "$PWD/opa:/bundle:ro" \
  openpolicyagent/opa:1.8.0 \
  test -v /bundle/policies /bundle/data.json
