# Contributing

Thanks for helping improve Google Photos Uploader.

## Branches

- `dev` collects upcoming changes. **Open pull requests against `dev`**: pull
  requests opened against `main` are moved to `dev` automatically.
- `main` holds what is ready for release. `dev` is merged into `main` when a
  release is prepared.

The `ghcr.io/giuseppe99barchetta/google-photos-uploader:dev` image is built from
`dev` on every push, if you want to try changes before they are released.

## Making a change

1. Fork the repository and create a branch from `dev`.
2. Make your change, with tests for new behavior or fixed bugs.
3. Run the checks described in
   [Development and checks](README.md#development-and-checks). CI runs the same
   checks on Linux and Windows and inside the container.
4. Update the README when you add or change a configuration option or behavior.
5. Open a pull request against `dev` and describe what changes and why.

Keep pull requests focused: one feature or fix per pull request is easier to
review. For larger changes, open an issue first to agree on the approach.

## Commit messages

Commits follow [Conventional Commits](https://www.conventionalcommits.org),
because the changelog and version numbers are generated from them:

| Prefix | Use for | Release |
|---|---|---|
| `feat:` | New behavior or option | minor |
| `fix:` | Bug fix | patch |
| `docs:`, `build:`, `perf:` | Documentation, image or dependency changes, speedups | listed in the changelog |
| `refactor:`, `test:`, `ci:`, `chore:` | Internal changes | not listed |

Mark a change that breaks existing setups with `!` (for example `feat!:`) or a
`BREAKING CHANGE:` footer explaining how to migrate; it makes a major release.

Pull requests into `dev` are squash-merged, and the **pull request title**
becomes the commit message, so give it the same form (for example
`feat: add album selection`).

Maintainers merge `dev` into `main` with a merge commit, not a squash, and a
title without a Conventional Commits prefix (for example `Merge dev for release`),
so each change appears once in the changelog.

## Credentials

Never include real `AUTH_DATA`, tokens, account emails or personal photos in
issues, pull requests, logs or tests. Tests use fake credentials and temporary
files. To report a security problem, follow [SECURITY.md](SECURITY.md) instead
of opening a public issue.
