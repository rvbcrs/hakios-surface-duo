// SPDX-License-Identifier: MIT
// Duo 1 pre-stage for HackiOS UEFI (OpenDuet): the vendor DisplayDxe lights the panel and leaves its
// autorefresh running, which the stock ABL does not, then OpenDuet starts as ABL would start it -- unchanged,
// only its screen pointed at this firmware's framebuffer. Its image is the boot image's RAM disk; the device
// tree is ABL's. RamPayloadSec reserved both before DXE.
// A full payload too big for that RAM disk's place comes LZMA-packed behind it and is unpacked here (UnpackPayload).
#include <Uefi.h>
#include <Protocol/Bds.h>
#include <Protocol/GraphicsOutput.h>
#include <Library/ArmLib.h>
#include <Library/ArmSmcLib.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/CacheMaintenanceLib.h>
#include <Library/HobLib.h>
#include <Library/IoLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/PrintLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include "Font.h"
#include "RamPayload.h"
#include "DuetHandoff.h"
#include "RamPayloadLzma.h"
#include "Splash/Splash.h"  // OpenDuet's own, patched (tools/openduet.py): the same logo in the same place

VOID DuetEnter(UINT64 Entry, UINT64 Fdt);

// ABL puts OpenDuet here; in the WOA map it is "RAM Partition", below the framebuffer at 0x80600000.
#define DUET_BASE 0x80000000ULL

// Straight into the framebuffer, not through Blt: the same text must still be drawn after ExitBootServices,
// where the panel's autorefresh keeps scanning this memory.
STATIC UINT32 *mFb;
STATIC UINTN mStride, mHeight;

STATIC VOID DrawText(EFI_GRAPHICS_OUTPUT_PROTOCOL *Gop, UINTN Row, CONST CHAR8 *Text) {
  UINTN Col, X, Y, Top = 32 + Row * 72;
  (VOID)Gop;
  if (mFb == NULL || Top + 72 > mHeight) return;
  for (Y = Top; Y < Top + 64; Y++) SetMem32(mFb + Y * mStride + 24, 27 * 48 * 4, 0x00081018);
  for (Col = 0; Text[Col] && Col < 27; Col++) {
    CHAR8 C = Text[Col];
    INTN Glyph = C >= '0' && C <= '9' ? C - '0' : C >= 'A' && C <= 'Z' ? C - 'A' + 10 : -1;
    if (Glyph < 0) continue;
    for (X = 0; X < 5; X++) for (Y = 0; Y < 7; Y++) {
      if (glyphs[Glyph][X] & (1U << Y))
        for (UINTN Dy = 0; Dy < 8; Dy++)
          SetMem32(mFb + (Top + Y * 8 + Dy) * mStride + 24 + Col * 48 + X * 8, 8 * 4, 0x00FFFFFF);
    }
  }
  WriteBackDataCacheRange(mFb + Top * mStride, 64 * mStride * 4);
}

// What the pre-stage finds is kept, not shown: the screen has the logo. ShowLines draws it over the logo where the start
// stops, or goes on with less than it should have.
#define LINES 15
STATIC CHAR8 mLines[LINES][28];

STATIC VOID Say(UINTN Row, CONST CHAR8 *Text) {
  UINTN Col = 0;
  if (Row >= LINES) return;
  for (; Text[Col] && Col < sizeof(mLines[0]) - 1; Col++) mLines[Row][Col] = Text[Col];
  mLines[Row][Col] = 0;
}

STATIC VOID ShowLines(VOID) {
  for (UINTN Row = 0; Row < LINES; Row++) if (mLines[Row][0]) DrawText(NULL, Row, mLines[Row]);
}

