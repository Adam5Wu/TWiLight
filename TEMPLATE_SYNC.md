# Syncing Upstream Template Updates

How derived projects track `ESPZWApplianceT2` releases without losing their own commit history or leaking unreleased template changes into production `main` releases.

## Branch Invariants

- **`template`** (pushed to `origin` in the derived repo): fast-forward mirror of the last official `ESPZWApplianceT2` `main` release synced into the derived project's `main`. Advance `origin/template` **only after** the corresponding sync PR lands on `main`.
- **No `template-dev` branch**: `ESPZWApplianceT2` `dev` is deleted and recreated from `main` after each release, so do not mirror it on `origin`. Pull unreleased previews directly from the local `upstream/dev` remote-tracking ref.
- **`dev`**: may include isolated, disposable `chore(template): ...` preview commits cherry-picked from `upstream/dev` during co-development.
- **`main`**: only receives official `ESPZWApplianceT2` `main` releases and the derived project's own squashed release commits (excluding parent template changes). Derived production releases are therefore always cut on top of an official template release.

## One-Time Remote Setup

Disable tag import so upstream `vX.Y.Z` tags never collide with the derived project's own release tags:

```powershell
git remote add upstream https://github.com/Adam5Wu/ESPZWApplianceT2.git
git config remote.upstream.tagOpt --no-tags
git fetch --prune upstream
```

## Mid-Cycle Previews on `dev`

Keep template preview commits strictly isolated from app feature commits so they can be dropped cleanly at release time:

```powershell
git fetch --prune upstream
git cherry-pick <upstream-dev-sha>
# Use a commit message starting with: chore(template): ... (note the upstream SHA)
```

## Two-PR Release Protocol (After Parent Cuts `vX.Y.Z`)

### 1. PR 1 — Sync Parent Release onto Derived `main`

```powershell
git fetch --prune origin upstream
git checkout -B sync/template-vX.Y.Z origin/main
git cherry-pick upstream/main   # single squashed release commit (or template..upstream/main)
```

- Keep the derived project's own `version.txt`.
- Resolve any 3-way conflict markers cleanly. For breaking major template releases, include only the minimal compatibility glue needed for the build and CodeQL to pass.
- Build-verify, push `sync/template-vX.Y.Z`, open PR `sync/template-vX.Y.Z` -> `main` (`chore(template): sync ESPZWApplianceT2 vX.Y.Z`), and **Squash and merge**.
- After merge, fast-forward the bookmark branch:

```powershell
git push origin upstream/main:refs/heads/template
```

### 2. Rebase Derived `dev` onto Updated `main`

Drop all disposable `chore(template): ...` preview commits so only app commits sit on top of the official template release:

```powershell
git fetch --prune origin
git rebase -i origin/main
```

Dropping preview commits guarantees the derived project inherits the parent's **exact final** `vX.Y.Z` (even if an earlier `upstream/dev` preview was tweaked or reverted before release).

### 3. PR 2 — Cut the Derived Project Release (`dev` -> `main`)

Because `main` already contains the official template release and `dev` sits cleanly on top with only project-specific commits, `git diff main..dev` contains zero parent template changes:

1. Open PR `dev` -> `main` (`vA.B.C`) and **Squash and merge**.
2. Tag `vA.B.C` on `main` and push the tag.
3. Reset `dev` from the updated `main`.
