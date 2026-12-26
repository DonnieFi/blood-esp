# `blood_net` — Pure-Blood Zero-Heap Embedded TCP/IP Stack

A 100% pure-Blood, zero-`unsafe`, zero-heap-allocation Ethernet + IPv4 + TCP/UDP/DHCP
networking stack designed for bare-metal microcontrollers (ESP32-C6 HP SRAM) and
deterministic host testing.

## Implemented Protocols

| Module | Protocol / Component |
|---|---|
| `types.blood` | `MacAddr`, `Ipv4Addr`, `NetStats`, big-endian byte helpers with BIR-proven bounds elimination, and the `FrameDev` effect service (`poll_rx`, `send_tx`, `now_ms`). |
| `checksum.blood` | RFC 1071 ones'-complement IPv4 / ICMP / UDP / TCP checksums. |
| `eth_arp.blood` | Ethernet II frame parser/builder, 16-entry LRU ARP table, ARP request/reply, Gratuitous ARP. |
| `icmp.blood` | ICMP Echo Request / Echo Reply (`ping`). |
| `udp.blood` | UDP parser/builder and bounded RX/TX datagram queues (`UDP_MAX_PAYLOAD = 512`). |
| `dhcp.blood` | DHCPv4 Server (16-client SoftAP lease pool `.2..17`) and DHCPv4 Client (STA mode `DISCOVER -> OFFER -> REQUEST -> ACK` + lease renewal). |
| `tcp.blood` | 4-slot RFC 793 TCP server (`Listen`, `SynReceived`, `Established`, `FinWait1/2`, `CloseWait`, `LastAck`, `TimeWait`) with 2 KB RX / 8 KB TX rings per slot, sliding-window TX flush, retransmission timers, and stateless RST. |
| `stack.blood` | Unified `NetStack` struct (~78 KB static memory, 0 heap allocations) combining all layers behind a single `NetStack.poll()` loop. |
| `net_tests.blood` | Comprehensive host test suite running over a deterministic in-memory `FrameDev` loopback layer. |

## Hardware Abstraction via Blood Effects

`blood_net` performs no direct hardware I/O or FFI calls. Instead, it depends on the
`blood_net.FrameDev` service:

- **On ESP32-C6**: provide a `FrameDev` layer backed by `compiler/wifi_rt/` raw 802.3
  frames (`wifi_rt_poll_rx`, `wifi_rt_send_tx`, `wifi_rt_now_ms`).
- **On Linux host**: provide an in-memory loopback `FrameDev` layer for fast,
  deterministic unit & protocol integration tests.

## Verification

```sh
cd net/blood_net
blood check
blood lint
blood test
```
