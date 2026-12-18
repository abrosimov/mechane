# keylayout

`mechane-keylayout` builds and installs two keyboard layouts, **EN-Prog** and
**RU-Prog**. They are copies of the system layouts ABC and Russian – PC with
one change: Option (+ Shift) + any key that types a symbol or a digit on the
US keyboard types that US symbol, in both layouts.

A keyboard that sends each symbol as Option (+ Shift, if the US symbol is on
Shift) + the US key then types the same symbol whichever layout is selected.
On a Mac keyboard, Option + `[` types `[` and Option + Shift + `[` types `{`
in both layouts.

## What the layouts contain

- Every key, in every modifier state, types what the source layout types: the
  generator reads it through `UCKeyTranslate`, the call text input uses, so
  nothing is written by hand.
- In the four Option states (Option, Shift + Option, and both with Caps Lock),
  the 21 symbol keys `` ` 1 2 3 4 5 6 7 8 9 0 - = [ ] \ ; ' , . / `` type the
  US symbol: plain without Shift, shifted with it.
- Dead keys become the character they show: Option + E types `´` straight away.
- Command and Control states are those of the source layout, so ⌘C, ⌘V and
  ⌃C behave as before in RU-Prog.
- One key map serves every keyboard type and is read as ANSI, the type of the
  virtual keyboard Karabiner-Elements presents.

| Layout | Source | Input source ID | Language |
|---|---|---|---|
| EN-Prog | `com.apple.keylayout.ABC` | `tech.abrosimov.keylayout.enprog` | `en` |
| RU-Prog | `com.apple.keylayout.RussianWin` | `tech.abrosimov.keylayout.ruprog` | `ru` |

Both live in one bundle, `Prog.bundle`, identified as
`tech.abrosimov.keylayout.prog`.

## Commands

```
mechane-keylayout generate --output <dir>
mechane-keylayout enable --bundle <path> [--disable <input source id>]...
mechane-keylayout verify
mechane-keylayout version
```

- `generate` writes `<dir>/Prog.bundle` from the layouts installed on this Mac.
  The output depends only on the macOS version's ABC and Russian – PC.
- `enable` registers the bundle with Text Input Sources, enables EN-Prog and
  RU-Prog, then disables the listed sources. It prints `changed` when anything
  changed and `ok` otherwise. A layout copied into `~/Library/Keyboard Layouts`
  may need a logout before macOS finds it; `enable` then fails with
  `no installed input source`.
- `verify` reads the installed EN-Prog and RU-Prog the same way the generator
  reads their sources and compares them key by key with what they should type.
  It exits 1 when a key differs or a layout is not enabled, and reports whether
  each layout is ASCII-capable (password fields switch to an ASCII-capable
  layout).

None of them needs administrator rights.

## Build and test

Needs Swift 6.2 or later (Xcode or the Command Line Tools) on macOS 14 or
later. CI uses Xcode 26.6, which ships Swift 6.3.3; `.swift-version` names the
same version for swiftly.

```
swift format lint --strict --recursive keylayout/Package.swift keylayout/Sources keylayout/Tests
swift package --package-path keylayout plugin --allow-writing-to-package-directory swiftlint --strict
swift test --package-path keylayout --sanitize=address
swift build --package-path keylayout -c release --build-system swiftbuild --arch arm64 --arch x86_64
```

`swift format format --in-place --recursive` with the same paths fixes the
formatting. The SwiftLint plugin asks for write access only because its
`--fix` option needs it.

Every target compiles in Swift 6 mode with warnings as errors, and SwiftLint
runs every rule except those listed in `.swiftlint.yml`. Nothing may stop the
process on purpose: force unwraps, `try!`, `as!`, `fatalError`, `precondition`
and `assert` are rejected, and failures are reported as errors.

The universal binary is `keylayout/.build/out/Products/Release/mechane-keylayout`.
The build uses Swift Build because XCBuild, the default for a universal
build, traps on a package with a plugin dependency.
`KeyLayoutCore` holds the model, the symbol patch and the XML output and makes
no system calls; `KeyLayoutSystem` reads layouts and manages input sources,
on the main thread as Text Input Sources requires. Raw pointers to the Carbon
C APIs stay in `CarbonBridge.swift`, the only file with `unsafe` expressions;
strict memory safety rejects them anywhere else.

## Install

```
brew install abrosimov/tap/mechane-keylayout
```

The released binary is signed with a Developer ID and notarised by Apple, and
GitHub attests that the release workflow built it. To check a download or an
installed copy:

```
gh attestation verify "$(command -v mechane-keylayout)" --repo abrosimov/mechane
```

### Installing the layouts by hand

Without a provisioning tool, on each Mac:

```
mechane-keylayout generate --output ~/Library/Keyboard\ Layouts
mechane-keylayout enable --bundle ~/Library/Keyboard\ Layouts/Prog.bundle \
  --disable com.apple.keylayout.ABC --disable com.apple.keylayout.RussianWin
mechane-keylayout verify
```

If `enable` reports `no installed input source`, log out and back in and run
it again. To undo: enable ABC and Russian – PC in System Settings › Keyboard ›
Input Sources, then delete `~/Library/Keyboard Layouts/Prog.bundle`.

## Release

1. Set `let version` in `Sources/mechane-keylayout/main.swift` and merge.
2. Tag the merge commit `keylayout/vX.Y.Z` and push the tag.
3. `release-keylayout` tests, builds the universal binary, signs it with the
   Developer ID, notarises it, attests the binary and its archive, publishes
   them as a GitHub release and opens a pull request in `abrosimov/homebrew-tap` that
   points `Formula/mechane-keylayout.rb` at it. That step needs the repository
   secret `HOMEBREW_TAP_TOKEN`; without it, update `url`, `version` and
   `sha256` in the formula by hand. Signing and notarisation need the secrets
   listed at the top of `.github/workflows/release-keylayout.yml`; without
   them the release fails instead of publishing an unsigned binary.