// ABL leaves UFS's DMA stream (0x300) routed through an SMMU context bank with translation off; this
// firmware's HALIOMMUDxe starts the APPS SMMU anew without that route, and the SMMU faults a stream no SMR
// matches (CR0.USFCFG). OpenDuet reads UFS as ABL left it, and its first UFS command reset the phone.
// So the route is put back as ABL has it, after ExitBootServices, as OpenDuet routes USB's stream itself.
#define SMMU 0x15000000ULL
#define SMMU_MAPPED 0xD0000ULL  // this firmware's mapping of it
#define UFS_STREAM 0x300
STATIC BOOLEAN RouteUfs(UINTN Row) {
  STATIC UINT32 Smr[256], S2cr[256];
  CHAR8 Line[40];
  UINT32 Id0 = MmioRead32(SMMU + 0x20), Id1 = MmioRead32(SMMU + 0x24), Streams = Id0 & 0xFF, N = 0, Bank = 0;
  UINT64 Shift = (Id1 >> 31) ? 16 : 12, Pages = 2ULL << ((Id1 >> 28) & 7);
  CONST CHAR8 *Result = "UFS ROUTE ADDED";
  BOOLEAN Routed = TRUE;
  for (UINT32 I = 0; I < Streams; I++) {
    Smr[I] = MmioRead32(SMMU + 0x800 + 4 * I);
    S2cr[I] = MmioRead32(SMMU + 0xC00 + 4 * I);
  }
  INTN Plan = duet_smmu_plan(Smr, S2cr, Streams, Id1 & 0xFF, UFS_STREAM, &N, &Bank);
  if (MmioRead32(SMMU) & 1) {
    Result = "SMMU OFF";
  } else if (Plan == DUET_SMMU_PRESENT) {
    Result = "UFS ROUTE PRESENT";
  } else if (Plan != DUET_SMMU_ADD || ((Pages + Bank + 1) << Shift) > SMMU_MAPPED) {
    Result = "UFS ROUTE NO ROOM";
    Routed = FALSE;
  } else {
    MmioWrite32(SMMU + ((Pages + Bank) << Shift), 0);                 // SCTLR: translation off
    MmioWrite32(SMMU + (1ULL << Shift) + 4 * Bank, 1U << 16);         // CBAR: stage 1, stage 2 bypassed
    MmioWrite32(SMMU + (1ULL << Shift) + 0x800 + 4 * Bank, 1);        // CBA2R: VA64, as ABL's
    MmioWrite32(SMMU + 0xC00 + 4 * N, Bank);
    MmioWrite32(SMMU + 0x800 + 4 * N, (1U << 31) | UFS_STREAM);
    ArmDataSynchronizationBarrier();
  }
  Say(Row, Result);
  AsciiSPrint(Line, sizeof(Line), "SMR %02X %08X %08X", N, MmioRead32(SMMU + 0x800 + 4 * N),
              MmioRead32(SMMU + 0xC00 + 4 * N));
  Say(Row + 1, Line);
  return Routed;
}

STATIC UINT64 Ticks(VOID) {
  UINT64 V;
  __asm__ volatile("isb; mrs %0, cntvct_el0" : "=r"(V));
  return V;
}

STATIC UINT64 TickRate(VOID) {
  UINT64 V;
  __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(V));
  return V;
}

// The right panel. The vendor DisplayDxe sets both panels' modes, the same buffer on each, but programs only
// the left path's compressor: CTL_1 names DSC_2 (dsc-active 4) and DSC_2 is left all zeros, so what INTF_2
// sends the panel cannot be decoded and it stays dark. The panels are alike, so DSC_2 gets DSC_0's registers;
// then CTL_1 is flushed and, if no frame leaves yet, one is started with autorefresh off for its duration.
// Register sequence of doctor69/epsilonOS (EpsilonDisplayStubs.cpp epsilonRightDsc, BSD-2-Clause-Patent),
// which lit this Duo's right panel from the kernel; here it runs before OpenDuet, which knows one panel.
#define MDSS 0x0AE00000ULL
#define MDSS_CTL_1 (MDSS + 0x2200)
#define MDSS_INTF_2 (MDSS + 0x6C000)
#define MDSS_DSC_0 (MDSS + 0x81000)
#define MDSS_DSC_2 (MDSS + 0x81800)
#define MDSS_DSC_CTL_2 (MDSS + 0x82808)
#define DSI_1_INT_CTRL 0x0AE96110ULL
STATIC BOOLEAN RightPanelRefreshes(VOID) {
  // Bit 8: a frame from the display engine went out, cleared by writing it; the odd bits are interrupt masks.
  MmioWrite32(DSI_1_INT_CTRL, (MmioRead32(DSI_1_INT_CTRL) & 0xAAAAAAAA) | (1U << 8));
  gBS->Stall(100000);  // six frames
  return (MmioRead32(DSI_1_INT_CTRL) & (1U << 8)) != 0;
}

