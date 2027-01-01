"""ACL-3674: fixed ports for a Windows acceptance that binds them long after choosing them.

A port from the dynamic range can be handed out (or reserved by Windows) in that gap, and the
bind then fails with WinError 10013. These come from below the range this machine reports.
"""
import random
import re
import socket
import subprocess

_SPAN = 20000


def dynamic_range_start(netsh_output=None):
    """First port Windows gives out on its own, as `netsh` reports it on this machine."""
    if netsh_output is None:
        netsh_output = subprocess.run(["netsh", "int", "ipv4", "show", "dynamicport", "tcp"],
                                      check=True, capture_output=True, text=True, errors="replace",
                                      timeout=20).stdout
    # Two "label : number" lines - start port, then count; the labels are localised.
    numbers = re.findall(r":\s*(\d+)\s*$", netsh_output, re.M)
    assert len(numbers) == 2, ("cannot read the dynamic port range", netsh_output)
    return int(numbers[0])


def can_bind(port):
    """Exclusive bind: refused for a taken port and for one Windows has reserved."""
    with socket.socket() as sock:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def free_ports_below_dynamic_range(count, *, netsh_output=None, usable=can_bind, rng=random):
    end = dynamic_range_start(netsh_output)
    candidates = list(range(max(1024, end - _SPAN), end))
    rng.shuffle(candidates)
    ports = []
    for port in candidates:
        if usable(port):
            ports.append(port)
            if len(ports) == count:
                return ports
    raise AssertionError(f"fewer than {count} free ports below the dynamic range starting at {end}")
