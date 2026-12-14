/* Use the platform-independent integer definitions from lwip/arch.h. */
#ifndef IGMP_TEST_ARCH_CC_H
#define IGMP_TEST_ARCH_CC_H

#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
#define BYTE_ORDER BIG_ENDIAN
#endif

#endif
