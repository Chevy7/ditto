# Security Policy

Ditto is a local-first workstation and does not connect to a broker or place orders.

## Reporting a vulnerability

Please use [GitHub private vulnerability reporting](https://github.com/Chevy7/ditto/security/advisories/new).
Do not open a public issue for a suspected vulnerability or secret exposure.

Include reproduction steps, affected versions/commits, and logs with secrets redacted.
Findings against pinned third-party dependencies should name the lockfile entry and the
advisory identifier; findings against the production image should name the base digests
from `deploy/docker/Dockerfile`.

## Agent session boundaries

The host and its current permission mode determine actual file, command and
network access. A sandbox may be absent. Ditto installs no agent event callbacks.
No repository callback intercepts a dangerous command, a package manager change
or a protected write before it happens.

- [AGENTS.md](AGENTS.md) defines which actions require authorization. Check the
  target worktree, branch, originals and recovery path before acting. Neither Git
  nor CI can undo a local deletion, disclosure or environment change.
- For [protected paths](docs/engineering/agent-harness.md#integrator-单写者-lease),
  confirm the active integrator lease **before** writing. While changes are
  pending, `task check-changed` checks the current worktree identity and Git-visible
  paths. It cannot establish who made a past edit or detect changes that have
  already been committed, ignored or reverted.
- Installed Git hooks check staged contents (including gitleaks), commit messages
  and push identity/scope. CI also scans history. Verification subprocesses use a
  null keyring. Keep secrets out of the repository.
- GitHub enforces the `ditto-main` ruleset on the remote branch. It requires a PR,
  linear history and current GitHub Actions checks (`CI gate` and `Deep CI gate`),
  blocks force pushes and deletion, and has no standing bypass actors. See
  [Actions governance](.github/workflows/README.md) for the audited emergency
  procedure.

## Supply chain

- Python and JavaScript dependency sets are locked (`uv.lock`, `pnpm-lock.yaml`) and
  scanned by OSV on every PR; installations run against the pinned npmjs registry.
- Release images build only from digest-pinned base images; the artifact gate
  rejects images where files flagged HIGH/CRITICAL in a scanned source image
  remain byte-identical, and release evidence carries SBOMs and attestations.
