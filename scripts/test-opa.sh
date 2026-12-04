#!/usr/bin/env bash
set -euo pipefail

docker run --rm \
  -v "$PWD/opa:/bundle:ro" \
  openpolicyagent/opa:1.8.0@sha256:0917dda453560b65798d3c78caed0376c4db0708f1e4df5724058a5dfd412948 \
  test -v /bundle/policies /bundle/data.json
