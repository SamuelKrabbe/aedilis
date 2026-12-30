#!/usr/bin/env bash
# A throwaway Fedora in a virtual machine, for what must never be tried on a real PC. Needs no administrator rights here.
# usage: tools/vm.sh start | wait | ssh COMMAND | copy | stop      (disk.qcow2, seed.iso and key are in ~/.cache/aedilis-vm)
set -euo pipefail
here="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
cd "${AEDILIS_VM:-$HOME/.cache/aedilis-vm}"
options=(-i key -o IdentitiesOnly=yes -o IdentityAgent=none -p 2299 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=3)
inside() { ssh "${options[@]}" tester@127.0.0.1 "$@"; }
up() { for _ in $(seq 90); do inside true 2>/dev/null && return; sleep 1; done; echo "The virtual machine does not answer." >&2; exit 1; }
case "${1:-}" in
    start)
        qemu-system-x86_64 -enable-kvm -cpu host -smp 4 -m 4096 -display none -daemonize -pidfile pid -serial file:console.log \
            -drive file=disk.qcow2,if=virtio,discard=unmap -drive file=seed.iso,media=cdrom -nic user,model=virtio,hostfwd=tcp:127.0.0.1:2299-:22
        up ;;
    wait) up ;;
    ssh) shift; inside "$@" ;;
    copy) tar -C "$here" --exclude=.git --exclude=__pycache__ -cf - . | inside 'mkdir -p aedilis && tar -xf - -C aedilis' ;;
    stop) kill "$(cat pid)" ;;
    *) echo "usage: tools/vm.sh start | wait | ssh COMMAND | copy | stop" >&2; exit 2 ;;
esac
