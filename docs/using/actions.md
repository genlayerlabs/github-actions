# Action reference

## nix-setup

Installs Nix (pinned installer, pinned `install-nix-action` commit) and writes
`nix.conf` with our substituters, trusted keys, and cache credentials.

| Input                            | Default                             | Description                                                                                                     |
| -------------------------------- | ----------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| `github_token`                   | —                                   | authenticates GitHub flake inputs; they are rate-limited without one                                            |
| `cache_pull_token`               | `""`                                | pull token for the GenLayer cache; empty warns and relies on the runner's own netrc, if any                     |
| `cache_pull_token_ssm_parameter` | `""`                                | SSM parameter holding the pull token, read in-job with `aws_role_arn`; set this or `cache_pull_token`, not both |
| `aws_role_arn`                   | `""`                                | role the job assumes with its OIDC token to read the SSM parameter; needs `id-token: write`                     |
| `aws_region`                     | `us-east-1`                         | region of the SSM parameter                                                                                     |
| `enable_genlayerlabs_cache`      | `true`                              | set `false` to measure a cold build, or to avoid paths a bad push may have poisoned                             |
| `cache_url`                      | `https://nix-cache.ygr.ai/genlayer` | substituter URL                                                                                                 |
| `cache_public_key`               | `genlayer:hMvP8Bk…`                 | trusted public key                                                                                              |
| `extra_substituters`             | `""`                                | whitespace-separated; each needs its key below                                                                  |
| `extra_trusted_public_keys`      | `""`                                | whitespace-separated                                                                                            |
| `extra_nix_config`               | `""`                                | lines appended verbatim to `nix.conf`; later lines win                                                          |

Outputs:

| Output       | Description                                                                              |
| ------------ | ---------------------------------------------------------------------------------------- |
| `netrc_path` | path to the netrc it wrote, empty when no token was given                                |
| `nix_config` | the generated `nix.conf` lines, without `netrc-file` and without your `extra_nix_config` |

These exist so a job can reuse the same credential somewhere Nix does not run
itself — most importantly a `docker build` that fetches from the cache inside
the image. Pass `netrc_path` as a BuildKit secret mounted at `/etc/nix/netrc`,
which is where Nix looks by default:

```dockerfile
RUN --mount=type=secret,id=nix_netrc,target=/etc/nix/netrc,required=false \
    nix build ...
```

Never `COPY` it or hand it to an `ARG` — both persist in the image and in
`docker history`. A secret mount does not; it is gone when the `RUN` ends.

`nix_config` omits `netrc-file` because that names a path on the runner, and
omits `extra_nix_config` because those are the caller's own settings and are
usually wrong elsewhere (a `sandbox = true` meant for the runner breaks inside a
container).

Notes:

- The cache's public key stays trusted even with the cache disabled — that
  switch stops us pulling, it does not make already-present paths untrustworthy.
- Without `cache_pull_token` the cache stays in the substituter list and the
  action warns. A self-hosted runner may already have credentials in
  `/etc/nix/netrc`, and writing `netrc-file` here would discard them; a
  GitHub-hosted runner has none, so every lookup 401s into a silent miss — which
  is what the warning is for.
- The last step probes the cache and warns if the token does not work. It never
  fails the job.
- With `cache_pull_token_ssm_parameter`, the token comes from SSM through
  `support/scripts/read-ssm-token.sh`: the job's GitHub OIDC token is exchanged
  for `aws_role_arn` (devexp-tf-infra, `github-oidc-<repo>-nix-cache-tokens`)
  and the parameter is read and masked. The cache host rotates it
  (devexp-nix-cache, `ciTokens`), so it does not expire unnoticed. A failed
  read warns and builds from source, like a bad token. A job without an OIDC
  token fails, because it lacks `permissions: id-token: write`, unless it is a
  fork's pull request, which never gets one and only warns. Needs the `aws`
  CLI, `curl` and `jq` on the runner (GitHub-hosted runners have all three).

## nix-cache-push

Uploads paths this job built locally.

