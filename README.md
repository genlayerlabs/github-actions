# github-actions

Reusable GitHub Actions shared across GenLayer repositories.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

## Background

Every GenLayer repository that builds with Nix needs the same two steps: install
Nix pointed at our substituters, and push what it built to the shared binary
cache. Keeping one copy here means a change to the cache endpoint, a key
rotation, or a pinned installer bump lands in one place instead of nine.

The same goes for GitHub App tokens. A pull request opened with the workflow's
own `GITHUB_TOKEN` starts no workflows, so a bot that opens PRs needs an App
token, and the App's key lives in AWS SSM, GCP Secret Manager or a repository
secret depending on the repository. `app-token` reads it from any of them.

Commit-message and PR checks, and the jobs that keep `main` following the
active development branch, used to be copied into every repository and had
drifted apart. They live here once, as pre-commit hooks and actions that run
the scripts in `support/scripts/` straight from the pinned ref.

## Install

Nothing to install — reference an action by path and ref:

```yaml
- uses: genlayerlabs/github-actions/nix-setup@main
```

`@main` can be used alongside SHA, including for jobs that hold a push token. It
is a mutable ref, but `main` here is protected — creations, updates and deletions
are restricted, and it only advances through a reviewed pull request — so moving
it costs the same as merging. A SHA pin does not add much value here; see [versioning.md](docs/contributing/howto/versioning.md).

Third-party actions are a different matter and stay pinned by SHA, which is why
`nix-setup` pins `cachix/install-nix-action` that way.

## Usage

```yaml
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5

      - uses: genlayerlabs/github-actions/nix-setup@main
        with:
          github_token: ${{ secrets.GITHUB_TOKEN }}
          cache_pull_token: ${{ secrets.NIX_CACHE_PULL_TOKEN }}

      - run: nix build

      # Not `success()`: a job that failed late still built most of the closure,
      # and that is exactly the work a retry should not repeat.
      - if: ${{ !cancelled() }}
        uses: genlayerlabs/github-actions/nix-cache-push@main
        with:
          token: ${{ secrets.NIX_CACHE_PUSH_TOKEN }}
```

The cache is **private** — `nix-setup` needs `cache_pull_token` or it will build
everything from source. See [nix-cache.md](docs/using/nix-cache.md) for what the
tokens are, how to get one, and how to configure the same cache on your own
machine.

| Action                                               | Purpose                                                  |
| ---------------------------------------------------- | -------------------------------------------------------- |
| [`nix-setup`](nix-setup/action.yaml)                 | install Nix, wire up substituters and cache auth         |
| [`nix-cache-push`](nix-cache-push/action.yaml)       | upload locally-built paths to the cache                  |
| [`app-token`](app-token/action.yaml)                 | GitHub App token, key read from a secret, AWS SSM or GCP |
| [`pr-lint`](pr-lint/action.yaml)                     | check a PR's title, body and commits against a policy    |
| [`forward-main`](forward-main/action.yaml)           | move `main` to the head of the branch it follows         |
| [`retarget-main-prs`](retarget-main-prs/action.yaml) | move a PR opened against `main` to that branch           |

An App token, with the key in the repository's own secrets:

```yaml
- id: app-token
  uses: genlayerlabs/github-actions/app-token@main
  with:
    client_id: ${{ vars.PR_BOT_CLIENT_ID }}
    private_key: ${{ secrets.PR_BOT_PRIVATE_KEY }}

- run: gh pr create --fill
  env:
    GH_TOKEN: ${{ steps.app-token.outputs.token }}
```

PR checks, with the policy in `.github/pr-lint.toml`:

```yaml
on:
  pull_request:
    types: [opened, synchronize, reopened, edited]

jobs:
  pr-lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
        with:
          fetch-depth: 0 # every commit of the PR is read
      - uses: genlayerlabs/github-actions/pr-lint@main
```

Started some other way, such as a `workflow_dispatch`, give it the PR number
(`pr:`) and it reads the PR from the API; see
[actions.md](docs/using/actions.md#pr-lint).

```toml
[commit] # the PR title, as a squash merge lands it, and every commit
gitmoji = "forbid"

[body]
required-sections = ["Problem and Outcome"]
title-case-headings = true
```

`main` following the newest development branch, and PRs opened against `main`
moved there:

```yaml
# .github/workflows/forward-main.yaml
on:
  push:
    branches: ["v[0-9]*"]
  delete:
  workflow_dispatch:
concurrency:
  group: forward-main
  cancel-in-progress: false
jobs:
  forward:
    if: github.event_name != 'delete' || github.event.ref_type == 'branch'
    runs-on: ubuntu-latest
    environment: forward-main # holds the deploy key allowed to push main
    steps:
      - uses: actions/checkout@v5
        with:
          fetch-depth: 0
          ssh-key: ${{ secrets.MAIN_FORWARD_DEPLOY_KEY }}
      - uses: genlayerlabs/github-actions/forward-main@main
        with:
          strategy: latest-dev
```

```yaml
# .github/workflows/retarget-main-prs.yaml
on:
  pull_request_target:
    types: [opened, reopened, synchronize, edited]
    branches: [main]
permissions:
  contents: read
  pull-requests: write
jobs:
  retarget:
    runs-on: ubuntu-latest
    steps:
      - uses: genlayerlabs/github-actions/retarget-main-prs@main
        with:
          strategy: latest-dev
          github_token: ${{ secrets.GITHUB_TOKEN }}
```

### Pre-commit hooks

The hooks and actions run `python3` from `PATH`, which must be 3.11 or newer.

| Hook                   | Stage        | Checks                                                  |
| ---------------------- | ------------ | ------------------------------------------------------- |
| `check-commit-message` | `commit-msg` | conventional commit, gitmoji policy, no AI attribution  |
| `markdown-local-links` | `pre-commit` | relative links and `#anchors` in Markdown files resolve |

```yaml
# .pre-commit-config.yaml
repos:
  - repo: https://github.com/genlayerlabs/github-actions
    rev: <sha>
    hooks:
      - id: check-commit-message
        args: [--gitmoji=forbid]
      - id: markdown-local-links
```

`pre-commit install --hook-type commit-msg` enables the commit hook. With
[git-hooks.nix](https://github.com/cachix/git-hooks.nix), take the same hooks
from this flake:

```nix
hooks = {
  inherit (inputs.github-actions.lib.hooks pkgs) markdown-local-links;
  check-commit-message = (inputs.github-actions.lib.hooks pkgs).check-commit-message // {
    args = [ "--gitmoji=forbid" ];
  };
};
```

Full input reference: [actions.md](docs/using/actions.md).

## Contributing

See [docs/contributing/](docs/contributing/README.md).

## License

MIT © 2026 GenLayer