STATIC CONST CHAR8 *LightRightPanel(VOID) {
  UINT32 Offset, Refresh;
  if (MmioRead32(MDSS_CTL_1 + 0xE8) != 4 || MmioRead32(MDSS_DSC_0 + 8) == 0) return "RIGHT PANEL NOT AS SURVEYED";
  if (RightPanelRefreshes()) return "RIGHT PANEL ALREADY ON";
  for (Offset = 0; Offset <= 0x124; Offset += 4) MmioWrite32(MDSS_DSC_2 + Offset, MmioRead32(MDSS_DSC_0 + Offset));
  if ((MmioRead32(MDSS_DSC_CTL_2) & 0xF) == 0xF) MmioWrite32(MDSS_DSC_CTL_2, 2);  // its pingpong: PP_2
  MmioWrite32(MDSS_CTL_1 + 0x104, MmioRead32(MDSS_CTL_1 + 0x104) | (1U << 2));    // DSC flush: DSC_2
  MmioWrite32(MDSS_CTL_1 + 0x18, (1U << 22) | (1U << 17));                        // flush: DSC, CTL
  if (RightPanelRefreshes()) return "RIGHT PANEL ON";
  Refresh = MmioRead32(MDSS_INTF_2 + 0x2B4);
  MmioWrite32(MDSS_INTF_2 + 0x2B4, 0);
  gBS->Stall(20000);
  MmioWrite32(MDSS_CTL_1 + 0x1C, 1);  // start one frame
  gBS->Stall(40000);
  MmioWrite32(MDSS_INTF_2 + 0x2B4, Refresh);
  return RightPanelRefreshes() ? "RIGHT PANEL ON AFTER START" : "RIGHT PANEL NO FRAMES";
}