| Input                 | Default                    | Description                                                                                          |
| --------------------- | -------------------------- | ---------------------------------------------------------------------------------------------------- |
| `token`               | `""`                       | push token; empty skips the step entirely                                                            |
| `token_ssm_parameter` | `""`                       | SSM parameter holding the push token, read in-job with `aws_role_arn`; set this or `token`, not both |
| `aws_role_arn`        | `""`                       | role the job assumes with its OIDC token to read the SSM parameter; needs `id-token: write`          |
| `aws_region`          | `us-east-1`                | region of the SSM parameter                                                                          |
| `cache`               | `genlayer`                 | cache name on the server                                                                             |
| `endpoint`            | `https://nix-cache.ygr.ai` | attic server                                                                                         |
| `include`             | `genlayer\|genvm`          | regex on the store path name, hash stripped                                                          |
| `exclude`             | `""`                       | regex on the full store path; empty disables                                                         |
| `verify`              | `"false"`                  | `"true"` fails the job unless every pushed path is in the cache afterwards                           |

Notes:

- Selects paths by Nix's `ultimate` flag — "built on this machine" — which is
  exactly the set worth uploading. Anything else came from a substituter that
  already has it.
- Guard the step with `if: ${{ !cancelled() }}`, not the default `success()`. A
  job that failed late still built most of the closure, and that is the work a
  retry should not repeat.
- By default every failure warns and exits 0. A cache that refuses uploads must
  not turn a green build red.
- `verify: "true"` is the opt-in exception, for a job whose output consumers
  depend on (a release, the build that warms a branch head). A failed client
  build, path listing, login or upload exits 1, and each pushed path is then
  read back (`<endpoint>/<cache>/<hash>.narinfo` with the push token, which can
  pull): any answer but 200 fails the job and names the path and the HTTP code.
  This is what makes an expired push token visible — without it a refused push
  is only a warning in a green job. It needs `curl`.
- `token_ssm_parameter` reads the push token from SSM the same way as
  `nix-setup`'s `cache_pull_token_ssm_parameter`. A failed read is a failed
  upload: a warning, or an error with `verify`. A fork's pull request skips the
  step; any other job without an OIDC token fails.
- Requires `jq` and a flake in `$GITHUB_WORKSPACE` (`--inputs-from .` resolves
  the attic client through your lock file rather than the mutable registry).

## app-token

Generates a GitHub App installation token. The App's client ID and private key
come from exactly one source: passed in directly, AWS SSM, or GCP Secret
Manager. A pull request opened, or a push made, with this token starts
workflows; one made with the workflow's own `GITHUB_TOKEN` does not.

| Input                       | Default        | Description                                                                                      |
| --------------------------- | -------------- | ------------------------------------------------------------------------------------------------ |
| `client_id`                 | `""`           | direct: the App's client ID (a repository variable)                                              |
| `private_key`               | `""`           | direct: the App's private key (a repository secret)                                              |
| `client_id_ssm_parameter`   | `""`           | aws: SSM parameter holding the client ID                                                         |
| `private_key_ssm_parameter` | `""`           | aws: SSM SecureString parameter holding the private key                                          |
| `aws_role_arn`              | `""`           | aws: role the job assumes with its OIDC token; empty uses the runner's own AWS credentials       |
| `aws_region`                | `us-east-1`    | aws: region of the SSM parameters                                                                |
| `gcp_wif_provider`          | `""`           | gcp: Workload Identity Federation provider; needs `id-token: write`                              |
| `gcp_service_account`       | `""`           | gcp: service account to impersonate, with access to both secrets                                 |
| `gcp_project_id`            | `""`           | gcp: project holding the secrets                                                                 |
| `client_id_gcp_secret`      | `""`           | gcp: Secret Manager secret holding the client ID                                                 |
| `private_key_gcp_secret`    | `""`           | gcp: Secret Manager secret holding the private key                                               |
| `owner`                     | `genlayerlabs` | owner of the App installation                                                                    |
| `repositories`              | `""`           | comma-separated repository names to limit the token to; empty reaches every repository installed |

Outputs:

| Output  | Description                                                          |
| ------- | -------------------------------------------------------------------- |
| `token` | the installation token; expires after an hour, revoked when job ends |

```yaml
# The key in AWS SSM, read with an OIDC role on a GitHub-hosted runner
- id: app-token
  uses: genlayerlabs/github-actions/app-token@main
  with:
    client_id_ssm_parameter: /devexp-dev/e2e-runner/secrets/app-client-id
    private_key_ssm_parameter: /devexp-dev/e2e-runner/secrets/app-private-key
    aws_role_arn: arn:aws:iam::<account>:role/<role>
```

