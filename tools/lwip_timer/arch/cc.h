/* lwIP supplies the C99 integer types and format strings in lwip/arch.h. */
#ifndef TIMER_ARCH_CC_H
#define TIMER_ARCH_CC_H

#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
#define BYTE_ORDER BIG_ENDIAN
#endif

#endif
