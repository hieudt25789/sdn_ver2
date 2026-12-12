
from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import (
    CONFIG_DISPATCHER,
    MAIN_DISPATCHER,
    set_ev_cls
)
from ryu.ofproto import ofproto_v1_3
from ryu.lib import hub
import socket
import subprocess
import time
from ryu.lib.packet import (
    packet,
    ethernet,
    arp,
    ipv4,
    tcp,
    ether_types
)


class LoadBalancer(app_manager.RyuApp):

    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    # ==================================================
    # 1. VIRTUAL IP CONFIGURATION
    # ==================================================

    VIP = '10.0.0.100'
    VIP_MAC = '02:00:00:00:00:64'
    SERVICE_PORT = 25

    # ==================================================
    # 2. WEB SERVER CONFIGURATION
    # ==================================================

    SERVERS = [
        {
            'name': 'Server 1',
            'ip': '10.0.0.3',
            'mac': '00:00:00:00:00:03',
            'port': 3
        },
        {
            'name': 'Server 2',
            'ip': '10.0.0.4',
            'mac': '00:00:00:00:00:04',
            'port': 4
        },
        {
            'name': 'Server 3',
            'ip': '10.0.0.5',
            'mac': '00:00:00:00:00:05',
            'port': 5
        }
    ]

    # ==================================================
    # 3. CLIENT CONFIGURATION
    # ==================================================

    CLIENTS = {
        '10.0.0.1': {
            'name': 'Client 1',
            'mac': '00:00:00:00:00:01',
            'port': 1
        },
        '10.0.0.2': {
            'name': 'Client 2',
            'mac': '00:00:00:00:00:02',
            'port': 2
        }
    }

    # Idle timeout used to estimate inactive connections
    # Flow ICMP L2 (chong PacketIn storm khi ping flood)
    ICMP_FLOW_IDLE_TIMEOUT = 10

    FLOW_IDLE_TIMEOUT = 15

    # Health check configuration
    HEALTH_CHECK_INTERVAL = 5
    HEALTH_CHECK_TIMEOUT = 1
    HEALTH_CHECK_FAIL_THRESHOLD = 2
    HEALTH_CHECK_SUCCESS_THRESHOLD = 2

    # ==================================================
    # 4. INITIALIZATION
    # ==================================================

    def __init__(self, *args, **kwargs):
        super(LoadBalancer, self).__init__(*args, **kwargs)

        # Number of active connections per server
        self.active_connections = {
            server['ip']: 0
            for server in self.SERVERS
        }

        # Connection tracking table
        self.connection_table = {}

        # Map cookie to connection key
        self.cookie_to_connection = {}

        # Unique cookie counter
        self.next_cookie = 1

        # Round Robin tie-breaking index
        self.rr_index = 0

        # Backend health state
        self.server_health = {
            server['ip']: {
                'healthy': False,
                'consecutive_failures': 0,
                'consecutive_successes': 0
            }
            for server in self.SERVERS
        }

        # Basic MAC learning
        self.mac_to_port = {}

        # ==============================================
        # PERFORMANCE METRICS
        # ==============================================
        self.metrics = {
            'packet_in_count': 0,
            'vip_packet_in_count': 0,
            'flow_mod_count': 0,
            'new_connection_count': 0,
            'flow_install_count': 0,
            'flow_install_total_ms': 0.0,
            'flow_install_max_ms': 0.0,
        }

        self.logger.info('SDN Load Balancer initialized')
        self.logger.info('VIP: %s', self.VIP)
        self.logger.info(
            '[LEAST CONNECTIONS] Initial counters: %s',
            self.active_connections
        )

        # Start periodic backend health checks
        self.health_thread = hub.spawn(self.health_check_loop)

        # Start periodic performance metrics reporting
        self.metrics_thread = hub.spawn(self.metrics_report_loop)

    # ==================================================
    # 5. SERVER HEALTH CHECK
    # ==================================================

    def check_server_health(self, server):
        """Check backend TCP service from Mininet H1 namespace."""
        try:
            pid_result = subprocess.run(
                ['pgrep', '-f', '^bash --norc --noediting -is mininet:h1$'],
                capture_output=True,
                text=True,
                timeout=1
            )

            if pid_result.returncode != 0:
                return False

            h1_pid = pid_result.stdout.strip().splitlines()[0]

            probe = subprocess.run(
                [
                    'mnexec', '-a', h1_pid,
                    '/usr/bin/python3', '-c',
                    (
                        'import socket, sys; '
                        's = socket.create_connection('
                        '(sys.argv[1], int(sys.argv[2])), timeout=1); '
                        's.close()'
                    ),
                    server['ip'],
                    str(self.SERVICE_PORT)
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=self.HEALTH_CHECK_TIMEOUT + 1
            )

            return probe.returncode == 0

        except (OSError, subprocess.TimeoutExpired, IndexError):
            return False

    def health_check_loop(self):
        """Periodically update backend health status."""
        while True:
            for server in self.SERVERS:
                ip = server['ip']
                state = self.server_health[ip]
                is_healthy = self.check_server_health(server)

                if is_healthy:
                    state['consecutive_successes'] += 1
                    state['consecutive_failures'] = 0

                    if (
                        not state['healthy']
                        and state['consecutive_successes']
                        >= self.HEALTH_CHECK_SUCCESS_THRESHOLD
                    ):
                        state['healthy'] = True
                        state['consecutive_successes'] = 0
                        self.logger.info(
                            '[HEALTH CHECK] %s (%s) RECOVERED',
                            server['name'], ip
                        )
                else:
                    state['consecutive_failures'] += 1
                    state['consecutive_successes'] = 0

                    if (
                        state['healthy']
                        and state['consecutive_failures']
                        >= self.HEALTH_CHECK_FAIL_THRESHOLD
                    ):
                        state['healthy'] = False
                        state['consecutive_failures'] = 0
                        self.logger.warning(
                            '[HEALTH CHECK] %s (%s) DOWN - removed from selection',
                            server['name'], ip
                        )

            hub.sleep(self.HEALTH_CHECK_INTERVAL)

    # ==================================================
    # 6. LEAST CONNECTIONS ALGORITHM
    # ==================================================

    def select_server(self):

        healthy_servers = [
            server for server in self.SERVERS
            if self.server_health[server['ip']]['healthy']
        ]

        if not healthy_servers:
            self.logger.error(
                '[LEAST CONNECTIONS] No healthy backend available'
            )
            return None

        min_connections = min(
            self.active_connections[server['ip']]
            for server in healthy_servers
        )

        candidates = [
            server for server in healthy_servers
            if self.active_connections[server['ip']]
            == min_connections
        ]

        # Round Robin tie-breaking
        server = candidates[
            self.rr_index % len(candidates)
        ]

        self.rr_index += 1

        self.logger.info(
            '[LEAST CONNECTIONS] Selected %s (%s), active=%s',
            server['name'],
            server['ip'],
            self.active_connections[server['ip']]
        )

        return server

    # ==================================================
    # 6. ADD OPENFLOW RULE
    # ==================================================

    def add_flow(
        self,
        datapath,
        priority,
        match,
        actions,
        idle_timeout=FLOW_IDLE_TIMEOUT,
        cookie=0,
        send_flow_removed=False
    ):

        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        instructions = [
            parser.OFPInstructionActions(
                ofproto.OFPIT_APPLY_ACTIONS,
                actions
            )
        ]

        flags = 0

        if send_flow_removed:
            flags = ofproto.OFPFF_SEND_FLOW_REM

        flow_mod = parser.OFPFlowMod(
            datapath=datapath,
            cookie=cookie,
            priority=priority,
            match=match,
            instructions=instructions,
            idle_timeout=idle_timeout,
            flags=flags
        )

        datapath.send_msg(flow_mod)
        self.metrics['flow_mod_count'] += 1

    # ==================================================
    # 7. CONNECTION TRACKING
    # ==================================================

    def register_connection(
        self,
        client_ip,
        client_port,
        server
    ):

        key = (client_ip, client_port)

        if key in self.connection_table:
            return self.connection_table[key]['cookie']

        cookie = self.next_cookie
        self.next_cookie += 1

        self.connection_table[key] = {
            'server_ip': server['ip'],
            'server_name': server['name'],
            'cookie': cookie,
            'removed_count': 0,
            'active': True
        }

        self.cookie_to_connection[cookie] = key

        self.active_connections[server['ip']] += 1

        self.logger.info(
            '[CONNECTION REGISTERED] %s:%s -> %s, active=%s',
            client_ip,
            client_port,
            server['ip'],
            self.active_connections[server['ip']]
        )

        return cookie

    # ==================================================
    # 8. CONNECTION RELEASE
    # ==================================================

    def release_connection(self, cookie):

        key = self.cookie_to_connection.get(cookie)

        if key is None:
            return

        connection = self.connection_table.get(key)

        if connection is None:
            return

        connection['removed_count'] += 1

        # Wait until both OpenFlow rules are removed.
        if connection['removed_count'] >= 2:

            if connection['active']:
                server_ip = connection['server_ip']

                self.active_connections[server_ip] = max(
                    0,
                    self.active_connections[server_ip] - 1
                )

                connection['active'] = False

                self.logger.info(
                    '[CONNECTION RELEASED] %s:%s via %s, active=%s',
                    key[0],
                    key[1],
                    server_ip,
                    self.active_connections[server_ip]
                )

            self.connection_table.pop(key, None)
            self.cookie_to_connection.pop(cookie, None)

    # ==================================================
    # 9. FLOW REMOVED HANDLER
    # ==================================================

    @set_ev_cls(
        ofp_event.EventOFPFlowRemoved,
        MAIN_DISPATCHER
    )
    def flow_removed_handler(self, ev):

        msg = ev.msg

        cookie = msg.cookie

        self.logger.info(
            '[FLOW REMOVED] cookie=%s reason=%s',
            cookie,
            msg.reason
        )

        self.release_connection(cookie)

    # ==================================================
    # 10. SEND ARP REPLY
    # ==================================================

    def send_arp_reply(
        self,
        datapath,
        in_port,
        src_ip,
        src_mac,
        dst_ip,
        dst_mac
    ):

        pkt = packet.Packet()

        pkt.add_protocol(
            ethernet.ethernet(
                dst=dst_mac,
                src=src_mac,
                ethertype=ether_types.ETH_TYPE_ARP
            )
        )

        pkt.add_protocol(
            arp.arp(
                hwtype=1,
                proto=ether_types.ETH_TYPE_IP,
                hlen=6,
                plen=4,
                opcode=arp.ARP_REPLY,
                src_mac=src_mac,
                src_ip=src_ip,
                dst_mac=dst_mac,
                dst_ip=dst_ip
            )
        )

        pkt.serialize()

        parser = datapath.ofproto_parser

        actions = [
            parser.OFPActionOutput(in_port)
        ]

        out = parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=datapath.ofproto.OFP_NO_BUFFER,
            in_port=datapath.ofproto.OFPP_CONTROLLER,
            actions=actions,
            data=pkt.data
        )

        datapath.send_msg(out)

        self.logger.info(
            '[PROXY ARP] %s is at %s',
            src_ip,
            src_mac
        )

    # ==================================================
    # 11. HANDLE ARP REQUESTS
    # ==================================================

    def handle_arp(self, datapath, in_port, arp_pkt):

        if arp_pkt.opcode != arp.ARP_REQUEST:
            return False

        # Client asks for VIP MAC
        if arp_pkt.dst_ip == self.VIP:

            client = self.CLIENTS.get(arp_pkt.src_ip)

            if client and in_port == client['port']:

                self.send_arp_reply(
                    datapath,
                    in_port,
                    self.VIP,
                    self.VIP_MAC,
                    arp_pkt.src_ip,
                    arp_pkt.src_mac
                )

                return True

        # Server asks for client MAC
        server = next(
            (
                s for s in self.SERVERS
                if s['ip'] == arp_pkt.src_ip
                and s['port'] == in_port
            ),
            None
        )

        if server:

            client = self.CLIENTS.get(arp_pkt.dst_ip)

            if client:

                self.send_arp_reply(
                    datapath,
                    in_port,
                    arp_pkt.dst_ip,
                    client['mac'],
                    server['ip'],
                    server['mac']
                )

                return True

        return False

    # ==================================================
    # 12. INSTALL FORWARD AND REVERSE FLOWS
    # ==================================================

    def install_connection_flows(
        self,
        datapath,
        client,
        server,
        client_ip,
        client_port,
        cookie
    ):

        parser = datapath.ofproto_parser

        install_start = time.perf_counter()

        # Forward: Client -> VIP -> Server

        forward_match = parser.OFPMatch(
            in_port=client['port'],
            eth_type=ether_types.ETH_TYPE_IP,
            ip_proto=6,
            ipv4_src=client_ip,
            ipv4_dst=self.VIP,
            tcp_src=client_port,
            tcp_dst=self.SERVICE_PORT
        )

        forward_actions = [
            parser.OFPActionSetField(
                eth_dst=server['mac']
            ),
            parser.OFPActionSetField(
                ipv4_dst=server['ip']
            ),
            parser.OFPActionOutput(
                server['port']
            )
        ]

        self.add_flow(
            datapath,
            100,
            forward_match,
            forward_actions,
            idle_timeout=self.FLOW_IDLE_TIMEOUT,
            cookie=cookie,
            send_flow_removed=True
        )

        # Reverse: Server -> VIP -> Client

        reverse_match = parser.OFPMatch(
            in_port=server['port'],
            eth_type=ether_types.ETH_TYPE_IP,
            ip_proto=6,
            ipv4_src=server['ip'],
            ipv4_dst=client_ip,
            tcp_src=self.SERVICE_PORT,
            tcp_dst=client_port
        )

        reverse_actions = [
            parser.OFPActionSetField(
                eth_src=self.VIP_MAC
            ),
            parser.OFPActionSetField(
                ipv4_src=self.VIP
            ),
            parser.OFPActionOutput(
                client['port']
            )
        ]

        self.add_flow(
            datapath,
            100,
            reverse_match,
            reverse_actions,
            idle_timeout=self.FLOW_IDLE_TIMEOUT,
            cookie=cookie,
            send_flow_removed=True
        )

        install_ms = (time.perf_counter() - install_start) * 1000

        self.metrics['flow_install_count'] += 1
        self.metrics['flow_install_total_ms'] += install_ms
        self.metrics['flow_install_max_ms'] = max(
            self.metrics['flow_install_max_ms'],
            install_ms
        )

        return forward_actions

    # ==================================================
    # 13. HANDLE NEW TCP CONNECTION
    # ==================================================

    def handle_vip_tcp(
        self,
        msg,
        in_port,
        ip_pkt,
        tcp_pkt
    ):

        datapath = msg.datapath
        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        client = self.CLIENTS.get(ip_pkt.src)

        if client is None:
            return

        if in_port != client['port']:
            return

        # Only process a new TCP SYN (SYN=1, ACK=0)
        is_new_syn = (
            (tcp_pkt.bits & tcp.TCP_SYN)
            and not (tcp_pkt.bits & tcp.TCP_ACK)
        )

        if not is_new_syn:
            return

        # Select a healthy server with the fewest active connections
        server = self.select_server()

        # No healthy backend: do not install forwarding flows
        if server is None:
            self.logger.warning(
                '[LOAD BALANCER] Dropping new connection: no healthy backend'
            )
            return

        # Register connection and increase counter
        cookie = self.register_connection(
            ip_pkt.src,
            tcp_pkt.src_port,
            server
        )

        self.metrics['new_connection_count'] += 1

        # Install forward and reverse flows
        self._remember_vip_session(ip_pkt.src, tcp_pkt.src_port, server)

        forward_actions = self.install_connection_flows(
            datapath,
            client,
            server,
            ip_pkt.src,
            tcp_pkt.src_port,
            cookie
        )

        # Barrier: bat switch xu ly xong FlowMod (nhat la flow CHIEU VE) truoc
        # khi day goi SYN dau tien. Thieu barrier, SYN-ACK dau tien co the toi
        # switch truoc khi flow chieu ve duoc cai -> roi xuong table-miss, di ra
        # voi IP that cua server (khong doi ve VIP) -> client bo, gui lai SYN
        # sau 1 s (RTO) -> MOI phien cham ~1 s (do 12/12 bang tcpdump).
        datapath.send_msg(parser.OFPBarrierRequest(datapath))

        # Forward first SYN packet
        packet_out = parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=ofproto.OFP_NO_BUFFER,
            in_port=in_port,
            actions=forward_actions,
            data=msg.data
        )

        datapath.send_msg(packet_out)

        self.logger.info(
            '[PACKET OUT] client=%s:%s server=%s:%s '
            'in_port=%s out_port=%s',
            ip_pkt.src,
            tcp_pkt.src_port,
            server['ip'],
            self.SERVICE_PORT,
            in_port,
            server['port']
        )

        self.logger.info(
            '[NEW CONNECTION] %s:%s -> %s:%s via %s',
            ip_pkt.src,
            tcp_pkt.src_port,
            self.VIP,
            self.SERVICE_PORT,
            server['ip']
        )

    # ==================================================
    # 14. BASIC L2 FORWARDING
    # ==================================================

    def handle_l2(self, msg, eth):

        datapath = msg.datapath
        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        dpid = datapath.id
        in_port = msg.match['in_port']

        self.mac_to_port.setdefault(dpid, {})

        self.mac_to_port[dpid][eth.src] = in_port

        out_port = self.mac_to_port[dpid].get(eth.dst)

        if out_port is None or out_port == in_port:
            out_port = ofproto.OFPP_FLOOD

        actions = [
            parser.OFPActionOutput(out_port)
        ]

        # [1.5] ICMP (probe ping, ping flood toi IP that cua server):
        # cai flow L2 de cac goi sau di thang trong switch, khong gui len
        # Controller -> tranh PacketIn storm khi flood. Chi ap dung cho ICMP,
        # luong TCP toi VIP van do handle_vip_tcp xu ly nhu cu.
        if out_port != ofproto.OFPP_FLOOD:
            ip_pkt = packet.Packet(msg.data).get_protocol(ipv4.ipv4)
            if ip_pkt is not None and ip_pkt.proto == 1:
                l2_match = parser.OFPMatch(
                    in_port=in_port,
                    eth_type=ether_types.ETH_TYPE_IP,
                    ip_proto=1,
                    eth_src=eth.src,
                    eth_dst=eth.dst
                )
                self.add_flow(
                    datapath,
                    10,
                    l2_match,
                    actions,
                    idle_timeout=self.ICMP_FLOW_IDLE_TIMEOUT
                )

        packet_out = parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=ofproto.OFP_NO_BUFFER,
            in_port=in_port,
            actions=actions,
            data=msg.data
        )

        datapath.send_msg(packet_out)

    # ==================================================
    # 15. SWITCH FEATURES
    # ==================================================

    @set_ev_cls(
        ofp_event.EventOFPSwitchFeatures,
        CONFIG_DISPATCHER
    )
    def switch_features_handler(self, ev):

        datapath = ev.msg.datapath
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        # Delete old flows
        datapath.send_msg(
            parser.OFPFlowMod(
                datapath=datapath,
                command=ofproto.OFPFC_DELETE,
                out_port=ofproto.OFPP_ANY,
                out_group=ofproto.OFPG_ANY,
                match=parser.OFPMatch()
            )
        )

        # Table-miss rule
        match = parser.OFPMatch()

        actions = [
            parser.OFPActionOutput(
                ofproto.OFPP_CONTROLLER,
                ofproto.OFPCML_NO_BUFFER
            )
        ]

        self.add_flow(
            datapath,
            0,
            match,
            actions,
            idle_timeout=0
        )

        self.logger.info(
            '[SWITCH CONNECTED] DPID=%s',
            datapath.id
        )

        self.logger.info(
            '[LOAD BALANCER READY] VIP=%s',
            self.VIP
        )

    # ==================================================
    # 16. PACKET IN HANDLER
    # ==================================================

    # ==================================================
    # REVERSE NAT CHO GOI DAU TIEN CUA PHIEN VIP
    # ==================================================
    # Do 12/12 (tcpdump): SYN-ACK DAU TIEN cua moi phien toi client voi IP
    # that cua server (khong doi ve VIP) -> client gui RST, cho 1 s roi gui lai
    # SYN -> moi phien cham ~1 s. Flow chieu ve da duoc gui (ca BarrierRequest),
    # nhung megaflow cu trong datapath OVS chua kip cap nhat nen goi dau van bi
    # day len Controller qua table-miss va di ra theo L2 (khong NAT).
    # Cach sua: Controller tu NAT cac goi chieu ve con lot len PacketIn cua
    # mot phien VIP vua tao (trong VIP_SESSION_TTL giay).

    VIP_SESSION_TTL = 10.0

    def _remember_vip_session(self, client_ip, client_port, server):
        sessions = getattr(self, '_vip_sessions', None)
        if sessions is None:
            sessions = self._vip_sessions = {}
        now = time.time()
        sessions[(client_ip, client_port)] = (dict(server), now)
        if len(sessions) > 2000:
            for key in [k for k, v in sessions.items()
                        if now - v[1] > self.VIP_SESSION_TTL]:
                del sessions[key]

    def _forward_nat_followup(self, msg, in_port, pkt, ip_pkt):
        """
        Goi CHIEU DI (client -> VIP) cua phien vua tao con lot len Controller
        (vd ACK dau tien, SYN gui lai) -> dua toi DUNG server da chon, thay vi
        bo (truoc day handle_vip_tcp bo moi goi khong phai SYN moi -> client
        mat ACK, server gui lai SYN-ACK sau 1 s). Do 12/12 bang tcpdump.
        """
        sessions = getattr(self, '_vip_sessions', None)
        if not sessions or ip_pkt.proto != 6:
            return False

        tcp_pkt = pkt.get_protocol(tcp.tcp)
        if tcp_pkt is None or tcp_pkt.dst_port != self.SERVICE_PORT:
            return False

        entry = sessions.get((ip_pkt.src, tcp_pkt.src_port))
        if entry is None or time.time() - entry[1] > self.VIP_SESSION_TTL:
            return False

        server = entry[0]
        datapath = msg.datapath
        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto
        actions = [
            parser.OFPActionSetField(eth_dst=server['mac']),
            parser.OFPActionSetField(ipv4_dst=server['ip']),
            parser.OFPActionOutput(server['port'])
        ]
        datapath.send_msg(parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=ofproto.OFP_NO_BUFFER,
            in_port=in_port,
            actions=actions,
            data=msg.data
        ))
        self.logger.info(
            '[FORWARD NAT] %s:%s -> %s:%s flags=%s (goi chieu di lot len Controller)',
            ip_pkt.src, tcp_pkt.src_port, server['ip'], self.SERVICE_PORT, tcp_pkt.bits
        )
        return True

    def _reverse_nat_first_packets(self, msg, in_port, pkt, ip_pkt):
        """True neu goi la chieu ve cua phien VIP vua tao va da duoc NAT + gui di."""
        sessions = getattr(self, '_vip_sessions', None)
        if not sessions or ip_pkt.proto != 6:
            return False

        tcp_pkt = pkt.get_protocol(tcp.tcp)
        if tcp_pkt is None or tcp_pkt.src_port != self.SERVICE_PORT:
            return False

        entry = sessions.get((ip_pkt.dst, tcp_pkt.dst_port))
        if entry is None or entry[0]['ip'] != ip_pkt.src:
            return False
        if time.time() - entry[1] > self.VIP_SESSION_TTL:
            return False

        client = self.CLIENTS.get(ip_pkt.dst)
        if client is None:
            return False

        datapath = msg.datapath
        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto
        actions = [
            parser.OFPActionSetField(eth_src=self.VIP_MAC),
            parser.OFPActionSetField(ipv4_src=self.VIP),
            parser.OFPActionOutput(client['port'])
        ]
        datapath.send_msg(parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=ofproto.OFP_NO_BUFFER,
            in_port=in_port,
            actions=actions,
            data=msg.data
        ))
        self.logger.info(
            '[REVERSE NAT] %s:%s -> %s:%s (goi chieu ve lot len Controller)',
            ip_pkt.src, tcp_pkt.src_port, ip_pkt.dst, tcp_pkt.dst_port
        )
        return True

    @set_ev_cls(
        ofp_event.EventOFPPacketIn,
        MAIN_DISPATCHER
    )
    def packet_in_handler(self, ev):

        self.metrics['packet_in_count'] += 1

        msg = ev.msg
        datapath = msg.datapath
        in_port = msg.match['in_port']

        pkt = packet.Packet(msg.data)

        eth = pkt.get_protocol(ethernet.ethernet)

        if eth is None:
            return

        # Ignore LLDP
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            return

        # Handle ARP
        arp_pkt = pkt.get_protocol(arp.arp)

        if arp_pkt:

            handled = self.handle_arp(
                datapath,
                in_port,
                arp_pkt
            )

            if handled:
                return

            self.handle_l2(msg, eth)
            return

        # Handle IPv4 TCP traffic to VIP
        ip_pkt = pkt.get_protocol(ipv4.ipv4)

        # Goi chieu ve cua phien VIP vua tao lot len Controller -> NAT ve VIP
        if ip_pkt is not None and self._reverse_nat_first_packets(
                msg, in_port, pkt, ip_pkt):
            return

        # Goi chieu di (ACK dau, SYN gui lai) cua phien VIP vua tao -> dung server
        if (ip_pkt is not None and ip_pkt.dst == self.VIP
                and self._forward_nat_followup(msg, in_port, pkt, ip_pkt)):
            return

        if ip_pkt and ip_pkt.dst == self.VIP:

            self.metrics['vip_packet_in_count'] += 1

            tcp_pkt = pkt.get_protocol(tcp.tcp)

            if tcp_pkt and tcp_pkt.dst_port == self.SERVICE_PORT:

                self.handle_vip_tcp(
                    msg,
                    in_port,
                    ip_pkt,
                    tcp_pkt
                )

                return

        # Other traffic uses basic L2 forwarding
        self.handle_l2(msg, eth)

    # ==================================================
    # 17. PERFORMANCE METRICS REPORT
    # ==================================================

    def metrics_report_loop(self):
        """Log cumulative controller performance metrics every 10 seconds."""
        while True:
            hub.sleep(10)

            metrics = self.metrics
            install_count = metrics['flow_install_count']
            avg_latency = (
                metrics['flow_install_total_ms'] / install_count
                if install_count > 0 else 0.0
            )

            self.logger.info(
                '[METRICS] PacketIn=%d | VIP_PacketIn=%d | '
                'FlowMod=%d | NewConnections=%d | '
                'FlowInstallCount=%d | FlowInstallAvg=%.3f ms | '
                'FlowInstallMax=%.3f ms',
                metrics['packet_in_count'],
                metrics['vip_packet_in_count'],
                metrics['flow_mod_count'],
                metrics['new_connection_count'],
                install_count,
                avg_latency,
                metrics['flow_install_max_ms']
            )