Notes:

- The source is the group of inputs that has any value. Setting inputs of two
  sources, or only part of one, fails the job and names what is missing.
- A pull request from a fork gets no secrets and no OIDC token, so no source
  works there; the job fails, saying so.
- `aws` without `aws_role_arn` relies on the runner's own credentials: an EC2
  runner's instance profile. A GitHub-hosted runner has none. With a role, the
  read goes through `support/scripts/read-ssm-token.sh`, as for `nix-setup`.
  A parameter still holding `CHANGE_ME` fails the job.
- `gcp` authenticates with `google-github-actions/auth`, which writes a
  credentials file in the workspace for the rest of the job, like any job that
  uses that action. The provider's attribute condition must allow the calling
  repository (genlayer-wif-management).
- The private key is masked line by line whichever source it comes from: a mask
  covers one line, so a key masked as a whole stays readable line by line.
- Without `repositories`, the token reaches every repository the App is
  installed on under `owner`. Limit it when the job needs only some.

## pr-lint

Checks a pull request against the policy in a TOML file: its title, as the
subject a squash merge lands (`<title> (#<n>)`), every first-parent commit in
`base..head`, and its body. On `push` it checks the pushed commits
(`before..after`; a new branch checks nothing). Every check runs; each failure
is an `::error::` annotation, and the step fails if any did.

| Input          | Default                | Description                                                                               |
| -------------- | ---------------------- | ----------------------------------------------------------------------------------------- |
| `config`       | `.github/pr-lint.toml` | policy file; only the default path may be missing (the defaults below); unknown keys fail |
| `pr`           | `""`                   | pull request number; set, the PR is read from the API instead of the event                |
| `github_token` | `${{ github.token }}`  | token that can read the pull request; used only with `pr`                                 |

Check out with `fetch-depth: 0`: a shallow clone, or a commit missing from it,
fails the step and says so. Add `edited` to the `pull_request` types so a fixed
title or body is checked again without a push. Runs on `pull_request`, `push`
and `merge_group`; not on `pull_request_target`, whose base checkout lacks a
fork's commits.

On `pull_request` the policy file is read from the PR's own checkout, so a PR
can relax it; the run on `push` to the target branch is the backstop.

With `pr`, the title, body and commit range come from
`repos/<repo>/pulls/<pr>` at run time, under any event: a `workflow_dispatch`
from an action panel, or a re-run, whose event payload is the stale original.
Check out the PR head so its commits are in the clone:

```yaml
- uses: actions/checkout@v5
  with:
    ref: refs/pull/${{ inputs.pr }}/head
    fetch-depth: 0
- uses: genlayerlabs/github-actions/pr-lint@main
  with:
    pr: ${{ inputs.pr }}
```

The policy file, with the defaults:

```toml
[commit] # the PR title and every commit
gitmoji = "allow" # require | allow | forbid
gitmoji-position = "end" # end | start | any
gitmoji-max = 3
types = ["feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore", "revert"]
subject-max = 120
allow-ticket-refs = false # true silences the warning for `Closes #12` in a commit body
check-range = true # false checks the title and body only

[body]
required-sections = [] # e.g. ["Delivery Context", "Problem and Outcome", "Implementation and Validation"]
delivery-context = true
title-case-headings = false
```

Notes:

- The `[commit]` keys are the flags of the `check-commit-message` hook without
  `--`, so a repository can keep its hook and its CI on the same policy.
- AI attribution in the body always fails: a `Co-authored-by:` or other `*-by:`
  trailer naming an AI, "generated with …", Claude Code, session links. Human
  co-authors pass. Merge, revert and `fixup!` commits skip the format checks,
  not this one.
- `delivery-context` validates `## Delivery Context` only when the section is
  present; list it in `required-sections` to require it. Inside it: `Hub:` and
  `Depends-On:` take exactly one `genlayerlabs/<repo>#<n>`,
  `https://github.com/genlayerlabs/<repo>/pull/<n>` or
  `genlayerlabs/<repo>@<branch>` per line, never as bullets or a bulleted list;
  `Closes <TEAM>-<n>` has no colon and one issue per line; a line that is only
  an issue or PR reference fails. Other prose passes.
