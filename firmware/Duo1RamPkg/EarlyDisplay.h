#ifndef IOSDUO_EARLY_DISPLAY_H
#define IOSDUO_EARLY_DISPLAY_H
#include <Base.h>

STATIC BOOLEAN ValidEarlyFramebuffer(UINT64 Base, UINT64 Size, UINT64 Fb,
                                    UINT32 Stride, UINT32 Format, UINT32 Dimensions) {
  // Only the Duo 1 display carveout and an existing full-size linear RGB pipe.
  if (Base != 0x80600000 || Size != 0x02400000 || Fb < Base || Fb >= Base + Size)
    return FALSE;
  if (Dimensions != ((1800U << 16) | 1350U) || (Format & ~0x100U) != 0x236ffU)
    return FALSE;
  return !(Fb & 3) && !(Stride & 3) && Stride >= 1350 * 4 && Stride <= 8192 &&
         (UINT64)Stride * 1800 <= Base + Size - Fb;
}
#endif
