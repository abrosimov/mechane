# yc-vpn

`yc-vpn` keeps a personal WireGuard VPN on one small Yandex Cloud VM that
sleeps between uses. `yc-vpn up` creates the VM the first time and only starts
it afterwards; the VM powers itself off once nobody has used it for a while
(2 hours by default). The client configs keep working across sleeps because the
VM keeps the same static IP and the same keys.

## What it creates

| Resource | Name | Details |
|---|---|---|
| Instance | `yc-vpn` | preemptible, `standard-v3`, 2 cores at 20 %, 1 GB RAM, Ubuntu 26.04 LTS (`ubuntu-2604-lts` from `standard-images`) |
| Boot disk | `yc-vpn` | `network-hdd`, 10 GB (the image's minimum), deleted with the instance |
| Static IP | `yc-vpn` | the instance's public address |
| Subnet | `yc-vpn-<zone>` | only when the chosen zone has no subnet in the network `default`; a free `/24` from `10.128.0.0/9` |

Every resource carries the label `managed-by=yc-vpn`. The tool never touches a
resource of the same name without that label; it stops and says so instead.

The server is configured entirely by cloud-init user data passed at creation:
the `wireguard` package, IPv4 forwarding, `wg0` with NAT for the tunnel
network out of every other interface, a systemd timer that powers the VM off
when it has been up for the idle timeout and no peer has completed a handshake
for as long, and the unit `yc-vpn-ready.service`. That unit runs on every boot
after `wg-quick@wg0` and writes `yc-vpn ready at <time>` to the serial console
when WireGuard is active, or `yc-vpn failed at <time>: <reason>` when it is
not. `up` waits for that line from the current boot and reports a failure with
its reason; when cloud-init has printed its final `finished at` line for the
boot and no report follows within one more poll, `up` fails at once instead of
waiting out its timeout. Every file in the user data is base64-encoded, because
`yc` replaces `$NAME` in the user-data file with environment variables; `up`
refuses user data that still contains a `$`, which only the SSH public key can
bring in. Nothing connects to the server over SSH.

## Cost model

- **Running:** the instance at the preemptible rate, the disk and the static
  IP.
- **Stopped** (after the idle power-off, `yc-vpn stop`, or a preemption):
  only the disk and the static IP. A preemptible instance is stopped by the
  cloud at least once every 24 hours and may be stopped earlier; `up` starts
  it again.
- **Destroyed:** nothing. Subnets created by the tool are left in place.

## Install

Needs [uv](https://docs.astral.sh/uv/).

```
uv tool install "git+https://github.com/abrosimov/mechane#subdirectory=yc-vpn"
```

## Prerequisites

- The [Yandex Cloud CLI](https://yandex.cloud/en/docs/cli/quickstart) `yc` on
  `PATH`, logged in, with a `folder-id` configured (`yc init` does both).
- In that folder, permission to create instances, disks, subnets and static
  addresses, and the network `default`.
- One of the secret stores below.

## Usage

```
yc-vpn up [--store keychain|openbao|keyring] [--openbao-mount M] [--openbao-path P]
          [--zones Z1,Z2,...] [--port N] [--network-prefix A.B.C] [--clients N]
          [--dns IP] [--idle-timeout DURATION] [--qr N] [--ssh-key PATH]
yc-vpn status
yc-vpn stop
yc-vpn qr N [--text]
yc-vpn conf N [--output PATH]
yc-vpn export N
yc-vpn move-keys --store keychain|openbao|keyring [--openbao-mount M] [--openbao-path P]
yc-vpn destroy [--yes]
```

- `up` starts the instance when it is stopped and waits until the server
  reports, for the current boot, that WireGuard is up; when the instance is
  already running it still waits for that report. When no instance exists it
  creates everything first. `--qr N` prints the first N client configs as QR
  codes for phones. It ends with a line naming `conf N` and `qr N` for getting
  a client config later.
- `status` shows the instance state and zone, the static IP, the settings and
  where the keys are kept.
- `stop` stops the instance now instead of waiting for the idle power-off.
- `qr N` prints client N's config as a QR code, for the WireGuard app on a
  phone; `qr N --text` prints the WireGuard config itself. It reads the
  remembered settings and the key store only and never calls the cloud.
- `conf N` writes client N's config, the same text as `qr N --text`, to a new
  file for the WireGuard app on a desktop, which names the tunnel after the
  file: `yc-vpn.conf` for client 1 and `yc-vpn-N.conf` for client N, in the
  current directory, or the file given with `--output PATH`. The file is
  created with mode `0600`, so it is never readable by others; `conf` refuses
  to replace an existing file and does not create a missing directory. It
  prints the file's path; import the file in WireGuard (on macOS, **Import
  Tunnel(s) from File**) and then delete it, because it holds the client's
  private key. Like `qr`, it never calls the cloud. `yc-vpn` writes a client
  config to disk only here.
- `export N` prints client N's config, the same text as `qr N --text`, for
  scripts that install the tunnel; see [Automation](#automation).
- `move-keys --store S` moves the master key to another secret store; see
  [Moving the keys](#moving-the-keys). Like `qr`, it never calls the cloud.
- `destroy` lists what it will delete (instance, disk, static IP, the master
  key in its store and the config directory described under
  [Files](#files)), asks for confirmation unless `--yes` is given, and deletes
  them.

### Settings

| Flag | Default | Meaning |
|---|---|---|
| `--port` | `43517` | UDP port WireGuard listens on |
| `--network-prefix` | `192.168.55` | first three octets of the tunnel network; the server is `.1`, client N is `.N+1` |
| `--clients` | `3` | number of client configs, 1 to 253 |
| `--dns` | `77.88.8.8` | DNS server written into the client configs (Yandex DNS, so answers that depend on the client's location match Russia) |
| `--idle-timeout` | `2h` | power the VM off after this long without a client handshake (and at least this long after boot), such as `45m` or `1h30m`; at least `5m`, or `0` to never power off |

The settings are fixed when the instance is created. `up` with different
settings on an existing deployment refuses and tells you to run `destroy`
first.

### Secret stores

All private keys are derived from one random master key, which lives in a
secret store you choose on the first `up`, with `--store` or, when `up` runs
in a terminal, at a prompt. The choice is remembered; a later `up --store`
that differs from it is refused and points to `move-keys`, which switches
stores without touching the VM. The master key is never passed on a command
line.

| Store | Prerequisites | Where the key is |
|---|---|---|
| `keychain` | macOS | the login keychain, a generic password with service `yc-vpn` and account `master-key`, written through `security` |
| `openbao` | `BAO_ADDR` (an `https://` address) and, for a private CA, `BAO_CACERT`; a token in `BAO_TOKEN` or the file `bao login` writes (`~/.vault-token`, or `BAO_TOKEN_PATH`); the `VAULT_` names work as well | KV v2, field `master_key` at mount `secret`, path `yc-vpn`, or `--openbao-mount` and `--openbao-path`; TLS is verified against `BAO_CACERT` or the system's trust store |
| `keyring` | the [keyring](https://pypi.org/project/keyring/) CLI on `PATH` (`uv tool install keyring`), with whatever backend you configured for it | service `yc-vpn`, user `master-key` |

```
yc-vpn up --store keychain
BAO_ADDR=https://bao.example.org BAO_CACERT=~/ca.pem yc-vpn up --store openbao --openbao-path vpn/yc
yc-vpn up --store keyring
```

The OpenBao token needs `create`, `update` and `read` on
`<mount>/data/<path>`, and `delete` on `<mount>/metadata/<path>` for
`destroy` and for `move-keys` away from OpenBao.

### Moving the keys

```
BAO_ADDR=https://bao.example.org yc-vpn move-keys --store openbao --openbao-path vpn/yc
```

`move-keys` moves the master key from the store named in `config.json` to the
one given with `--store`, and keeps everything else: the VM, its static IP,
the settings and the keys themselves, so the client configs keep working. It
needs no cloud access. In order, it:

1. reads the master key from the current store and checks that it is a
   master key;
2. writes it to the new store and reads it back, failing unless the same key
   comes back;
3. points `config.json` at the new store;
4. deletes the key from the old store.

An interruption at any step leaves the key in the store `config.json` names.
After an interruption before step 3, `config.json` still names the old store,
and running `move-keys` again with the same `--store` finishes the move. After
one between steps 3 and 4, the move is done but the old copy stays; delete it
from the old store by hand.

- When the new store is the one already named, nothing happens.
- When the new store already holds a different master key, `move-keys`
  refuses and changes nothing; delete that key or choose another store.
- When the new store already holds the same key, it is not written again.
  If the move is between `keychain` and `keyring`, the old copy is then kept,
  because with the keyring CLI's macOS backend both names are the same
  keychain item and deleting one would delete the other.
- When the old copy cannot be deleted, the move still stands and `move-keys`
  exits with an error asking you to delete that copy by hand.
- Without a `config.json` there is nothing to move; run `up` first.

Both stores are reached with the same environment, so moving between two
OpenBao servers in one step is not possible; between two paths or mounts of
the same server it is.

### Automation

`export N` is the command for provisioning tools that keep a client's tunnel
in step with the deployment, for example writing it for `wg-quick` on every
run. It asks nothing and does not need a terminal, though the key store may
still show its own unlock dialog, as a locked login keychain does. Its exit
status says what to do with the tunnel:

| Exit | Meaning | stdout | stderr |
|---|---|---|---|
| `0` | a deployment is configured locally and the instance `yc-vpn` exists in the cloud, in any state (a stopped VM still exists) | client N's config, the same text as `qr N --text` | nothing |
| `3` | there is nothing to connect to: no `config.json`, or no instance `yc-vpn` in the cloud | nothing | one line, `yc-vpn: nothing to connect to: ` and which of the two |
| `1` | the state could not be determined: `yc` missing, not logged in or without a folder, a network failure, an unusable `config.json`, N outside 1 to the number of clients, a key store that cannot be read, or an instance `yc-vpn` without the label `managed-by=yc-vpn` | nothing | `yc-vpn: error: ` and the reason |

Install the printed config on `0`, remove the tunnel on `3`, and leave it as
it is on any other status, which also covers `2` for a malformed command line
and `130` for an interrupt. Comparing the printed config with the installed
one tells whether the keys or the IP changed. Without `config.json`, `export`
exits `3` without running `yc`. Its only cloud calls are `yc config get
folder-id` and `yc compute instance list`, which change nothing. The config
holds the client's private key and is written to stdout only, never to the
command line or stderr; keep it out of logs.

### Zones

`up` tries `ru-central1-a`, `ru-central1-d`, `ru-central1-e` and
`ru-central1-b` in that order; `--zones` replaces the list. Before creating
anything it skips a zone that is not `UP` or whose quotas are too small for
the VM (cores, memory, HDD space, instance and disk counts, static addresses,
and a subnet when one is needed). When the quota service cannot be read it
tries every zone. A zone that still refuses the VM while it is being created
is cleaned up (everything that attempt created is deleted) and the next zone
is tried. Each skipped or refused zone is printed with its reason, and when no
zone works `up` fails with a summary of all of them.

### Files

`config.json` in the config directory (directory `0700`, file `0600`) holds no
secret: the store choice and its mount and path, the settings, and the static
IP the client configs point to. The config directory is
`$XDG_CONFIG_HOME/yc-vpn` when `XDG_CONFIG_HOME` is set to an absolute path,
and `~/.config/yc-vpn` otherwise; a relative value is ignored, as the
[XDG Base Directory specification](https://specifications.freedesktop.org/basedir-spec/latest/)
requires. The file is the protobuf JSON form of the message `Config` in
`proto/mechane/yc_vpn/config/v1/config.proto`.

Client configs route all IPv4 and IPv6 traffic through the tunnel. The
server's private key reaches the VM in its instance metadata, as part of the
cloud-init user data.

### Debugging over SSH

When `~/.ssh/id_ed25519.pub` exists (or the key given with `--ssh-key`), the
VM is created with a user `yc-user` that accepts it and may use `sudo`. The
key is part of the user data, so it only applies when the instance is created.
The serial port output is available with
`yc compute instance get-serial-port-output yc-vpn`.

## Build and test

```
uv run --directory yc-vpn buf lint
uv run --directory yc-vpn ruff format --check
uv run --directory yc-vpn ruff check
uv run --directory yc-vpn pyrefly check
uv run --directory yc-vpn pytest
uv build --directory yc-vpn
```

The commands run from the repository root; inside `yc-vpn/`, drop
`--directory yc-vpn`. Ruff runs every rule except the few listed in
`pyproject.toml`, and pyrefly runs with every check enabled.

Every file format the tool reads or writes is described in `proto/`: the
config file, the fields read from `yc --format json`, the OpenBao KV v2 bodies
and the cloud-init user data. The Python modules generated from it go to
`gen/`, which is not committed. The build hook `hatch_build.py` regenerates
them with `buf generate` on every build of the checkout, and `uv sync` and
every `uv run` build it when `proto/`, `buf.yaml`, `buf.gen.yaml`,
`hatch_build.py` or `pyproject.toml` has changed or `gen/` is missing, so the
checks above always see current code. The generator versions are the
`generate` dependency group in `pyproject.toml`. An sdist carries `gen/`, so a
wheel built from it needs neither generator.
