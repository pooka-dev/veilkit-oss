# Releasing Veilkit

## Choose a version

Use the same release version in the core and both native `pyproject.toml` files and update both native Cargo manifests. Stable versions such as `0.1.0` match across all five manifests. For a release candidate, Python uses `0.2.0rc1` and Rust uses `0.2.0-rc.1`. The Git tag is the Python version prefixed with `v`.

After changing versions, run:

```sh
uv lock
cargo update --workspace --manifest-path native/formats/Cargo.toml
cargo update --workspace --manifest-path native/xlsx/Cargo.toml
python .github/scripts/release_version.py
```

Use a new version for a corrected distribution. For example, use `0.1.1` for a patch or `0.2.0` for the next feature release. PyPI retains published versions and prevents reuse of their file names. [Python version specifiers](https://packaging.python.org/en/latest/specifications/version-specifiers/) · [PyPI file reuse](https://docs.pypi.org/publishing/troubleshooting/)

## Build and release on GitHub

Run **Release** on `develop` from the Actions tab to rehearse. It builds the core wheel and source distribution, builds and tests both native wheels on Linux x64, macOS ARM64 and Windows x64, and uploads `veilkit-release-bundle` with SHA-256 checksums. The repository's default branch is `develop`. The production release history is on `main`.

For the automated branch flow, set the repository variable `RELEASE_ENABLED` to `true`. **Sandbox Release** runs on pushes to `develop` and can also be dispatched on that branch. It runs the same build matrix before creating the canary prerelease. Download `veilkit-release-bundle` from that Actions run to try the built packages. The canary prerelease records its verified source commit in `verified-source.txt`.

Run **Production Release** on `develop` and select the version bump. The production job checks the selected canary's verified source before updating the package versions, updating `main` with a force-with-lease check and creating the stable tag. The GitHub App specified by `RELEASE_APP_ID` and `RELEASE_APP_PRIVATE_KEY` needs repository contents write access and permission to update the protected branch and tag refs. For the first run with this workflow, merge it to `develop` and let Sandbox verify the candidate before dispatching Production Release. If packaging fails after the tag was created, re-run the tag-triggered **Release** run from Actions. Use the manual tag path below when the reviewed commit already contains the intended version.

After the rehearsal passes and the reviewed commit is on `main`, tag that commit. For example, with version `0.1.0` in the manifests:

```sh
git tag -a v0.1.0 -m "Veilkit 0.1.0"
git push https://github.com/pooka-dev/veilkit-oss.git v0.1.0
```

A valid tag push runs the same checks and attaches the verified bundle to a GitHub Release. During asset upload the release is a draft. Release-candidate tags are marked as prereleases. GitHub Actions runs on hosted runners and uses the repository's workflow token for the GitHub Release.

After the GitHub Release is published, download its assets and verify `SHA256SUMS`. Install the core wheel with pip and add the native wheels matching your platform when desired.

```sh
sha256sum -c SHA256SUMS  # Linux and Git Bash
shasum -a 256 -c SHA256SUMS  # macOS
python -m pip install ./veilkit-0.1.0-py3-none-any.whl
```

## Publish the Python core to a package index

Configure a Trusted Publisher separately on [TestPyPI](https://test.pypi.org/manage/account/publishing/) and [PyPI](https://pypi.org/manage/account/publishing/). For the first upload, add a pending publisher for project `veilkit`. For subsequent uploads, the same configured publisher can publish newer versions.

| Setting | Value |
| --- | --- |
| Owner | `pooka-dev` |
| Repository | `veilkit-oss` |
| Workflow name | `pypi.yml` |
| Environment | `testpypi` on TestPyPI, `pypi` on PyPI |

From Actions, run **Publish to PyPI** on the default branch, `develop`, with the published GitHub Release tag. Select `testpypi` to rehearse the registry upload, then select `pypi` to publish. The workflow verifies and submits the exact core wheel and sdist from GitHub Releases using a short-lived PyPI credential. The native wheels are available from the matching GitHub Release. [Trusted Publishing setup](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)

After publishing, install the stable version or pin a specific version:

```sh
python -m pip install 'veilkit[encryption]'
python -m pip install 'veilkit[encryption]==0.1.0'
```

For a TestPyPI smoke check of the dependency-free import:

```sh
python -m pip install --index-url https://test.pypi.org/simple/ --no-deps 'veilkit==0.1.0'
python -c 'import veilkit'
```
