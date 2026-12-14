/* RFC 2236 section 6: initial all-systems membership on each interface.
 * No device, socket, packet input, output callback or timer is used. */
#include <stdio.h>
#include "lwip/mem.h"
#include "lwip/memp.h"
#include "igmp.c"

static void
report(const char *name, struct netif *iface, int started,
       const ip4_addr_t *all_systems)
{
    const struct igmp_group *group =
        started ? igmp_lookfor_group(iface, all_systems) : NULL;
    int idle = group != NULL && group->group_state == IGMP_GROUP_IDLE_MEMBER;
    int stopped = started && igmp_stop(iface) == ERR_OK;

    printf("\"%s\":{\"started\":%d,\"idle_member\":%d,"
           "\"stopped\":%d,\"cleared\":%d}",
           name, started, idle, stopped, stopped && netif_igmp_data(iface) == NULL);
}

int
main(void)
{
    struct netif first = {0}, second = {0};
    ip4_addr_t all_systems;

    mem_init();
    memp_init();
    igmp_init();
    IP4_ADDR(&all_systems, 224, 0, 0, 1);
    first.flags = second.flags = NETIF_FLAG_IGMP;
    int first_started = igmp_start(&first) == ERR_OK;
    int second_started = igmp_start(&second) == ERR_OK;

    putchar('{');
    report("interface_a", &first, first_started, &all_systems);
    putchar(',');
    report("interface_b", &second, second_started, &all_systems);
    puts("}");
    return 0;
}