// Both panels as one display. The vendor DisplayDxe has each panel's pipe read the same 1350x1800 buffer at the
// start of the WOA map's "Display Reserved" (0x80600000, 36 MB): VIG_0 into LM_0 for the left panel, VIG_2 into
// LM_2 for the right (CTL_0's and CTL_1's layer registers, read on the phone 19.12). Here both read one buffer
// as wide as the two panels (HINGE_W: and what is hidden between them), the right pipe from PANEL_W + HINGE_W on. The buffer is
// ordinary RAM, as v44's was: the reserve past the vendor's 9.7 MB is not ours, a write there lost the phone (19.12,
// physical: it stopped at the first write past the GOP's FrameBufferSize). This is the
// transaction of our v44 kernel (firmware/xnu/Duo1SpanDpu.inc in ba9dd23), which showed one picture across this
// phone's panels: both interfaces' autorefresh off, 20 ms, the pipes' address, crop and stride, each pipe
// flushed and one frame started, 40 ms, autorefresh back on. (Pipes set and flushed with autorefresh running,
// and the right pipe's address moved to mid-line instead of its crop, the phone went black and away, 19.12.)
#define MDSS_CTL_0 (MDSS + 0x2000)
#define MDSS_VIG_0 (MDSS + 0x5000)
#define MDSS_VIG_2 (MDSS + 0x9000)
#define MDSS_INTF_1 (MDSS + 0x6B800)
#define INTF_AUTOREFRESH 0x2B4
#define SSPP_SRC_SIZE 0x00
#define SSPP_SRC_XY 0x08
#define SSPP_SRC0_ADDR 0x14
#define SSPP_SRC_YSTRIDE0 0x24
#define DISPLAY_RESERVED 0x80600000ULL
// Above OpenDuet's payload (0xF0000000, 64 MB) and below the loader's low DMA area (0xF7BF0000, from what is free
// below 4 GB): free in the loader's memory map with the mirror (19.12). OpenDuet keeps its screen out of RAM.
#define SPAN_BUFFER 0xF4000000ULL
#define PANEL_W 1350
// The panels are 84 of their pixels apart (Duo1SpanGeometry.h), and none of the buffer is hidden there: iOS's two
// pages leave 88 pixels between the status bar's time and the right page, and with 84 of them behind the hinge
// either the time or the right page's first column was cut (20.12). The right panel goes on where the left ends.
#define HINGE_W 0
#define SPAN_W (2 * PANEL_W + HINGE_W)      // 2700: what the buffer's lines show
#define SPAN_STRIDE 2816                    // pixels a line: 11264 bytes, a multiple of 256 as v44's
// iOS's picture on the two panels: the iPhone Duo's unfolded screen (951 x 669 points) as large as fitted 2784x1800, the panels with the hinge
#define SPAN_SHOWN_W 2556
#define SPAN_SHOWN_H 1800
// Not centred (x 72): the seam between the panels is at 1350 - x of the picture. At 144 that is 1206, in the gap
// between the unfolded screen's two pages: the status bar's time ends at 1158, the right page's names begin at 1246.
// The picture ends where the right panel does. A multiple of 4 pixels, 16 bytes, as duet_window's.
#define SPAN_SHOWN_X 144

STATIC BOOLEAN PipeReads(UINT64 Pipe, UINT64 Fb, UINT32 Width, UINT32 Height, UINT32 Stride) {
  return MmioRead32(Pipe + SSPP_SRC_SIZE) == ((Height << 16) | Width) && MmioRead32(Pipe + SSPP_SRC_XY) == 0 &&
         MmioRead32(Pipe + SSPP_SRC0_ADDR) == Fb && MmioRead32(Pipe + SSPP_SRC_YSTRIDE0) == Stride * 4;
}

STATIC BOOLEAN CanSpan(UINT64 Fb, UINT32 Width, UINT32 Height, UINT32 Stride) {
  return Fb == DISPLAY_RESERVED && Width == PANEL_W && Stride == Width &&
         MmioRead32(MDSS_INTF_1 + INTF_AUTOREFRESH) == 0x80000001 &&
         MmioRead32(MDSS_INTF_2 + INTF_AUTOREFRESH) == 0x80000001 &&
         PipeReads(MDSS_VIG_0, Fb, Width, Height, Stride) && PipeReads(MDSS_VIG_2, Fb, Width, Height, Stride);
}

STATIC VOID Wait(UINT64 Microseconds) {
  UINT64 From = Ticks(), Rate = TickRate();
  while (Ticks() - From < Rate * Microseconds / 1000000) {}
}

