# mechane

macOS tweaks, keyboard layouts and small wrappers, one module per directory.

Each module is self-contained: its own toolchain, tests, README and CI job,
released under its own tag `<module>/vX.Y.Z` and installed through the
Homebrew tap `abrosimov/tap`.

| Module | What it does |
|---|---|
| [keylayout](keylayout/README.md) | EN-Prog and RU-Prog: ABC and Russian – PC where Option (+ Shift) + a symbol key types the US symbol |
| [yc-vpn](yc-vpn/README.md) | A WireGuard VPN on one Yandex Cloud VM that sleeps between uses and is woken by `yc-vpn up` |
