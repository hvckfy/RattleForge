# Git over SSH

The `//forge_ssh:rattleforge_ssh` target builds one OpenSSH helper. It uses
the same `forge.db` and `repos/<id>.git` directories as the web service.
It needs no session, invitation or Git token keys. Start the new web service
once before using the helper so that schema version 2 is installed.

## OpenSSH example

This example uses a dedicated Unix account named `git` for both the forge
and Git transport, an existing private `RF_DATA` at `/srv/rattleforge` and
system Git at `/usr/bin/git`. Fang opens SQLite read-write even for lookups.
Keep the database and bare repositories writable only by the service account.
The helper and its parent directories must be root-owned and protected
against group and other writes. The account's shell must be able to run the
fixed command. Keep its startup files and environment under operator control.

Place the following account-specific block at the end of `sshd_config`.

```text
Match User git
    AuthenticationMethods publickey
    PubkeyAuthentication yes
    PubkeyAcceptedAlgorithms ssh-ed25519
    AuthorizedKeysFile none
    AuthorizedKeysCommand /usr/local/libexec/rattleforge_ssh keys /srv/rattleforge %u %t %k
    AuthorizedKeysCommandUser git
    DisableForwarding yes
    PermitTunnel no
    PermitTTY no
    PermitUserRC no
    AcceptEnv GIT_PROTOCOL
```

Keep `PermitUserEnvironment` off. Avoid other key sources, overlapping
`ForceCommand` settings and broad `AcceptEnv` patterns for this account.
An independent forced command could replace the one bound to the key.
Both paths in the example must be absolute. Components can contain ASCII
letters, digits, dots, underscores and hyphens. The data path must match
the directory used by the web service.

## User flow

Paste the `ssh-ed25519` public key under **Settings → SSH keys**.
Enter a name below it and select **+**. The label is stored separately from the public key. A trailing
comment is discarded. Each row has its own removal control with confirmation. Only one account can hold a given key. Clone with
`git clone git@forge.example:alice/RattleForge.git`. The URL variant
`ssh://git@forge.example/alice/RattleForge.git` is accepted by the parser.

OpenSSH supplies the offered key type and body to the lookup. A known key
gets a restricted command bound to that key's database ID and public bytes.
OpenSSH verifies the signature. For every new channel the helper checks the
same binding and the project's current permissions. Removing and re-adding a
key changes its ID. Revocation affects the next command. A Git process that
has already started may finish its transfer.

Only `git-upload-pack` and `git-receive-pack` with one quoted project path
are accepted. The helper resolves the numeric repository directory and starts
Git directly with inherited standard input and output. It suppresses local
Git diagnostics and disables hooks. Each invocation has a 30-minute deadline.
Set process, disk and concurrent-session limits for the service on the host.

## Local transport fixture

On Linux with Python 3 and SQLite 3.38 or newer, run the fixture from the
repository root after building both binaries.

```sh
python3 forge_ssh/tests/transport.py bazel-bin/rattleforge bazel-bin/forge_ssh/rattleforge_ssh
```

The fixture bootstraps a disposable database, seeds two synthetic public keys,
and connects Git directly to the returned forced command via a local client
stub. It exercises a binary transfer larger than 9 MiB, reader and writer
access, revocation and key reinsertion. It neither contacts an SSH server
nor tests signature verification or the host's OpenSSH configuration.