// The pipes from the mirror to the span. FB: the buffer, as before. No boot service.
STATIC VOID Span(UINT64 Fb) {
  UINT32 Refresh1 = MmioRead32(MDSS_INTF_1 + INTF_AUTOREFRESH), Refresh2 = MmioRead32(MDSS_INTF_2 + INTF_AUTOREFRESH);
  MmioWrite32(MDSS_INTF_1 + INTF_AUTOREFRESH, 0);
  MmioWrite32(MDSS_INTF_2 + INTF_AUTOREFRESH, 0);
  Wait(20000);
  MmioWrite32(MDSS_VIG_0 + SSPP_SRC0_ADDR, (UINT32)Fb);
  MmioWrite32(MDSS_VIG_0 + SSPP_SRC_XY, 0);
  MmioWrite32(MDSS_VIG_0 + SSPP_SRC_YSTRIDE0, SPAN_STRIDE * 4);
  MmioWrite32(MDSS_VIG_2 + SSPP_SRC0_ADDR, (UINT32)Fb);
  MmioWrite32(MDSS_VIG_2 + SSPP_SRC_XY, PANEL_W + HINGE_W);
  MmioWrite32(MDSS_VIG_2 + SSPP_SRC_YSTRIDE0, SPAN_STRIDE * 4);
  MmioWrite32(MDSS_CTL_0 + 0x18, 1U << 0);  // flush: VIG_0
  MmioWrite32(MDSS_CTL_1 + 0x18, 1U << 2);  // flush: VIG_2
  MmioWrite32(MDSS_CTL_0 + 0x1C, 1);        // start one frame
  MmioWrite32(MDSS_CTL_1 + 0x1C, 1);
  Wait(40000);
  MmioWrite32(MDSS_INTF_1 + INTF_AUTOREFRESH, Refresh1);
  MmioWrite32(MDSS_INTF_2 + INTF_AUTOREFRESH, Refresh2);
}

STATIC EFI_GRAPHICS_OUTPUT_PROTOCOL *LightPanel(VOID) {
  EFI_HANDLE *Handles = NULL;
  UINTN Count = 0, Index;
  EFI_GRAPHICS_OUTPUT_PROTOCOL *Gop, *Found = NULL;
  EFI_GRAPHICS_OUTPUT_BLT_PIXEL Background = {0, 0, 0, 0};
  if (!EFI_ERROR(gBS->LocateHandleBuffer(AllHandles, NULL, NULL, &Count, &Handles))) {
    for (Index = 0; Index < Count; Index++) gBS->ConnectController(Handles[Index], NULL, NULL, TRUE);
    FreePool(Handles);
  }
  Handles = NULL;
  if (EFI_ERROR(gBS->LocateHandleBuffer(ByProtocol, &gEfiGraphicsOutputProtocolGuid, NULL, &Count, &Handles)))
    return NULL;
  for (Index = 0; Index < Count && Found == NULL; Index++) {
    if (EFI_ERROR(gBS->HandleProtocol(Handles[Index], &gEfiGraphicsOutputProtocolGuid, (VOID **)&Gop))) continue;
    // This BDS replaces GraphicsConsole, which normally sets the mode: without it the vendor GOP has no framebuffer.
    if (!Gop->Mode || !Gop->Mode->MaxMode || EFI_ERROR(Gop->SetMode(Gop, 0)) || !Gop->Mode->Info) continue;
    if (Gop->Mode->Info->HorizontalResolution < 1320 || Gop->Mode->Info->VerticalResolution < 600) continue;
    if (EFI_ERROR(Gop->Blt(Gop, &Background, EfiBltVideoFill, 0, 0, 0, 0, Gop->Mode->Info->HorizontalResolution,
                           Gop->Mode->Info->VerticalResolution, 0))) continue;
    Found = Gop;
    mFb = (UINT32 *)(UINTN)Gop->Mode->FrameBufferBase;
    mStride = Gop->Mode->Info->PixelsPerScanLine;
    mHeight = Gop->Mode->Info->VerticalResolution;
  }
  FreePool(Handles);
  return Found;
}

STATIC EFI_STATUS Exit(EFI_HANDLE Image) {
  UINTN Capacity = 0, Size, Key, DescriptorSize;
  UINT32 Version;
  EFI_MEMORY_DESCRIPTOR *Map = NULL;
  EFI_STATUS Status = EFI_NOT_READY;
  for (UINTN Try = 0; Try < 4; Try++) {
    Size = Capacity;
    Status = gBS->GetMemoryMap(&Size, Map, &Key, &DescriptorSize, &Version);
    if (Status == EFI_BUFFER_TOO_SMALL) {
      if (Map) FreePool(Map);
      Capacity = Size + 4 * EFI_PAGE_SIZE;
      Map = AllocatePool(Capacity);
      if (Map == NULL) return EFI_OUT_OF_RESOURCES;
      Size = Capacity;
      Status = gBS->GetMemoryMap(&Size, Map, &Key, &DescriptorSize, &Version);
    }
    if (EFI_ERROR(Status)) return Status;
    // No pool call between the map and the exit: either would change the key.
    Status = gBS->ExitBootServices(Image, Key);
    if (!EFI_ERROR(Status)) return Status;
  }
  return Status;
}

