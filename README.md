# rust-build-cache

GitHub Actions that cache a Rust project's cargo build for each commit, so a CI run compiles only what
changed since the newest build saved for its branch.

## Why

Caching `target/` is not enough on its own:

- **A checkout gives every file a new time**, and cargo rebuilds any crate whose sources are newer than
  its cached build. `restore` gives each unchanged file back the time the cached build saw.
- **A cache that is saved only when its key changes goes stale.** Keying on `Cargo.lock` saves a new cache
  only when dependencies change, so every later run recompiles everything changed since. `save` stores a
  new cache whenever the build compiled something, and deletes the branch's older ones.
- **Caches grow with every dependency change**, because cargo keeps old builds and downloads. `save`
  deletes the builds and downloads the current build did not use.

## Usage

```yaml
jobs:
  test:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      actions: write # to delete the branch's older caches
    steps:
      - uses: actions/checkout@v4
      - uses: dtolnay/rust-toolchain@stable

      - uses: luca992/rust-build-cache/restore@v1
        with:
          key-prefix: tests

      - name: Build the tests
        id: build
        run: cargo test --no-run --message-format json-render-diagnostics > "$RUST_BUILD_CACHE_MESSAGES"

      - run: cargo test

      # A pull request's cache is readable only by that pull request, so save from branch pushes.
      - uses: luca992/rust-build-cache/save@v1
        if: ${{ !cancelled() && github.event_name == 'push' && steps.build.outcome == 'success' }}
```

`save` reads the JSON messages cargo wrote to `$RUST_BUILD_CACHE_MESSAGES` to learn what the build used
and compiled. Record every cargo command whose build the cache should keep, appending with `>>`. With
`json-render-diagnostics`, cargo still prints warnings and errors as usual. For cargo-nextest, pass
`--cargo-message-format json-render-diagnostics`.

A pull request restores the newest cache of its base branch.

## Inputs

### restore

| Input | Default | Description |
| --- | --- | --- |
| `key-prefix` | `rust-build` | Names the cache. Jobs that build differently, such as tests and lint, need different prefixes. |
| `workspace` | `.` | The cargo workspace directory, relative to `$GITHUB_WORKSPACE`. |
| `target-dir` | `target` | Cargo's target directory, relative to the workspace. |
| `extra-paths` | | More paths to cache, one per line, such as tools installed with `cargo install`. |
| `clippy` | `false` | Keeps the root `Cargo.toml`'s cached time. Clippy records that file as an input of every crate it checks, so a new time on it re-checks everything. |
| `sqlx` | `false` | Rebuilds the crates that use sqlx `query!` or `migrate!` macros when a `migrations` directory changes, since cargo tracks neither. |

Outputs: `cache-hit` (the cache was saved for this exact commit) and `restored-key`.

### save

| Input | Default | Description |
| --- | --- | --- |
| `delete-older` | `true` | Deletes the branch's older caches with the same prefix once this one is saved. Needs `actions: write`. |
| `token` | `github.token` | The token used to delete older caches. |

Outputs: `rebuilt` (how many units the build compiled) and `saved`.

## How it works

1. `restore` keys the cache on the prefix, runner OS and architecture, rustc commit, and git commit, and
   restores the newest cache whose key starts with all but the commit.
2. It keeps a record of each tracked file's git object and the time it first had that object, submodules
   included, and gives unchanged files their recorded time.
3. `save` counts the units cargo compiled. When there are none, the restored cache is still current and
   nothing is saved.
4. Otherwise it deletes each `target/<profile>/build/<package>/<hash>` build the recorded builds did not
   use, and each downloaded `.crate` that `Cargo.lock` does not list, saves the cache under the commit's
   key, and deletes the branch's older caches.

## Requirements

- Linux or macOS runners, with bash, git and Python 3.9 or later.
- A cargo that keeps each build in `build/<package>/<hash>/`. With the older layout, which keeps libraries
  in `deps/`, builds are not pruned.
