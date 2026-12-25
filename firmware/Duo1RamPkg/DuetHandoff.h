// SPDX-License-Identifier: MIT
// OpenDuet (HackiOS UEFI) image checks and its screen setting. Pure: the firmware and the host tests share it.
#ifndef DUO1_DUET_HANDOFF_H
#define DUO1_DUET_HANDOFF_H
#include <stdint.h>

#define DUET_CONFIG_AT 0x40u          // struct duet_config in OpenDuet.c, 0x50 bytes
#define DUET_CONFIG_SIZE 0x50u
#define DUET_IMAGE_MAX (64ull << 20)
#define DUET_TEXT_ALIGN (2ull << 20)  // arm64 Image: text_offset bytes above a 2 MiB-aligned base
#define DUET_IN_RAMDISK 1u            // the payload would be /chosen's initrd: here that is OpenDuet itself

enum { DUET_OK, DUET_SHORT, DUET_HEADER, DUET_CONFIG, DUET_SIZE, DUET_SCREEN };

typedef struct {
  uint64_t text_offset, image_size;
} DUET_IMAGE;

static inline uint64_t duet_le(const uint8_t *p, unsigned n) {
  uint64_t v = 0;
  while (n--) v = (v << 8) | p[n];
  return v;
}

static inline void duet_put(uint8_t *p, uint64_t v, unsigned n) {
  for (unsigned i = 0; i < n; i++, v >>= 8) p[i] = (uint8_t)v;
}

// IMAGE: SIZE bytes as packed by OpenCore (OcDuetLib.configure). Its screen becomes FB; OUT: where and how much.
static inline int duet_configure(uint8_t *image, uint64_t size, uint64_t fb, uint32_t width, uint32_t height,
                                 uint32_t stride, DUET_IMAGE *out) {
  const uint8_t *cfg = image + DUET_CONFIG_AT;
  if (!image || !out || size < DUET_CONFIG_AT + DUET_CONFIG_SIZE) return DUET_SHORT;
  if (duet_le(image + 56, 4) != 0x644d5241u || (duet_le(image + 24, 8) & 1)) return DUET_HEADER;  // "ARMd", LE
  out->text_offset = duet_le(image + 8, 8);
  out->image_size = duet_le(image + 16, 8);
  if ((out->text_offset & 0xfff) || out->text_offset >= DUET_TEXT_ALIGN) return DUET_HEADER;
  if (out->image_size > DUET_IMAGE_MAX || size > ((out->image_size + 0xfff) & ~0xfffull)) return DUET_SIZE;
  if (duet_le(cfg, 4) != 0x4643444fu || duet_le(cfg + 4, 4) != 1) return DUET_CONFIG;  // "ODCF" version 1
  uint64_t payload = duet_le(cfg + 8, 8);
  if ((duet_le(cfg + 0x40, 4) & DUET_IN_RAMDISK) || (payload && (payload + 4 > size ||
      duet_le(image + payload, 4) != 0x50554e58u)))  // "XNUP" behind the image
    return DUET_CONFIG;
  if (!fb || !width || !height || stride < width) return DUET_SCREEN;
  duet_put(image + DUET_CONFIG_AT + 0x20, fb, 8);
  duet_put(image + DUET_CONFIG_AT + 0x28, width, 4);
  duet_put(image + DUET_CONFIG_AT + 0x2c, height, 4);
  duet_put(image + DUET_CONFIG_AT + 0x30, stride, 4);
  duet_put(image + DUET_CONFIG_AT + 0x34, 32, 4);
  return DUET_OK;
}

