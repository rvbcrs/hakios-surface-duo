//
// SPDX-License-Identifier: MIT
//
// VOID DuetEnter (UINT64 Entry, UINT64 Fdt): start OpenDuet as ABL starts a Linux image: x0 = the device tree,
// x1-x3 = 0, EL1, interrupts masked, MMU and caches off, every dirty line of the data cache written to memory.
// Mu no longer has a whole-cache clean (set/way), so it is here. No stack and no data access once the data
// cache is off: what was dirty then (Mu's stack among it) is only in the cache until the set/way loop below.
//

#include <AsmMacroLib.h>

ASM_FUNC(DuetEnter)
  msr   daifset, #0xf
  mov   x19, x0                   // the entry
  mov   x20, x1                   // the device tree
  mrs   x0, sctlr_el1
  bic   x0, x0, #(1 << 2)         // C: data accesses no longer allocate
  msr   sctlr_el1, x0
  isb

  // clean and invalidate every data/unified level up to the level of coherence (Linux v4 __flush_dcache_all)
  mrs   x0, clidr_el1
  and   x3, x0, #0x7000000
  lsr   x3, x3, #23               // LoC * 2
  cbz   x3, done
  mov   x10, #0                   // level * 2
level:
  add   x2, x10, x10, lsr #1      // level * 3
  lsr   x1, x0, x2
  and   x1, x1, #7                // this level's cache type
  cmp   x1, #2
  b.lt  next                      // no data cache here
  msr   csselr_el1, x10
  isb
  mrs   x1, ccsidr_el1
  and   x2, x1, #7
  add   x2, x2, #4                // log2 of the line size
  mov   x4, #0x3ff
  and   x4, x4, x1, lsr #3        // the highest way
  clz   w5, w4                    // where the way goes
  mov   x7, #0x7fff
  and   x7, x7, x1, lsr #13       // the highest set
set:
  mov   x9, x4
way:
  lsl   x6, x9, x5
  orr   x11, x10, x6
  lsl   x6, x7, x2
  orr   x11, x11, x6
  dc    cisw, x11
  subs  x9, x9, #1
  b.ge  way
  subs  x7, x7, #1
  b.ge  set
next:
  add   x10, x10, #2
  cmp   x3, x10
  b.gt  level
done:
  msr   csselr_el1, xzr
  dsb   sy
  isb

  mrs   x0, sctlr_el1
  bic   x0, x0, #1                // M
  bic   x0, x0, #(1 << 12)        // I
  msr   sctlr_el1, x0
  isb
  ic    iallu
  tlbi  vmalle1
  dsb   sy
  isb
  mov   x0, x20
  mov   x1, xzr
  mov   x2, xzr
  mov   x3, xzr
  br    x19
