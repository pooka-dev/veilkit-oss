# Optional native format engines

Download the release wheel and `SHA256SUMS` that match your Veilkit version from [GitHub Releases](https://github.com/pooka-dev/veilkit-oss/releases), verify the checksum, and install the local `.whl` file alongside Veilkit. Wheels target CPython 3.11 or later on Linux x64 and ARM64 (glibc 2.28 or later), macOS (universal2) and Windows x64.

To build from source, use Rust 1.94.1 or later, Python 3.11 or later, and `uvx`. Build and install from the repository root.

```sh
cargo check --locked --manifest-path native/formats/Cargo.toml
uvx --from maturin==1.13.3 maturin build --release --locked \
  --manifest-path native/formats/Cargo.toml --out dist/native-formats
python -m pip install ./packages/veilkit dist/native-formats/veilkit_native_formats-*.whl
```

Install the wheel for the target OS and architecture alongside Veilkit. It supplies `veilkit.documents.csv`, `veilkit.documents.markdown`, and the optional Rust pixel engine for `veilkit.image.redact` and `veilkit.image.veil`. Install the image extra to use the image adapter. The reversible operations use the normal Veilkit keyset backend.

CSV output uses the first line ending of the input (CRLF, LF or CR) for every record and keeps a missing final newline. Records are written again, so blank lines and quotes a field does not need are removed. Field values restore exactly. Use `token_mode="length"` to restore the original file bytes.

Markdown detection uses the current wheel to match fields across inline emphasis, with or without `policy=`. Markdown restoration with `polisher=` also uses a wheel built from this checkout. If a wheel with the same version is already installed, apply the rebuilt wheel with `python -m pip install --force-reinstall --no-deps dist/native-formats/veilkit_native_formats-*.whl`.

[Public format overview](https://github.com/pooka-dev/veilkit-oss/blob/develop/GUIDE.md#formats-and-options)