// OpenDuet's full payload (the kernel and its disks with the loader), LZMA-packed as tools/ram_payload.py's DUOLZMA1,
// may follow the image and its own small payload (the loader alone) in the RAM disk, at the header's image size
// rounded to a page: its offset there, or 0 when there is none. Too big to follow OpenDuet to 0x80000000 unpacked:
// the screen is at 0x80600000.
static inline uint64_t duet_packed_at(const uint8_t *image, uint64_t size) {
  static const char magic[8] = {'D', 'U', 'O', 'L', 'Z', 'M', 'A', '1'};
  if (!image || size < 24) return 0;
  uint64_t at = (duet_le(image + 16, 8) + 0xfff) & ~0xfffull;
  if (at < 24 || at >= size || size - at < 8) return 0;
  for (unsigned i = 0; i < 8; i++)
    if (image[at + i] != (uint8_t)magic[i]) return 0;
  return at;
}

// Where OpenDuet keeps its payload (Darwin's PAYLOAD_BASE) and the room there.
static inline uint64_t duet_payload_base(const uint8_t *image) { return duet_le(image + DUET_CONFIG_AT + 0x10, 8); }
static inline uint64_t duet_payload_max(const uint8_t *image) { return duet_le(image + DUET_CONFIG_AT + 0x18, 8); }

// Once the full payload is unpacked and /chosen's RAM disk points at it, OpenDuet takes it as an LK phone's RAM disk
// payload (DUET_IN_RAMDISK) and no longer the small one behind its image.
static inline void duet_take_ramdisk(uint8_t *image) {
  duet_put(image + DUET_CONFIG_AT + 8, 0, 8);
  duet_put(image + DUET_CONFIG_AT + 0x40, duet_le(image + DUET_CONFIG_AT + 0x40, 4) | DUET_IN_RAMDISK, 4);
}

// The part of a WIDTH x HEIGHT screen (STRIDE pixels a line) at FB that shows a SHOWN_W x SHOWN_H picture
// unscaled and centred, as *FB, *WIDTH and *HEIGHT. HakiOS's presenter scales iOS's screen to whatever it is
// given, width and height each by its own factor; given exactly iOS's size it copies it instead.
// The corner is rounded down to 4 pixels, 16 bytes, so rows keep the alignment the whole screen has.
// A screen smaller than the picture is left as it is.
static inline void duet_window(uint64_t *fb, uint32_t *width, uint32_t *height, uint32_t stride,
                               uint32_t shown_w, uint32_t shown_h) {
  if (*width < shown_w || *height < shown_h) return;
  uint64_t x = ((*width - shown_w) / 2) & ~3u, y = ((*height - shown_h) / 2) & ~3u;
  *fb += (y * stride + x) * 4;
  *width = shown_w;
  *height = shown_h;
}

// A stream's route through the APPS SMMU (MMU-500), planned from its stream-match registers as OpenDuet's
// dwc3_iommu_open plans USB's: a stream some SMR already matches is left alone; otherwise the first free SMR
// and the highest context bank no stream uses. ABL leaves UFS's stream (0x300) on such a bank, translation off.
enum { DUET_SMMU_ADD, DUET_SMMU_PRESENT, DUET_SMMU_FULL };
static inline int duet_smmu_plan(const uint32_t *smr, const uint32_t *s2cr, uint32_t streams, uint32_t banks,
                                 uint32_t stream, uint32_t *index, uint32_t *bank) {
  uint8_t taken[256] = {0};
  uint32_t n, free_smr = streams, b = banks > 256 ? 256 : banks;
  for (n = 0; n < streams; n++) {
    if (!(smr[n] >> 31)) {
      if (free_smr == streams) free_smr = n;
      continue;
    }
    if (((smr[n] ^ stream) & ~(smr[n] >> 16) & 0x7fff) == 0) return DUET_SMMU_PRESENT;
    if (((s2cr[n] >> 16) & 3) == 0) taken[s2cr[n] & 0xff] = 1;  // translated by bank (s2cr & 0xff)
  }
  while (b > 0 && taken[b - 1]) b--;
  if (free_smr == streams || b == 0) return DUET_SMMU_FULL;
  *index = free_smr;
  *bank = b - 1;
  return DUET_SMMU_ADD;
}
#endif