STATIC EFI_HANDLE mImage;

// The full payload packed behind OpenDuet (duet_packed_at): unpacked where OpenDuet keeps a payload, checked, and
// /chosen's RAM disk pointed at it, for OpenDuet to take as an LK phone's. On any failure nothing is changed and
// OpenDuet starts with its small payload: the loader alone, which answers adb as before, so the phone stays reachable
// over USB instead of resetting into Android's recovery.
STATIC BOOLEAN UnpackPayload(UINT8 *Image, CONST UINT8 *Packed, UINTN PackedSize, CONST RP_HANDOFF *Handoff) {
  RP_LZMA Info;
  EFI_PHYSICAL_ADDRESS To = duet_payload_base(Image);
  if (!rp_lzma_info(Packed, PackedSize, &Info) || Info.raw_size > duet_payload_max(Image) ||
      CalculateCrc32((VOID *)(Packed + RP_LZMA_HEADER_SIZE), Info.compressed_size) != Info.compressed_crc ||
      EFI_ERROR(gBS->AllocatePages(AllocateAddress, EfiLoaderData, EFI_SIZE_TO_PAGES(Info.raw_size), &To)))
    return FALSE;
  UINT8 *Out = (UINT8 *)(UINTN)To;
  VOID *Scratch = AllocatePool(RP_LZMA_SCRATCH_SIZE);
  RP_HANDOFF Ramdisk = {Handoff->fdt, {To, Info.raw_size}};
  BOOLEAN Done = Scratch && rp_lzma_decode(Packed, PackedSize, Out, Info.raw_size, Scratch, RP_LZMA_SCRATCH_SIZE) &&
                 CalculateCrc32(Out, Info.raw_size) == Info.raw_crc &&
                 duet_le(Out, 4) == 0x50554e58u && 8 + duet_le(Out + 4, 4) <= Info.raw_size &&  // "XNUP"
                 rp_patch_relocated_fdt((VOID *)(UINTN)Handoff->fdt.base, Handoff->fdt.size, &Ramdisk);
  if (Scratch) FreePool(Scratch);
  if (!Done) {
    gBS->FreePages(To, EFI_SIZE_TO_PAGES(Info.raw_size));
    return FALSE;
  }
  duet_take_ramdisk(Image);
  // OpenDuet reads both with its MMU off.
  WriteBackDataCacheRange(Out, Info.raw_size);
  WriteBackDataCacheRange((VOID *)(UINTN)Handoff->fdt.base, Handoff->fdt.size);
  return TRUE;
}

