#!/usr/bin/env bash
set -euo pipefail

OPA_IMAGE=openpolicyagent/opa:1.8.0@sha256:0917dda453560b65798d3c78caed0376c4db0708f1e4df5724058a5dfd412948

for opa_command in \
  "fmt --fail /bundle/policies" \
  "check /bundle/policies /bundle/data.json" \
  "test -v /bundle/policies /bundle/data.json"
do
  # shellcheck disable=SC2086
  docker run --rm -v "$PWD/opa:/bundle:ro" "$OPA_IMAGE" $opa_command
done
