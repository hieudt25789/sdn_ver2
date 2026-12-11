#!/usr/bin/env python3

import os
from functools import partial

from mininet.topo import Topo
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController, CPULimitedHost
from mininet.link import TCLink
from mininet.cli import CLI

# Support both:
#   python3 topology/topology.py
#   import topology.topology
#
# Mail server do Nguoi 2 quan ly bang server/manage.sh (banner co server_id).
# Module start_smtp_servers KHONG co trong repo; chi dung khi dat
# START_SMTP_FROM_TOPOLOGY=1 va module ton tai, tranh 2 server tranh cong 25.
start_smtp_servers = stop_smtp_servers = None
if os.getenv("START_SMTP_FROM_TOPOLOGY", "0") == "1":
    try:
        from topology.start_smtp_servers import start_smtp_servers, stop_smtp_servers
    except ImportError:
        try:
            from start_smtp_servers import start_smtp_servers, stop_smtp_servers
        except ImportError:
            print("[WARNING] Khong co start_smtp_servers.py; dung server/manage.sh")


# ==================================================
# EXPERIMENT CONFIGURATION
# EQUAL: Homogeneous resources
# K1: Legacy alias of EQUAL
# K2: Heterogeneous resources
# ==================================================

MODE = os.getenv("MODE", "K2").upper()

if MODE in ("EQUAL", "K1"):
    CPU_H3 = CPU_H4 = CPU_H5 = 0.4
    BW_H3 = BW_H4 = BW_H5 = 20

elif MODE == "K2":
    CPU_H3 = 0.3
    CPU_H4 = 0.2
    CPU_H5 = 0.1

    BW_H3 = 30
    BW_H4 = 20
    BW_H5 = 10

else:
    raise ValueError(
        f"Invalid MODE={MODE}. Choose EQUAL, K1 or K2."
    )

# [2.7] Gioi han hang doi (so goi) tren link server: khi flood vuot bang thong,
# goi bi drop thay vi xep hang vo han -> probe thay Loss that (degraded/unhealthy).
# QUEUE_SIZE=0 de tat (hang doi mac dinh cua tc).
QUEUE_SIZE = int(os.getenv("QUEUE_SIZE", "50"))
SERVER_LINK_OPTS = {"max_queue_size": QUEUE_SIZE} if QUEUE_SIZE > 0 else {}


# ==================================================
# MININET TOPOLOGY
# ==================================================

class LoadBalancerTopo(Topo):

    def build(self):

        # Client hosts
        self.addHost("h1", ip="10.0.0.1/24")
        self.addHost("h2", ip="10.0.0.2/24")

        # Web server hosts
        self.addHost(
            "h3",
            ip="10.0.0.3/24",
            cpu=CPU_H3
        )

        self.addHost(
            "h4",
            ip="10.0.0.4/24",
            cpu=CPU_H4
        )

        self.addHost(
            "h5",
            ip="10.0.0.5/24",
            cpu=CPU_H5
        )

        # OpenFlow switch
        s1 = self.addSwitch("s1")

        # Client links
        self.addLink("h1", s1, cls=TCLink, bw=100)
        self.addLink("h2", s1, cls=TCLink, bw=100)

        # Server links
        self.addLink("h3", s1, cls=TCLink, bw=BW_H3, **SERVER_LINK_OPTS)
        self.addLink("h4", s1, cls=TCLink, bw=BW_H4, **SERVER_LINK_OPTS)
        self.addLink("h5", s1, cls=TCLink, bw=BW_H5, **SERVER_LINK_OPTS)


# ==================================================
# RUN EXPERIMENT
# ==================================================

def run():

    topo = LoadBalancerTopo()

    switch = partial(
        OVSSwitch,
        protocols="OpenFlow13",
        failMode="secure"
    )

    net = Mininet(
        topo=topo,
        host=CPULimitedHost,
        link=TCLink,
        switch=switch,
        controller=None,
        autoSetMacs=True,
        build=False
    )

    try:

        print("\n======================================")
        print(" SDN LOAD BALANCER")
        print("======================================")
        print(f"EXPERIMENT MODE: {MODE} | QUEUE_SIZE: {QUEUE_SIZE or 'default'}")

        # Connect to external Ryu controller
        net.addController(
            "c0",
            controller=RemoteController,
            ip="127.0.0.1",
            port=6633
        )

        # Build and start topology
        net.build()
        net.start()

        print("\nTopology started successfully.")

        # Start SMTP backends on h3, h4 and h5 (TCP port 25)
        if start_smtp_servers is not None:
            start_smtp_servers(net)
        else:
            print("SMTP backends: chay 'sudo ./server/manage.sh start' "
                  "(run_experiment.sh tu goi).")

        # Display topology information
        print("\n======================================")
        print(" TOPOLOGY INFORMATION")
        print("======================================")

        print("Controller: 127.0.0.1:6633")

        print("h1: Client 1 - 10.0.0.1")
        print("h2: Client 2 - 10.0.0.2")

        print(
            f"h3: Server 1 - 10.0.0.3 "
            f"- CPU {CPU_H3} - BW {BW_H3} Mbps"
        )

        print(
            f"h4: Server 2 - 10.0.0.4 "
            f"- CPU {CPU_H4} - BW {BW_H4} Mbps"
        )

        print(
            f"h5: Server 3 - 10.0.0.5 "
            f"- CPU {CPU_H5} - BW {BW_H5} Mbps"
        )

        print("\nTopology is ready!")
        print("Use 'pingall' to test connectivity.")
        print("Use 'exit' to stop the topology.")

        # Enter Mininet CLI
        CLI(net)

    finally:

        print("\nStopping SMTP backends...")
        try:
            if stop_smtp_servers is not None:
                stop_smtp_servers(net)
        except Exception as exc:
            print(f"[WARNING] SMTP shutdown error: {exc}")

        print("\nStopping Mininet...")
        net.stop()

        print("Mininet stopped.")


if __name__ == "__main__":
    run()
