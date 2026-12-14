/* Single-threaded in-memory IGMP lifecycle tests. */
#ifndef IGMP_TEST_LWIPOPTS_H
#define IGMP_TEST_LWIPOPTS_H

#define NO_SYS 1
#define SYS_LIGHTWEIGHT_PROT 0
#define LWIP_NETCONN 0
#define LWIP_SOCKET 0
#define LWIP_IGMP 1
#define LWIP_ARP 0
#define LWIP_TCP 0
#define LWIP_ICMP 0
#define LWIP_STATS 0
#define LWIP_TIMERS 0
#define IP_REASSEMBLY 0
#define IP_FRAG 0

#endif
