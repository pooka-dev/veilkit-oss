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

Run **Release** on `main` from the Actions tab to rehearse. It builds the core wheel and source distribution, builds and tests both native wheels on Linux x64, macOS ARM64 and Windows x64, and uploads `veilkit-release-bundle` with SHA-256 checksums.

After the rehearsal passes, tag the reviewed commit on the default branch. For the initial version:

```sh
git tag -a v0.1.0 -m "Veilkit 0.1.0"
git push https://github.com/pooka-dev/veilkit-oss.git v0.1.0
```

A valid tag push runs the same checks and attaches the verified bundle to a GitHub Release. During asset upload the release is a draft. Release-candidate tags are marked as prereleases. GitHub Actions runs on hosted runners and uses the repository's workflow token for the GitHub Release.

## Publish the Python core to a package index

Configure a Trusted Publisher separately on [TestPyPI](https://test.pypi.org/manage/account/publishing/) and [PyPI](https://pypi.org/manage/account/publishing/). For the first upload, add a pending publisher for project `veilkit`. For subsequent uploads, the same configured publisher can publish newer versions.

| Setting | Value |
| --- | --- |
| Owner | `pooka-dev` |
| Repository | `veilkit-oss` |
| Workflow name | `pypi.yml` |
| Environment | `testpypi` on TestPyPI, `pypi` on PyPI |

From Actions, run **Publish to PyPI** on `main` with the published GitHub Release tag. Select `testpypi` to rehearse the registry upload, then select `pypi` to publish. The workflow verifies and submits the exact core wheel and sdist from GitHub Releases using a short-lived PyPI credential. The native wheels are available from the matching GitHub Release. [Trusted Publishing setup](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)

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
