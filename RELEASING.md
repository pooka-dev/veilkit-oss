# Releasing Veilkit

## Choose a version

Use the same release version in the core and both native `pyproject.toml` files and update both native Cargo manifests. Stable versions such as `0.1.0` match across all five manifests. For a release candidate, Python uses `0.2.0rc1` and Rust uses `0.2.0-rc.1`. The Git tag is the Python version prefixed with `v`.

Preview the eight manifest and lockfile changes with `python scripts/release/bump_version.py --dry-run <version>`. Save its output to a patch and use `git apply --check` to validate it. A version below the current package version requires `--allow-downgrade`, including an RC of the same stable version.

After changing versions, run:

```sh
uv lock
cargo update --workspace --manifest-path native/formats/Cargo.toml
cargo update --workspace --manifest-path native/xlsx/Cargo.toml
python .github/scripts/release_version.py
```

Use a new version for a corrected distribution. For example, use `0.1.1` for a patch or `0.2.0` for the next feature release. PyPI retains published versions and prevents reuse of their file names. [Python version specifiers](https://packaging.python.org/en/latest/specifications/version-specifiers/) · [PyPI file reuse](https://docs.pypi.org/publishing/troubleshooting/)

## Build and release on GitHub

Run **Release** on `develop` from the Actions tab to rehearse. It builds the core wheel and source distribution, builds and tests both native wheels on Linux x64, Linux ARM64, macOS and Windows x64, and uploads `veilkit-release-bundle` with SHA-256 checksums. The repository's default branch is `develop`. The production release history is on `main`.

The bundle is assembled after these checks pass.

| Distribution | Release runners | CPython |
| --- | --- | --- |
| Core wheel and source distribution | Linux x64, macOS ARM64, Windows x64 | 3.11 and 3.14 |
| Core wheel and source distribution | Linux x64 | 3.12 and 3.13 |
| Native formats and XLSX wheels (`cp311-abi3`) | Linux x64, Linux ARM64, macOS ARM64, Windows x64 | 3.12 |

The macOS native wheels are universal2 builds for Intel and Apple silicon. The suite runs on Apple silicon only, because cryptography publishes macOS wheels for Apple silicon only.

Each core check verifies the wheel and sdist against their SHA-256 entries. It installs the base wheel with pip offline, then installs each distribution with `[encryption]` in a fresh environment. It checks exact detection, masking, restoration from a reopened SQLite store, and rejection of the wrong key. The wheel check also runs the Python quickstarts from both repository READMEs and the package README. To repeat the check against downloaded assets from a checkout, run `python scripts/check_core_distribution.py <assets-directory> <version>` with the Python version you want to test. Installing the encryption dependencies and building the sdist use the package index.

The check resolves the all and Office extras without installing them and checks for acceleration runtime dependencies and bundled model weights. Python network and subprocess operations are rejected during the installed SDK examples.

For the automated branch flow, set the repository variable `RELEASE_ENABLED` to `true`. **Sandbox Release** runs on pushes to `develop` and can also be dispatched on that branch. The canary prerelease stays lightweight and records its source commit in `verified-source.txt` without running the full multi-platform build matrix. Before cutting a stable release, rehearse the full build matrix on `develop` or on the target canary tag (`gh workflow run release.yml --ref vX.Y.Z-canary.N`).

Run **Production Release** (`prod-release.yml`) on `develop` and select the version bump and canary. The job updates the package versions, pushes the stable tag and `main` with a force-with-lease check, and creates a **draft** GitHub Release with generated notes. The GitHub App specified by `RELEASE_APP_ID` and `RELEASE_APP_PRIVATE_KEY` needs repository `Contents: Read and write`, `Workflows: Read and write` (whenever commits between `main` and the canary touch `.github/workflows/`), and bypass permission for the protected branch and tag refs so that its tag push automatically triggers **Release** (`release.yml`).

When **Release** (`release.yml`) runs on a non-canary version tag (`v*`), it runs the full multi-platform build and verification matrix, uploads the verified distributions and `SHA256SUMS` to the draft GitHub Release, and publishes the release automatically.

- **Transient failure or `GITHUB_TOKEN` fallback**: re-run **Release** manually on the tag to finish attaching assets and publishing:

```sh
gh workflow run release.yml --ref "$tag"
```

- **Real build or test defect on a tag**: leave the draft GitHub Release unpublished (do not publish broken assets or reuse the failed tag), fix the issue on `develop` using a deploy-triggering commit type (`fix:` or `build:`, since `release.mjs` skips `docs:`/`ci:`-only changes for canaries), rehearse **Release** on the new canary tag, and run **Production Release** again with `bump=patch` to ship the next version (copy any unreleased notes from the unpublished draft into the new release notes, because generated notes only cover commits after the failed tag).

For a versioned GitHub Release with package assets, download its wheel and `SHA256SUMS`. Activate a fresh Python environment, verify the wheel, and install it. The commands below use `0.1.0` as an example. [GitHub Releases](https://github.com/pooka-dev/veilkit-oss/releases)

```sh
wheel=veilkit-0.1.0-py3-none-any.whl
# Linux and Git Bash
awk -v wheel="$wheel" '$2 == wheel' SHA256SUMS | sha256sum -c -
# macOS
awk -v wheel="$wheel" '$2 == wheel' SHA256SUMS | shasum -a 256 -c -
# Run after your checksum check reports OK.
python -m pip install './veilkit-0.1.0-py3-none-any.whl[encryption]'
```

On Windows PowerShell, use `Get-FileHash veilkit-0.1.0-py3-none-any.whl -Algorithm SHA256` and compare the result with the wheel's entry in `SHA256SUMS` before running the same pip command.

Run the [English](README.md#run-the-quickstart) or [Korean](README.ko.md#%EC%8B%A4%ED%96%89) quickstart. Native features require the matching release wheel for your platform. If you download all files listed in `SHA256SUMS`, verify the bundle using `sha256sum -c SHA256SUMS` or `shasum -a 256 -c SHA256SUMS`.

## Publish the Python core to a package index

PyPI publishing currently targets the core `veilkit` package first. Native wheels (`veilkit-native-formats` and `veilkit-native-xlsx`) remain available from the matching GitHub Release until their separate PyPI publishers are enabled.

Configure a Trusted Publisher separately on [TestPyPI](https://test.pypi.org/manage/account/publishing/) and [PyPI](https://pypi.org/manage/account/publishing/). For the first upload, add a pending publisher for `veilkit` with the settings below (when enabling native PyPI publishing later, add the same settings for `veilkit-native-formats` and `veilkit-native-xlsx`). For subsequent uploads, the configured publisher can publish newer versions.

| Setting | Value |
| --- | --- |
| Owner | `pooka-dev` |
| Repository | `veilkit-oss` |
| Workflow name | `pypi.yml` |
| Environment | `testpypi` on TestPyPI, `pypi` on PyPI |

From Actions, run **Publish to PyPI** on the default branch, `develop`, with the published GitHub Release tag. Leave `native` cleared (`false`, the default) to publish the core `veilkit` wheel and sdist only. Select `testpypi` to rehearse the registry upload, then select `pypi` to publish. The workflow verifies and submits the exact core wheel and sdist (and, only when `native` is enabled, the native wheels) from the GitHub Release using a short-lived PyPI credential. Files already on the index with the same SHA-256 are skipped. If a multi-package first upload creates one project and stops with a 403 for another, run the workflow again. [Trusted Publishing setup](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)

After publishing, install the stable version or pin a specific version. Veilkit is `0.x`, so applications should allow patch releases only with `~=`. For CSV, Markdown, the umya XLSX engine, `xlsx_bulk` and the Rust PNG engine, download the matching native wheels (`veilkit-native-formats`, `veilkit-native-xlsx`) and `SHA256SUMS` from the same GitHub Release, verify the checksums, and install the local `.whl` files alongside Veilkit. They target CPython 3.11 or later on Linux x64 and ARM64 (glibc 2.28 or later), macOS (universal2) and Windows x64. The 0.2.0 release has native wheels for Linux x64 and macOS ARM64 only. On Intel Macs, cryptography 49 and later publish no wheels, so pin `cryptography<49` or install a Rust toolchain to build it.

```sh
python -m pip install 'veilkit[encryption]'
python -m pip install 'veilkit[encryption]~=0.2.0'
python -m pip install 'veilkit[encryption]==X.Y.Z' ./veilkit_native_formats-X.Y.Z-*.whl ./veilkit_native_xlsx-X.Y.Z-*.whl
```

For a TestPyPI smoke check of the dependency-free import:

```sh
python -m pip install --index-url https://test.pypi.org/simple/ --no-deps 'veilkit==0.1.0'
python -c 'import veilkit'
```