- `title-case-headings` checks every `## ` heading. After the first word, a,
  an, the, and, or, of, to, in, on, for, with, by, at and as may stay
  lowercase; a word that does not start with a letter, or holds a digit
  (`code`, `v0.6`), keeps its spelling.
- Run it locally:
  `support/scripts/pr-lint.py --config .github/pr-lint.toml --title "feat: x" --body-file body.md --range origin/main HEAD`,
  or for an open PR, with `gh` logged in and its head checked out:
  `support/scripts/pr-lint.py --pr 12 --repo genlayerlabs/<repo>`.

## forward-main

Makes `main` equal the head of the branch it follows. It compares state, not
the event, so every trigger does the same thing and a run with nothing to do
changes nothing.

| Input         | Default                        | Description                                                                       |
| ------------- | ------------------------------ | --------------------------------------------------------------------------------- |
| `strategy`    | —                              | `active-file`, `latest-dev` or `latest-line`; see below                           |
| `active_file` | `support/ci/ACTIVE_DEV_BRANCH` | for `active-file`: the file on `main` naming the branch                           |
| `allow_force` | `"false"`                      | `"true"` force-pushes, with a lease, when `main` is not an ancestor of the source |
| `dry_run`     | `"false"`                      | `"true"` decides as usual but prints the push instead of running it               |

Outputs:

| Output   | Description                   |
| -------- | ----------------------------- |
| `source` | the branch `main` now follows |

Strategies:

- `active-file`: the branch named in `active_file` as committed on `main`, so a
  pushed branch cannot name itself. It must match `v[0-9]*` and exist.
- `latest-dev`: the highest `vX.Y-dev` or `vX.Y.Z-dev`, numeric per field
  (`v0.10-dev` is after `v0.9-dev`).
- `latest-line`: the highest version among `vX.Y`, `vX.Y.Z`, `vX.Y-dev` and
  `vX.Y.Z-dev`; that version's `-dev` when it exists, else its release branch.
  A version without a patch field sorts before the same one with it.

Notes:

- The caller owns the trigger, `concurrency` (one run at a time, never
  cancelled) and the credentials: check out with `fetch-depth: 0` and a key or
  App token allowed to push `main` (`ssh-key:` or `token:` on
  `actions/checkout`). `GITHUB_TOKEN` cannot push a protected `main`.
- `main` equal to the source does nothing; `main` missing or an ancestor gets a
  plain push. Anything else, such as a deleted `-dev` sending `main` back to the
  release branch, fails unless `allow_force` is `"true"`; then the push is
  forced with a lease on the head read at the start, so a concurrent writer
  makes it fail rather than be overwritten.
- `latest-line` and `latest-dev` should also run on `delete`, since removing
  a branch sends no push.
- Resolve without pushing: `support/scripts/resolve-main.py --strategy latest-line`.

## retarget-main-prs

Retargets a pull request opened against `main` to the branch `main` follows,
resolved as for `forward-main`, and comments once to say why. It reads branches
and the active file through the GitHub API, so it needs no checkout and never
runs the PR's code.

| Input          | Default                        | Description                                                           |
| -------------- | ------------------------------ | --------------------------------------------------------------------- |
| `strategy`     | —                              | `active-file`, `latest-dev` or `latest-line`                          |
| `active_file`  | `support/ci/ACTIVE_DEV_BRANCH` | for `active-file`: the file on `main` naming the branch               |
| `github_token` | —                              | token with `pull-requests: write` and `contents: read`                |
| `skip_authors` | `""`                           | comma-separated logins whose PRs stay on `main`, e.g. `renovate[bot]` |

Outputs:

| Output   | Description                                                  |
| -------- | ------------------------------------------------------------ |
| `target` | the branch the PR was moved to; empty when it was left alone |

Notes:

- Run it on `pull_request_target` filtered to `branches: [main]`, so a fork's
  PR gets a token that can edit it. Include `synchronize` and `edited`, so a
  PR moved back to `main` is retargeted again; the comment is posted once.
- A PR whose base is not `main` is left alone, so the action is safe to run on
  every PR. So is one that merges the resolved branch itself into `main`.
