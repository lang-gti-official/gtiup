# gtiup

A standalone toolchain manager for [GTI](https://github.com/lang-gti-official/gti).
Install and select matching compiler, LSP, standard library, runtime and parser
from **tip**, **nightly**, **beta**, **stable**, a pinned published version,
a named source build or a local build you link. The former **preview** channel is retired.

The manager has its own builds, tests, version numbers and GitHub downloads.
Using published toolchains needs neither Python nor a compiler. Building a
toolchain from source requires the selected revision's build dependencies.

## Install

On macOS arm64 or Linux x64:

```sh
curl -fsSL https://gtireference.internal.howetotech.dev/gtiup/install.sh | sh
```

This installs gtiup and the **nightly** GTI toolchain, then configures PATH for
bash, zsh or sh. Open a new terminal afterward and run `gti --version`.
Existing shell configuration is preserved; repeating the installer does not
add duplicate PATH entries. No sudo is required.

Choose another channel during installation:

```sh
curl -fsSL https://gtireference.internal.howetotech.dev/gtiup/install.sh | sh -s -- --default-toolchain beta
```

Use `nightly`, `stable`, or an explicit published version in place of
`beta`. Unpublished channels fail clearly instead of falling back. Use
`--default-toolchain none` for manager-only installation, and `--no-modify-path`
to manage shell configuration yourself (also for shells other than bash/zsh/sh).
The script creates `~/.gtiup/env`, sources it from `.profile` and the selected
shell's startup files, and leaves unrelated settings intact. You can inspect the
script before executing it by downloading it to a file first.

Set `GTIUP_HOME` to change the install location or `GTIUP_VERSION=v0.1.0` to pin
the manager release. Re-running the default installer updates the manager and
selects nightly again; pass your desired channel explicitly to retain another
selection, or `--default-toolchain none` to update only the manager.

For manual installation, download `gtiup-darwin-arm64` or `gtiup-linux-x64`, its
`.sha256` and `.licenses.txt` from [Releases](https://github.com/lang-gti-official/gtiup/releases).
Verify the SHA256, make the binary executable, and run `./gtiup-<platform> self-install`.
Downloads support the same hosts as the GTI toolchains: macOS 26 or later, and
Linux with glibc 2.39 or later (Ubuntu 24.04). macOS downloads use only
Apple-provided system libraries. Linux downloads need the host's OpenSSL 3,
libstdc++ and libcurl, which installing `curl` provides on Ubuntu. HTTPS uses
the host's CA certificates.

The installer needs `curl` and `sha256sum` or `shasum`. The installed native
manager performs HTTPS and archive extraction itself; it does not shell out to
Python, curl, tar or a compiler.

## Update gtiup

With gtiup 0.3.0 or later, update the installed manager without running the
installer again:

```sh
gtiup self update
```

This downloads the latest stable **gtiup** release for your platform, verifies
its SHA256 and reported version, and atomically replaces the managed executable.
Installed compiler toolchains, the default selection, project files, proxies,
and shell configuration are preserved. `gtiup update nightly` remains a separate
compiler-toolchain update. An equal or older manager release is a no-op; failed
downloads and validation leave the current manager in place. Replacement errors
restore the previous executable, manager metadata and license notice.

The command requires the installed `GTIUP_HOME/bin/gtiup` (normally
`~/.gtiup/bin/gtiup`), not an unmanaged download or a package-manager-owned copy.
It uses the official `lang-gti-official/gtiup` releases over HTTPS and never
accepts a release-supplied download host. Concurrent updates share the manager
lock. Like toolchain installation, checksum verification trusts the official
release publisher; it does not independently verify provenance attestations.

Older versions do not contain this command. Upgrade them once with the installer
in manager-only mode to preserve your current compiler selection:

```sh
curl -fsSL https://gtireference.internal.howetotech.dev/gtiup/install.sh | sh -s -- --default-toolchain none
```

## Select a toolchain

```sh
gtiup default nightly
gtiup install tip             # newest packaged main commit; complete suite not yet run
gtiup install beta
gtiup install stable
gtiup install 0.12.0          # a published immutable stable version
gtiup install 0.13.0-beta.2  # a published beta version
gtiup update nightly
gtiup update tip lsp         # update tip, then its compatible language server
gtiup list
gtiup show
gti +beta build
gtiup run nightly gti_lsp --version
gtiup which gti_lsp
```

The last line of `gtiup install` or `gtiup update` says what changed on that
channel, on stdout:

```text
Installed nightly: efde87a (GTI 0.493.3)
Updated nightly: d500c18 -> efde87a (GTI 0.493.3)
Changes: https://github.com/lang-gti-official/gti/compare/d500c18...efde87a
nightly is already up to date: efde87a (GTI 0.493.3)
Updated stable: 0.12.0 -> 0.13.0 (GTI 0.12.0 -> 0.13.0)
```

A nightly is named by its abbreviated source commit and a beta or stable
release by its version. `gtiup update -v nightly` (or `--verbose`) prints full
commits instead. When the published archive's checksum matches the
installed one, the update stops after that small check and downloads nothing.
A toolchain whose LSP was updated separately, or whose files are missing, is
reinstalled instead and reported as `Reinstalled ... (same build)`.

Versions above illustrate syntax, not a promise that those releases exist.
Channels that have not been published fail clearly. A yanked stable or withdrawn
beta is refused; the manager never silently substitutes another release.

Installation and updates report release lookup, download, verification,
extraction and activation on stderr. In a terminal, downloads show transferred
MiB, a percentage when the server supplies a size, and elapsed time. Redirected
stderr gets concise stage messages without an animated progress line. This also
applies to `gtiup self update`; compiler/LSP proxies and command results on stdout
are unchanged.

The GTI implementation accepts `gtiup update [-v|--verbose] CHANNEL lsp`. It updates the named compiler first, then looks up LSP compatibility against the active compiler on that channel. A failed compiler update stops the command. If only the LSP update fails, the compiler update stays installed and the command returns an error. Retry the LSP step with `gtiup update lsp CHANNEL`.

With gtiup 0.4.0 or later, update the language server independently:

```sh
gtiup update lsp          # current project/environment/default toolchain
gtiup update lsp nightly  # explicitly update the installed nightly LSP
gtiup show               # includes the independently installed LSP source
```

This requires a toolchain containing the new LSP compatibility metadata. Older
toolchains need a complete `gtiup update <channel>` first. The component must
match the selected compiler, standard library, runtime and parser inputs exactly;
it must also be at least as new in source ancestry as the installed LSP. An
published LSP whose source is older than or diverges from the installed one is
refused; the toolchain keeps its current LSP.
Missing compatible components leave the selection unchanged.

The manager downloads and verifies the component, then atomically activates a
new immutable prefix. The compiler and resources retain their original bytes
and share hard links with the old prefix; only the LSP changes. Existing
processes retain their old executable. Restart Neovim's LSP client to use the
update; managed Neovim already resolves it through `gtiup which gti_lsp`.
Proxies remain offline and never download on startup. A complete channel update
resets the override to its bundled LSP. Explicit `gc` can remove old prefixes
after processes using them have stopped. No compiler channel is changed by an
LSP-only update.

With gtiup 0.2.0 or later, put a `gti-toolchain.toml` file in your project:

```toml
[toolchain]
channel = "nightly"
```

`channel` accepts `nightly`, `beta`, `stable`, a published pinned version such
as `0.3.0-beta.2`, or the name of a source or linked toolchain. Comments and standard TOML string syntax work.
Only `toolchain.channel` is supported: settings such as Rustup's `components`,
`targets`, `profile`, or `path` are rejected rather than silently ignored.

The plain-text `gti-toolchain` file remains supported:

```text
nightly
```

Precedence is explicit `+channel`/`gtiup run`, then `GTIUP_TOOLCHAIN`, then the
nearest ancestor containing either file, then the configured default. If both
files exist in the same directory, `gti-toolchain` wins for compatibility with
Rustup's rule. That filename also accepts TOML; `gti-toolchain.toml` requires TOML.
Invalid project files produce an error instead of falling back to a parent or
the default. `gti` and `gti_lsp`
in `~/.gtiup/bin` are manager proxies which execute the selected real binary
with its original resource location. Selection never downloads implicitly.
The compiler itself does not call gtiup.

## Build a named toolchain from GitHub

Use a PR head to test a change before it reaches tip, a branch for ongoing
development, or a pinned commit to compare two compiler revisions.

```sh
gtiup install pr996 --pr 996
gtiup install development --branch main
gtiup install baseline --commit 8bb697c4b
gti +pr996 build
gti +baseline build
gtiup default development
gtiup update development
gtiup update pr996
gtiup list
gtiup list --verbose         # full commit hashes
```

Source installs and updates show each stage and its elapsed time on stderr.
In a terminal the timer refreshes once a second. Redirected logs get one line
per stage. A failed stage prints the last 4 KiB of combined output. Use
`gtiup install --verbose pr996 --pr 996` or `gtiup update -v pr996` to stream
the full Git and CMake output instead.

**Only install or update source revisions you trust.** These commands execute
the selected revision's build scripts and binaries as your user. PRs can
contain code from forks. Source builds are outside the release verification
process. Opening a project or running a proxy never starts a build.

The source is always [lang-gti-official/gti](https://github.com/lang-gti-official/gti).
PR numbers select the contributor's head commit. PR and branch updates follow
the current head only when explicitly requested. Commit hashes accept 7–40
lowercase hexadecimal digits. Short hashes need GitHub API access to resolve
the full hash. Updating a commit reports the pin and leaves it unchanged.
Names follow the linked-toolchain rules below, with `lsp` also reserved.
Choose a new name to compare two builds side by side.

Install Git, CMake, Ninja, a C++ compiler and the LLVM/Clang development
packages required by that revision. Set `LLVM_DIR` if CMake needs help finding
LLVM. The revision must support GTI's CMake Release build, the `gti`, `gti_lsp`
and `gti_tree_sitter` targets and the `gti_toolchain` install component.
Older revisions with different build requirements can fail.

gtiup stages a shallow checkout and build under its own home. It checks the
compiler, language server, runtime, parser, standard library and version before
switching the name. A failure leaves the old selection intact. The temporary
checkout and build tree are cleaned up. Names at the same commit on the same
host share one installed prefix. Source builds update their LSP together with
the compiler. Installing a name leaves the default unchanged.

## Remove toolchains and free disk space

```sh
gtiup list                    # first field is the name, (default) marks the default
gtiup default tip             # if the one being removed is currently the default
gtiup delete pr996            # remove the name and its unshared managed prefix
gtiup uninstall development  # remove a managed name but keep its files until gc
gtiup gc --dry-run            # preview unused managed builds and estimated savings
gtiup gc                      # reclaim old builds left by updates or uninstall
```

Close running compilers and language servers using those versions before
`delete` or `gc`. Deleting a linked name only forgets the registration.
Shared installs stay on disk while another name still uses them. Use
`gtiup unlink NAME` to explicitly unregister a linked toolchain.

Both GC modes list each eligible build and report a total based on allocated
filesystem blocks. The estimate skips multiply linked files and never follows
symlinks. Compression, snapshots, open files and shared blocks can affect the
change in available space. GC leaves external linked installs alone.

### Purge a dedicated linked install

Use `gtiup delete NAME --purge` **instead of** ordinary delete to permanently
remove the entire linked prefix and its registration. Check the path in
`gtiup list` first. If you already unregistered the name, verify the original
directory and link it again before purging it.

```sh
gtiup link old-build ~/.local/share/gti/linked/old-build
gtiup delete old-build --purge
```

This requires a single non-default linked install under
`~/.local/share/gti/linked/`. Redirected paths, overlapping registrations,
unexpected top-level entries and extra programs in `bin` are refused.
Everything inside the accepted install directories (`bin`, `include`, `lib`,
`share`) is removed, so keep unrelated files elsewhere. Bulk deletion never
purges linked files.

### Delete multiple toolchains

Preview the registrations and directories that would be removed before
running either command without `--dry-run`.

```sh
gtiup delete --all-except-channels --dry-run
gtiup delete --all --dry-run
```

- `gtiup delete --all-except-channels` keeps `tip`, `nightly`, `beta`, `stable`
  and any existing legacy `preview` registration. It removes named PR, branch
  and commit builds, explicit versions such as `v0.494.0`, and local links.
- `gtiup delete --all` removes every toolchain registration. The manager and
  its proxies stay installed.

Both commands clear the default if it is removed. Select a new default with
`gtiup default tip` when needed. Neither command edits project selection files.
A directory shared by several selected names is deleted once. Directories
still used by a retained channel and targets of local links are preserved.
Use `gtiup gc` separately for stale managed builds left by earlier updates.

## Use a local build

With gtiup 0.5.0 or later, register a GTI build you installed yourself as a
named toolchain, like `rustup toolchain link`:

```sh
cmake --install build --prefix ~/.local/gti-dev   # in a GTI compiler checkout
gtiup link dev ~/.local/gti-dev
gtiup default dev           # or: gti +dev, gtiup run dev gti_lsp, gti-toolchain
gtiup which gti             # ~/.local/gti-dev/bin/gti
gtiup unlink dev            # forget the link; the prefix is not touched
```

The prefix must contain an executable `bin/gti`, and `bin/gti_lsp` if it has
one, as regular files inside the prefix so the compiler finds its own
`share/gti` resources. A name starts with a letter and uses letters, digits,
`.`, `_` or `-`; channel and version names are reserved. A linked toolchain is
selected like any other (`gtiup default`, `gti +NAME`, `gtiup run`,
`GTIUP_TOOLCHAIN`, project files), and is used in place: reinstall into the
prefix to update it. Only explicit single-name `delete NAME --purge` can remove
linked files. GC leaves them alone, and `install`, `update` and `uninstall` refuse its name. Running
`gtiup link` again with the same name replaces the prefix.

## Retired preview channel

The preview channel is no longer published. `gtiup install preview`,
`gtiup update preview` and `--default-toolchain preview` fail with a message
suggesting `nightly`; gtiup never silently installs another channel instead. A
preview installed by an earlier gtiup keeps working through `gtiup default`,
`gti +preview` and project files until you `gtiup uninstall preview`.

## Channels and trust

Compiler archives come from `lang-gti-official/gti`; manager binaries come from
`lang-gti-official/gtiup`. These are independent release lifecycles. The
manager validates SHA256, archive paths and entry types, rolling source
identity, version identity and
release revocations before atomically changing a selection. A failed update
preserves the current selection.

Checksums and metadata are fetched over authenticated HTTPS from the official
GitHub repositories. This does not independently authenticate a compromised
release publisher. Releases also carry GitHub provenance attestations; optional
verification is available through `gh attestation verify`. gtiup does not yet
perform attestation verification itself.

## Neovim

Install the GTI Neovim plugin from `lang-gti-official/gti`, and enable its managed
mode with `vim.g.gti_toolchain = "gtiup"`. Configure the plugin without its legacy
compiler-download build hook. Keep gtiup on Neovim's PATH or set `GTIUP_PATH`.
The plugin resolves the selected project's matching LSP and parser through
`gtiup which`; it does not install another compiler or LSP. This requires the
managed-mode integration in the GTI plugin. See that repository's current setup
instructions for its availability and configuration.

## Build the GTI manager

The GTI implementation starts at `src/main.gti`. On Apple Silicon, build it on macOS 26 with the current tip toolchain. Its runtime uses floating-point conversion symbols from the macOS 26 system C++ library. With a recent GTI toolchain and access to the official GTI package registry:

```sh
gti fetch
gti build gtiup --release --locked --offline
gti test helper-tests --release
gti build gtiup-test --release --locked --offline
```

The release target uses the official endpoints. Only the separate test target accepts loopback fixture endpoints. See [the port tests](tests/README.md) for the independent CLI checks.

## C++ bootstrap

```sh
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build --parallel 4
ctest --test-dir build --output-on-failure
```

C++17, CMake 3.24+, zlib development files, and Python 3.9+ for tests are needed.
Linux development builds also need OpenSSL development files. macOS uses its SDK
libcurl and CommonCrypto. CMake downloads checksum-pinned JSON/libarchive sources
and, on Linux, libcurl. The bootstrap is tested but no longer released.
`GTIUP_SANITIZERS=ON` enables ASan/UBSan for development validation.

Tests use a separately compiled, loopback-only test client and temporary homes.
The production binary contains no test endpoint override. CI checks both native
platforms, release packaging, shell syntax, and bootstrap sanitizer runs. It never
checks out or builds the GTI compiler.

## Releases

To release: raise the version in both `gti.toml` and `src/version.gti` through a
PR. When CI passes on main and that version has no release yet, CI generates
provenance, creates the `vX.Y.Z` tag on that commit, and publishes an
immutable GitHub release. Existing releases are never overwritten. Toolchain
nightly/beta/stable publication stays in the compiler repository.

The GitHub build uses the two registry packages pinned in `gti.lock`. The original package archives and registry metadata are in `vendor/registry`, including their license files. CI copies these inputs to a fresh package cache and runs `gti fetch --offline` before compiling.
