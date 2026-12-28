#!/bin/bash
# Run once as root on the deployment host. Never replace an existing key set.
set -euo pipefail
umask 077
template=$(dirname -- "$0")/server.env.example
directory=/etc/rattleforge
if [[ ! -d "$directory" ]]; then
    install -d -m 0755 -o root -g root "$directory"
fi
temp=$(mktemp "$directory/.server.env.XXXXXXXX")
trap 'rm -f -- "$temp"' EXIT
{
    while IFS= read -r line || [[ -n "$line" ]]; do
        case "$line" in
            RF_SESSION_KEY=|RF_INVITE_KEY=|RF_GIT_KEY=|RF_RUNNER_KEY=|RF_SECRETS_KEY=)
                printf '%s' "$line"
                openssl rand -hex 32
                ;;
            *) printf '%s\n' "$line" ;;
        esac
    done < "$template"
} > "$temp"
ln -T -- "$temp" "$directory/server.env"
