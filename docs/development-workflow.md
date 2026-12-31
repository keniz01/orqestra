# Development and delivery workflow

This repository uses a tool-independent delivery path. Copilot, OpenCode, and
human contributors must use the same repository scripts; agent-specific
commands are only convenience wrappers.

## State machine

```text
inspect -> classify -> verify -> stage -> review -> commit -> push -> PR
  -> required checks -> merge
```

Never stage the entire worktree by default. Classify unrelated changes first,
then pass only intended paths to the shipping command.

## Commands

Run the complete local validation matrix:

```bash
./scripts/verify
```

Run repository-wide delivery checks:

```bash
python3 scripts/ship-check --ci
```

Create a branch, validate selected files, commit them with the required
trailer, push the branch, and open a pull request:

```bash
./scripts/ship-this \
  --branch feature/example \
  --message "Add example" \
  --title "Add example" \
  --body "Summary and validation details." \
  path/to/file1 path/to/file2
```

Branch from `origin/main`, not from a local branch that may have diverged.
`ship-check` verifies `origin/main` is an ancestor of HEAD before allowing
shipping; rebase onto `origin/main` if it reports otherwise.

Add `--auto-merge` only when the pull request should be merged automatically
after required approvals and checks. The command never stages unspecified
paths. It fails on secrets, unresolved conflicts, generated local artifacts,
missing staged files, direct shipping from `main`, or feature branches not
based on `origin/main`.

## GitHub enforcement

The `main` branch must have a GitHub ruleset requiring pull requests,
approvals, resolved conversations, and all required CI and security checks.
Direct pushes and force pushes should be disabled. Repository scripts provide
local and CI checks; GitHub rulesets are the final enforcement boundary.
