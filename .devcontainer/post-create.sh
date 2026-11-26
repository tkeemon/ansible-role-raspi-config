#!/usr/bin/env bash
set -euo pipefail

pip install --user -r requirements.txt

# Make the role resolvable by its Galaxy name (used by tests/test.yml).
mkdir -p "$HOME/.ansible/roles"
ln -sfn "$PWD" "$HOME/.ansible/roles/tkeemon.raspi_config"

ansible --version | head -1
