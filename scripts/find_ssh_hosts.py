#!/usr/bin/env python3
"""find_ssh_hosts.py -- print the addresses on this PC's local networks with SSH (port 22) open.

Used by scripts/pi_deploy.sh to find the Pi when its address changed.
Scans every /24 network this PC has a private IPv4 address on.
"""
import ipaddress
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor


def local_networks():
    nets = set()
    try:
        out = subprocess.run(["ipconfig"] if sys.platform == "win32" else ["hostname", "-I"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    for tok in out.replace(":", " ").split():
        try:
            ip = ipaddress.ip_address(tok.strip())
        except ValueError:
            continue
        # Home/office LANs: 192.168.x.x and 10.x.x.x. Not 172.x (WSL/Hyper-V
        # adapters) and not subnet masks such as 255.255.255.0.
        if ip.version == 4 and (str(ip).startswith("192.168.") or str(ip).startswith("10.")):
            nets.add(ipaddress.ip_network(f"{ip}/24", strict=False))
    return sorted(nets)


def open22(ip):
    with socket.socket() as s:
        s.settimeout(1.0)
        return str(ip) if s.connect_ex((str(ip), 22)) == 0 else None


if __name__ == "__main__":
    hosts = [h for net in local_networks() for h in net.hosts()]
    with ThreadPoolExecutor(128) as ex:
        for ip in ex.map(open22, hosts):
            if ip:
                print(ip)
