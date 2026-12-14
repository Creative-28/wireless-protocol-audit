/* Run the shipped DHCP ACK timer code in-process, with decoded options only. */
#include <stdio.h>

/* Include the selected source so its static handler has internal linkage here. */
#include "dhcp.c"

static struct dhcp
measure(u32_t lease, u32_t t1, u32_t t2)
{
    struct netif iface = {0};
    struct dhcp_msg ack = {0};
    struct dhcp client;

    dhcp_set_struct(&iface, &client);
    dhcp_clear_all_options(&client);
    dhcp_got_option(&client, DHCP_OPTION_IDX_LEASE_TIME);
    dhcp_set_option_value(&client, DHCP_OPTION_IDX_LEASE_TIME, lease);
    if (t1 != 0 && t2 != 0) {
        dhcp_got_option(&client, DHCP_OPTION_IDX_T1);
        dhcp_set_option_value(&client, DHCP_OPTION_IDX_T1, t1);
        dhcp_got_option(&client, DHCP_OPTION_IDX_T2);
        dhcp_set_option_value(&client, DHCP_OPTION_IDX_T2, t2);
    }
    dhcp_handle_ack(&iface, &ack);
    return client;
}

static void
report(unsigned int hours, u32_t t1, u32_t t2)
{
    const u32_t lease = hours * 3600U;
    const struct dhcp defaults = measure(lease, 0, 0);
    const struct dhcp supplied = measure(lease, t1, t2);

    printf("\"%uh\":{\"default_t1\":%" U32_F ",\"default_t2\":%" U32_F
           ",\"lease\":%" U32_F ",\"explicit_t1\":%" U32_F
           ",\"explicit_t2\":%" U32_F "}",
           hours, defaults.offered_t1_renew, defaults.offered_t2_rebind,
           defaults.offered_t0_lease, supplied.offered_t1_renew,
           supplied.offered_t2_rebind);
}

int
main(void)
{
    putchar('{');
    report(1, 1200, 2700);
    putchar(',');
    report(8, 10800, 21600);
    putchar(',');
    report(24, 36000, 64800);
    puts("}");
    return 0;
}
