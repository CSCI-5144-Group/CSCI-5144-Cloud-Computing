#!/usr/bin/env bash
# Provision an Ubuntu Linux guest with the tools required for the local experiment.
set -euo pipefail

case "$(uname -m)" in
  aarch64) arch=arm64 ;;
  x86_64) arch=amd64 ;;
  *) echo "Use an arm64 or amd64 Linux VM." >&2; exit 1 ;;
esac
if [[ "$(uname -s)" != "Linux" ]]; then
  echo "Run this script inside the Linux VM." >&2
  exit 1
fi

sudo apt-get update
sudo apt-get install -y build-essential ca-certificates containerd curl ethtool fuse3 iperf3 iproute2 iputils-ping python3 runc
sudo modprobe fuse
sudo modprobe sch_netem

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
nerdctl_version=2.1.6
soci_version=0.16.1
curl -fL "https://github.com/containerd/nerdctl/releases/download/v${nerdctl_version}/nerdctl-${nerdctl_version}-linux-${arch}.tar.gz" -o "$tmp/nerdctl.tar.gz"
curl -fL "https://github.com/awslabs/soci-snapshotter/releases/download/v${soci_version}/soci-snapshotter-${soci_version}-linux-${arch}.tar.gz" -o "$tmp/soci.tar.gz"
tar -xf "$tmp/nerdctl.tar.gz" -C "$tmp" nerdctl
tar -xf "$tmp/soci.tar.gz" -C "$tmp" soci soci-snapshotter-grpc
sudo install -m 0755 "$tmp/nerdctl" "$tmp/soci" "$tmp/soci-snapshotter-grpc" /usr/local/bin/
