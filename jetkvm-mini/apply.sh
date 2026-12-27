#!/bin/bash
# usage: apply.sh <checkout of github.com/jetkvm/mini at ccd40e0ede51eab755323f1fa23f27ce763f80f3>
# Puts the power button into JetKVM's firmware. The three components are links into this repository.
set -e
here=$(cd "$(dirname "$0")" && pwd); mini=$(cd "$1" && pwd)
git -C "$mini" apply "$here/power-button.patch"
cp "$here"/patches/*.patch "$mini/patches/"
cp "$here"/patches/tests/*.py "$mini/patches/tests/"
for part in pb_proto pb_client jetkvm_power_button; do
  ln -s "$here/../firmware/components/$part" "$mini/components/$part"
done