STATIC VOID EFIAPI DuetBoot(IN EFI_BDS_ARCH_PROTOCOL *This) {
  EFI_GUID PayloadGuid = DUO1_RAM_PAYLOAD_GUID, ReportGuid = DUO1_RAM_REPORT_GUID;
  EFI_GRAPHICS_OUTPUT_PROTOCOL *Gop = LightPanel();
  EFI_HOB_GUID_TYPE *Hob;
  RP_HANDOFF Handoff;
  DUET_IMAGE Info;
  EFI_PHYSICAL_ADDRESS Base = DUET_BASE;
  EFI_STATUS Status = EFI_NOT_FOUND;
  CONST CHAR8 *FailedAt = "NO RAM PAYLOAD";
  CHAR8 Line[80];
  ARM_SMC_ARGS Reset;
  (VOID)This;
  Say(0, "IOSDUO DUET PRESTAGE");
  if (Gop) Say(11, LightRightPanel());
  if (Gop) {
    AsciiSPrint(Line, sizeof(Line), "FB %LX", Gop->Mode->FrameBufferBase);
    Say(1, Line);
    AsciiSPrint(Line, sizeof(Line), "%u X %u ROW %u", Gop->Mode->Info->HorizontalResolution,
                Gop->Mode->Info->VerticalResolution, Gop->Mode->Info->PixelsPerScanLine);
    Say(2, Line);
  }
  Hob = GetFirstGuidHob(&PayloadGuid);
  if (Gop == NULL) {
    FailedAt = "NO SCREEN";
  } else if (Gop->Mode->Info->PixelFormat != PixelBlueGreenRedReserved8BitPerColor) {
    FailedAt = "SCREEN NOT BGRX";  // OpenDuet writes 32-bit BGRx words
  } else if (Hob && GET_GUID_HOB_DATA_SIZE(Hob) == sizeof(Handoff)) {
    CopyMem(&Handoff, GET_GUID_HOB_DATA(Hob), sizeof(Handoff));
    AsciiSPrint(Line, sizeof(Line), "FDT %LX", Handoff.fdt.base);
    Say(3, Line);
    AsciiSPrint(Line, sizeof(Line), "DUET %LX %LX", Handoff.payload.base, Handoff.payload.size);
    Say(4, Line);
    // Checked and configured in place: the reserved RAM disk is ours until the jump.
    UINT8 *Image = (UINT8 *)(UINTN)Handoff.payload.base;
    // OpenDuet, its loader and XNU see only the part of the screen that has iOS's proportions, so nothing is
    // stretched. The two panels are one screen, twice a panel wide, for the iPhone Duo's unfolded screen; the
    // pipes are set to it just before the jump. Where the pipes are not as surveyed the panels stay a mirror
    // with the temporary bring-up identity iPhone12,1's window (828 x 1792).
    // ponytail: one picture size a build; the Duo's cover screen on one panel is a later one. No fold posture.
    UINT64 Fb = Gop->Mode->FrameBufferBase, FbBytes = Gop->Mode->FrameBufferSize;
    UINT32 Width = Gop->Mode->Info->HorizontalResolution, Height = Gop->Mode->Info->VerticalResolution;
    UINT32 Stride = Gop->Mode->Info->PixelsPerScanLine;
    EFI_PHYSICAL_ADDRESS SpanBuffer = SPAN_BUFFER;
    BOOLEAN Spans = CanSpan(Fb, Width, Height, Stride) &&
                    !EFI_ERROR(gBS->AllocatePages(AllocateAddress, EfiReservedMemoryType,
                                                  EFI_SIZE_TO_PAGES((UINT64)SPAN_STRIDE * 4 * Height), &SpanBuffer));
    Say(12, Spans ? "TWO PANELS ONE SCREEN" : "PANELS MIRRORED");
    if (Spans) {
      // Set before ExitBootServices. The margins round OpenDuet's window stay black: nothing draws there.
      Width = SPAN_W;
      Stride = SPAN_STRIDE;
      FbBytes = (UINT64)Stride * 4 * Height;
      Fb = SPAN_BUFFER;
      SetMem((VOID *)(UINTN)Fb, FbBytes, 0);
      WriteBackDataCacheRange((VOID *)(UINTN)Fb, FbBytes);
      Span(Fb);
      mFb = (UINT32 *)(UINTN)Fb;
      mStride = Stride;
      Fb += SPAN_SHOWN_X * 4;
      Width = SPAN_SHOWN_W;
      Height = SPAN_SHOWN_H;
    } else {
      duet_window(&Fb, &Width, &Height, Stride, 828, 1792);
    }
    // As OpenDuet draws it into the window it gets below: it comes on without a change on the screen.
    struct splash Screen = {Fb, Width, Height, Stride};
    splash_one_panel(&Screen);
    splash_logo(&Screen);
    splash_line(&Screen, 0, 8, SPLASH_WHITE);
    WriteBackDataCacheRange(mFb, FbBytes);
    if (Spans) mFb += SPAN_SHOWN_X;  // lines, where there are any, in OpenDuet's window, which it draws over
    UINT64 DuetSize = Handoff.payload.size, PackedAt = duet_packed_at(Image, DuetSize);
    if (PackedAt) DuetSize = PackedAt;
    INTN Check = duet_configure(Image, DuetSize, Fb, Width, Height, Stride, &Info);
    FailedAt = "NOT AN OPENDUET IMAGE";
    if (Check == DUET_OK) {
      if (PackedAt && !UnpackPayload(Image, Image + PackedAt, Handoff.payload.size - PackedAt, &Handoff)) {
        Say(14, "NO KERNEL THE LOADER ALONE");
        ShowLines();
        gBS->Stall(3000000);
      }
      UINTN Pages = EFI_SIZE_TO_PAGES(Info.text_offset + Info.image_size);
      FailedAt = "DUET RAM IN USE";
      Status = gBS->AllocatePages(AllocateAddress, EfiLoaderCode, Pages, &Base);
      if (!EFI_ERROR(Status)) {
        UINT8 *Entry = (UINT8 *)(UINTN)(Base + Info.text_offset);
        CopyMem(Entry, Image, DuetSize);
        if (DuetSize < Info.image_size) ZeroMem(Entry + DuetSize, Info.image_size - DuetSize);
        WriteBackDataCacheRange(Entry, Info.image_size);
        AsciiSPrint(Line, sizeof(Line), "STARTING OPENDUET %LX", (UINT64)(UINTN)Entry);
        Say(5, Line);
        FailedAt = "EXIT BOOT SERVICES";
        Status = Exit(mImage);
        // From here on no boot service: the display keeps its autorefresh, OpenDuet draws into its buffer.
        if (!EFI_ERROR(Status)) {
          if (!RouteUfs(6)) {  // OpenDuet's first UFS command then resets the phone
            ShowLines();
            Wait(3000000);
          }
          DuetEnter((UINT64)(UINTN)Entry, Handoff.fdt.base);
        }
      }
    } else {
      Status = EFI_COMPROMISED_DATA;
      AsciiSPrint(Line, sizeof(Line), "CHECK %d", (INT32)Check);
      Say(6, Line);
    }
  } else {
    Hob = GetFirstGuidHob(&ReportGuid);
    if (Hob && GET_GUID_HOB_DATA_SIZE(Hob) == sizeof(RP_REPORT)) {
      RP_REPORT Report;
      CopyMem(&Report, GET_GUID_HOB_DATA(Hob), sizeof(Report));
      AsciiSPrint(Line, sizeof(Line), "RAM CHECK %u", Report.locate_status);
      Say(6, Line);
      AsciiSPrint(Line, sizeof(Line), "INITRD %LX", Report.initrd_base);
      Say(7, Line);
    }
  }
  Say(8, FailedAt);
  AsciiSPrint(Line, sizeof(Line), "STATUS %LX", (UINT64)Status);
  Say(9, Line);
  Say(10, "RESET IN 60 SECONDS");
  ShowLines();
  gBS->Stall(60000000);
  ZeroMem(&Reset, sizeof(Reset));
  Reset.Arg0 = 0x84000009;  // PSCI SYSTEM_RESET: back to Android
  ArmCallSmc(&Reset);
  for (;;) { __asm__ volatile("wfe"); }
}

EFI_STATUS EFIAPI DuetBdsInitialize(IN EFI_HANDLE ImageHandle, IN EFI_SYSTEM_TABLE *SystemTable) {
  STATIC EFI_BDS_ARCH_PROTOCOL Bds = {DuetBoot};
  EFI_HANDLE Handle = NULL;
  (VOID)SystemTable;
  mImage = ImageHandle;
  return gBS->InstallProtocolInterface(&Handle, &gEfiBdsArchProtocolGuid, EFI_NATIVE_INTERFACE, &Bds);
}
