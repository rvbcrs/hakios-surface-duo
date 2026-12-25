#include <PiPei.h>
#include <Library/BaseLib.h>
#include <Library/CacheMaintenanceLib.h>
#include <Library/IoLib.h>
#include <Library/PlatformHwioLib.h>
#include <Library/TimerLib.h>
#include "EarlyDisplay.h"
#include "Font.h"

VOID Duo1VendorPlatformInitialize(VOID);

STATIC VOID DrawEarlyLine(UINT64 Fb, UINT32 Stride, UINTN Row, CONST CHAR8 *Text) {
  UINTN Col, X, Y;
  for (Col = 0; Text[Col] && Col < 27; Col++) {
    CHAR8 C = Text[Col];
    INTN Glyph = C >= '0' && C <= '9' ? C - '0' : C >= 'A' && C <= 'Z' ? C - 'A' + 10 : -1;
    for (Y = 0; Y < 56; Y++) for (X = 0; X < 48; X++) {
      volatile UINT32 *Pixel = (VOID *)(UINTN)(Fb + (32 + Row * 72 + Y) * Stride + (24 + Col * 48 + X) * 4);
      *Pixel = Glyph >= 0 && X < 40 && (glyphs[Glyph][X / 8] & (1U << (Y / 8))) ? 0xffffffff : 0xff101010;
    }
  }
}

VOID PlatformInitialize(VOID) {
  ARM_MEMORY_REGION_DESCRIPTOR_EX Reserved;
  UINTN Panel;
  BOOLEAN Shown = FALSE;
  if (!EFI_ERROR(GetPlatformDisplayFrameBuffer(&Reserved))) {
    // WOA Duo 1: left VIG0/LM0/CTL0/INTF1, right VIG2/LM2/CTL1/INTF2.
    for (Panel = 0; Panel < 2; Panel++) {
      UINTN Pipe = 0x0ae05000 + Panel * 0x4000;
      UINTN Ctl = 0x0ae02000 + Panel * 0x200;
      UINTN Intf = 0x0ae6b800 + Panel * 0x800;
      UINT64 Fb;
      UINT32 Stride, AutoRefresh;
      if ((MmioRead32(0x0ae94004 + Panel * 0x2000) & 5) != 5 ||
          MmioRead32(Ctl + 0xf4) != (1U << (Panel + 1)) ||
          !(MmioRead32(Ctl + 0x14) & BIT17) ||
          !(MmioRead32(Ctl + Panel * 8) & (7U << (Panel * 6)))) continue;
      Fb = MmioRead32(Pipe + 0x14);
      Stride = MmioRead32(Pipe + 0x24) & 0xffff;
      if (!ValidEarlyFramebuffer(Reserved.Address, Reserved.Length, Fb, Stride,
                                 MmioRead32(Pipe + 0x30), MmioRead32(Pipe))) continue;
      AutoRefresh = MmioRead32(Intf + 0x2b4);
      DrawEarlyLine(Fb, Stride, 0, "UEFI EARLY ENTRY");
      DrawEarlyLine(Fb, Stride, 1, "BEFORE DISPLAY INIT");
      WriteBackDataCacheRange((VOID *)(UINTN)(Fb + 32 * Stride), 128 * Stride);
      MemoryFence();
      // A manual frame request is only valid when autorefresh is off.
      if (!(AutoRefresh & BIT31)) MmioWrite32(Ctl + 0x1c, 1);
      Shown = TRUE;
    }
  }
  if (Shown) MicroSecondDelay(6000000);
  Duo1VendorPlatformInitialize();
}
