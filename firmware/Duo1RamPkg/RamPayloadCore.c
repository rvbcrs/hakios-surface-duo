#include "RamPayloadCore.h"
#include "fdt.h"

#define RP_PAGE 4096ULL
static uint64_t align(uint64_t n) { return (n + RP_PAGE - 1) & ~(RP_PAGE - 1); }
static int valid(RP_RANGE r) { return r.size && r.base <= UINT64_MAX - r.size; }
static RP_RANGE pages(RP_RANGE r) {
  if (!valid(r) || r.size > UINT64_MAX - (r.base & (RP_PAGE - 1)) - (RP_PAGE - 1))
    return (RP_RANGE){0, 0};
  RP_RANGE p = {r.base & ~(RP_PAGE - 1), align((r.base & (RP_PAGE - 1)) + r.size)};
  return valid(p) ? p : (RP_RANGE){0, 0};
}
int rp_contains(RP_RANGE outer, RP_RANGE inner) {
  return valid(outer) && valid(inner) &&
         inner.base >= outer.base && inner.base - outer.base < outer.size &&
         inner.size <= outer.size - (inner.base - outer.base);
}
static int overlaps(RP_RANGE a, RP_RANGE b) {
  return valid(a) && valid(b) && a.base < b.base + b.size && b.base < a.base + a.size;
}
int rp_covers(RP_RANGE r, const RP_RANGE *allowed, size_t count) {
  if (!valid(r) || !allowed || !count || count > RP_RANGE_LIMIT) return 0;
  for (size_t i = 0; i < count; i++) {
    if (!valid(allowed[i])) return 0;
    for (size_t j = 0; j < i; j++) if (overlaps(allowed[i], allowed[j])) return 0;
  }
  uint64_t cursor = r.base, end = r.base + r.size;
  for (size_t step = 0; step < count && cursor < end; step++) {
    uint64_t next = cursor;
    for (size_t i = 0; i < count; i++) if (rp_contains(allowed[i], (RP_RANGE){cursor, 1})) {
      next = allowed[i].base + allowed[i].size;
      break;
    }
    if (next == cursor) return 0;
    cursor = next;
  }
  return cursor >= end;
}
static int address(struct property p, uint64_t *out) {
  if (p.size != 4 && p.size != 8) return 0;
  *out = be32(p.data);
  if (p.size == 8) *out = (*out << 32) | be32(p.data + 4);
  return 1;
}
int rp_locate(uint64_t fdt, const RP_RANGE *allowed, size_t count, RP_HANDOFF *out) {
  RP_REPORT report;
  return rp_locate_report(fdt, allowed, count, out, &report);
}
static int locate_report(uint64_t fdt, const RP_RANGE *allowed, size_t count, RP_HANDOFF *out,
                         RP_REPORT *report, uint64_t limit) {
  if (!report) return 0;
  *report = (RP_REPORT){.fdt_base = fdt, .locate_status = RP_FDT_POINTER};
  RP_HANDOFF h = {{fdt, 40}, {0, 0}};
  if (!out || (fdt & 7) || !rp_covers(h.fdt, allowed, count)) return 0;
  const uint8_t *blob = (const void *)(uintptr_t)fdt;
  report->locate_status = RP_FDT_MAGIC;
  if (be32(blob) != 0xd00dfeed) return 0;
  h.fdt.size = be32(blob + 4);
  report->fdt_size = h.fdt.size;
  report->locate_status = RP_FDT_BOUNDS;
  if (h.fdt.size < 40 || h.fdt.size > 8 * 1024 * 1024 ||
      !rp_covers(pages(h.fdt), allowed, count)) return 0;
  report->locate_status = RP_BOARD_OR_TREE;
  if (!property_string(fdt_property(blob, h.fdt.size, "", "compatible"), "qcom,sm8150")) return 0;
  uint64_t end;
  report->locate_status = RP_INITRD_PROPERTIES;
  if (!address(fdt_property(blob, h.fdt.size, "/chosen", "linux,initrd-start"), &h.payload.base)) return 0;
  report->initrd_base = h.payload.base;
  if (!address(fdt_property(blob, h.fdt.size, "/chosen", "linux,initrd-end"), &end)) return 0;
  report->locate_status = RP_INITRD_BOUNDS;
  if (end > h.payload.base) report->initrd_size = end - h.payload.base;
  if (end <= h.payload.base || (h.payload.base & (RP_PAGE - 1))) return 0;
  h.payload.size = end - h.payload.base;
  if (h.payload.size < RP_PAGE || h.payload.size > limit ||
      (h.payload.size & (RP_PAGE - 1))) return 0;
  report->locate_status = RP_INITRD_OWNERSHIP;
  if (!rp_covers(h.payload, allowed, count)) return 0;
  report->locate_status = RP_FDT_INITRD_OVERLAP;
  if (overlaps(pages(h.fdt), h.payload)) return 0;
  *out = h;
  report->locate_status = RP_READY;
  return 1;
}
int rp_locate_report(uint64_t fdt, const RP_RANGE *allowed, size_t count, RP_HANDOFF *out, RP_REPORT *report) {
  return locate_report(fdt, allowed, count, out, report, RP_DIAGNOSTIC_LIMIT);
}
int rp_locate_ramroot_report(uint64_t fdt, const RP_RANGE *allowed, size_t count, RP_HANDOFF *out, RP_REPORT *report) {
  return locate_report(fdt, allowed, count, out, report, RP_RAMROOT_LIMIT);
}
static int text_equal(const char *a, const char *b) {
  while (*a && *a == *b) { a++; b++; }
  return *a == *b;
}
static int reserved_path(const char *path) {
  const char *prefix = "/reserved-memory/";
  while (*prefix) if (*path++ != *prefix++) return 0;
  if (!*path) return 0;
  while (*path) if (*path++ == '/') return 2;
  return 1;
}
static int memory_path(const char *path) {
  if (text_equal(path, "/memory")) return 1;
  const char *prefix = "/memory@";
  while (*prefix) if (*path++ != *prefix++) return 0;
  if (!*path) return 0;
  while (*path) {
    char c = *path++;
    if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'))) return 0;
  }
  return 1;
}
typedef struct {
  const void *blob;
  size_t size;
  RP_RANGE destination, memory[RP_RANGE_LIMIT];
  size_t count;
} RP_TOPOLOGY;
static int dynamic_reservation(const char *path, struct property size, RP_TOPOLOGY *topology) {
  uint64_t requested;
  uint64_t boundary = 1;
  RP_RANGE ranges[RP_RANGE_LIMIT];
  struct property unique = fdt_property(topology->blob, topology->size, path, "size");
  struct property allocation = fdt_property(topology->blob, topology->size, path, "alloc-ranges");
  struct property alignment = fdt_property(topology->blob, topology->size, path, "alignment");
  if (unique.data != size.data || size.size != 8 || !address(size, &requested) || !requested ||
      fdt_property(topology->blob, topology->size, path, "reg").data || !allocation.size ||
      allocation.size % 16 || allocation.size / 16 > RP_RANGE_LIMIT) return 0;
  if (alignment.data) {
    if (alignment.size != 8 || !address(alignment, &boundary) || !boundary || (boundary & (boundary - 1))) return 0;
  }
  int fits = 0;
  for (size_t offset = 0; offset < allocation.size; offset += 16) {
    RP_RANGE range;
    address((struct property){allocation.data + offset, 8}, &range.base);
    address((struct property){allocation.data + offset + 8, 8}, &range.size);
    if (!valid(range) || overlaps(range, topology->destination)) return 0;
    for (size_t index = 0; index < offset / 16; index++) if (overlaps(range, ranges[index])) return 0;
    ranges[offset / 16] = range;
    if (range.base > UINT64_MAX - (boundary - 1)) return 0;
    uint64_t aligned = (range.base + boundary - 1) & ~(boundary - 1);
    if (aligned < range.base + range.size && requested <= range.base + range.size - aligned) fits = 1;
  }
  return fits;
}
static int topology_property(const char *path, const char *key, struct property p, void *context) {
  RP_TOPOLOGY *topology = context;
  int memory = memory_path(path);
  int reserved = reserved_path(path);
  if (reserved > 1 || (reserved && (text_equal(key, "ranges") ||
      text_equal(key, "#address-cells") || text_equal(key, "#size-cells")))) return 0;
  if (reserved && (text_equal(key, "size") || text_equal(key, "alloc-ranges") || text_equal(key, "alignment")) &&
      fdt_property(topology->blob, topology->size, path, key).data != p.data) return 0;
  if (reserved && text_equal(key, "size")) return dynamic_reservation(path, p, topology);
  if ((!memory && !reserved) || !text_equal(key, "reg")) return 1;
  if (fdt_property(topology->blob, topology->size, path, "reg").data != p.data) return 0;
  if (memory) {
    struct property type = fdt_property(topology->blob, topology->size, path, "device_type");
    if (type.size != 7 || !property_string(type, "memory")) return 0;
  }
  if (!p.size || p.size % 16) return 0;
  for (size_t offset = 0; offset < p.size; offset += 16) {
    RP_RANGE range;
    if (!address((struct property){p.data + offset, 8}, &range.base) ||
        !address((struct property){p.data + offset + 8, 8}, &range.size) || !valid(range)) return 0;
    if (reserved) {
      if (overlaps(range, topology->destination)) return 0;
    } else {
      if (topology->count == RP_RANGE_LIMIT) return 0;
      topology->memory[topology->count++] = range;
    }
  }
  return 1;
}
static int destination_memory(const void *blob, size_t size, RP_RANGE destination) {
  const uint8_t *data = blob;
  const char *paths[] = {"", "/reserved-memory"};
  const char *cells[] = {"#address-cells", "#size-cells"};
  for (size_t path = 0; path < 2; path++) for (size_t cell = 0; cell < 2; cell++) {
    struct property p = fdt_property(blob, size, paths[path], cells[cell]);
    if (p.size != 4 || be32(p.data) != 2) return 0;
  }
  struct property ranges = fdt_property(blob, size, "/reserved-memory", "ranges");
  if (!ranges.data || ranges.size) return 0;
  RP_TOPOLOGY topology = {.blob = blob, .size = size, .destination = destination};
  if (!fdt_visit(blob, size, topology_property, &topology) ||
      !rp_covers(destination, topology.memory, topology.count)) return 0;
  uint32_t reservation = be32(data + 16), tree = be32(data + 8), strings = be32(data + 12);
  if (reservation < 40 || (reservation & 7)) return 0;
  for (size_t index = 0; index < RP_RANGE_LIMIT; index++, reservation += 16) {
    RP_RANGE slot = {reservation, 16}, range;
    if (!rp_contains((RP_RANGE){0, size}, slot) ||
        overlaps(slot, (RP_RANGE){tree, be32(data + 36)}) ||
        overlaps(slot, (RP_RANGE){strings, be32(data + 32)})) return 0;
    address((struct property){data + reservation, 8}, &range.base);
    address((struct property){data + reservation + 8, 8}, &range.size);
    if (!range.base && !range.size) return 1;
    if (!valid(range) || overlaps(range, destination)) return 0;
  }
  return 0;
}
int rp_plan_stock_relocation(uint64_t fdt, const RP_RANGE *allowed, size_t count,
                             RP_RELOCATION *plan, RP_REPORT *report) {
  RP_RANGE stock = {RP_STOCK_KERNEL_BASE, RP_STOCK_KERNEL_END - RP_STOCK_KERNEL_BASE};
  RP_RELOCATION proposed;
  if (!plan || !report || !rp_contains(stock, (RP_RANGE){fdt, 40}) ||
      !rp_locate_ramroot_report(fdt, &stock, 1, &proposed.source, report)) return 0;
  report->locate_status = RP_RELOCATION_BOUNDS;
  RP_HANDOFF *source = &proposed.source;
  if (source->payload.size > RP_STOCK_PAYLOAD_LIMIT || source->fdt.size > 0x200000 ||
      source->payload.base != RP_STOCK_KERNEL_END - source->payload.size - RP_PAGE ||
      source->fdt.base != source->payload.base - 0x201000 || source->fdt.base < 0x80381000) return 0;
  if (fdt_property((const void *)(uintptr_t)fdt, source->fdt.size, "/chosen", "linux,initrd-start").size != 8 ||
      fdt_property((const void *)(uintptr_t)fdt, source->fdt.size, "/chosen", "linux,initrd-end").size != 8) return 0;
  proposed.destination = (RP_HANDOFF){{RP_RELOCATED_FDT, source->fdt.size},
                                    {RP_RELOCATED_PAYLOAD, source->payload.size}};
  RP_HANDOFF *destination = &proposed.destination;
  report->locate_status = RP_RELOCATION_MEMORY;
  RP_RANGE span = {destination->fdt.base, destination->payload.base + destination->payload.size - destination->fdt.base};
  if (!rp_covers(pages(destination->fdt), allowed, count) || !rp_covers(destination->payload, allowed, count) ||
      !rp_contains((RP_RANGE){0xC0000000, 0x80000000}, span) ||
      overlaps(span, pages(source->fdt)) || overlaps(span, source->payload) ||
      !destination_memory((const void *)(uintptr_t)fdt, source->fdt.size, span)) return 0;
  *plan = proposed;
  report->locate_status = RP_READY;
  return 1;
}
int rp_patch_relocated_fdt(void *blob, size_t size, const RP_HANDOFF *destination) {
  if (!blob || !destination || destination->fdt.size != size || !valid(destination->payload)) return 0;
  struct property start = fdt_property(blob, size, "/chosen", "linux,initrd-start");
  struct property end = fdt_property(blob, size, "/chosen", "linux,initrd-end");
  if ((start.size != 4 && start.size != 8) || (end.size != 4 && end.size != 8)) return 0;
  uint64_t values[] = {destination->payload.base, destination->payload.base + destination->payload.size};
  struct property properties[] = {start, end};
  for (size_t index = 0; index < 2; index++) if (properties[index].size == 4 && values[index] > UINT32_MAX) return 0;
  for (size_t index = 0; index < 2; index++) {
    uint8_t *data = (uint8_t *)(uintptr_t)properties[index].data;
    for (size_t byte = 0; byte < properties[index].size; byte++)
      data[byte] = (uint8_t)(values[index] >> (8 * (properties[index].size - byte - 1)));
  }
  return 1;
}
static uint64_t little(const uint8_t *p, size_t size) {
  uint64_t v = 0;
  for (size_t i = 0; i < size; i++) v |= (uint64_t)p[i] << (8 * i);
  return v;
}
static int zero(const uint8_t *data, size_t begin, size_t end) {
  for (size_t i = begin; i < end; i++) if (data[i]) return 0;
  return 1;
}
#if (defined(IOSDUO_RESTORE_LOADER) && IOSDUO_RESTORE_LOADER) || (defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION) || \
    (defined(IOSDUO_DUET_PACKED) && IOSDUO_DUET_PACKED)
int rp_lzma_info(const void *source, size_t size, RP_LZMA *out) {
  const uint8_t *p = source;
  const char magic[] = "DUOLZMA1";
  if (!p || !out || size < 8192 || size > RP_RAMROOT_LIMIT || (size & 4095)) return 0;
  for (size_t i = 0; i < 8; i++) if (p[i] != (uint8_t)magic[i]) return 0;
  RP_LZMA info = {little(p + 8, 8), little(p + 16, 8),
                  (uint32_t)little(p + 24, 4), (uint32_t)little(p + 28, 4)};
  if (!info.raw_size || info.raw_size > RP_RAMROOT_LIMIT || (info.raw_size & 4095) ||
      info.compressed_size <= 13 || info.compressed_size > size - RP_LZMA_HEADER_SIZE ||
      ((RP_LZMA_HEADER_SIZE + info.compressed_size + 4095) & ~(uint64_t)4095) != size) return 0;
#if defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA
  if (info.raw_size > RP_INSTALLATION_LIMIT) return 0;
#elif defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION
  if (info.raw_size > RP_DIAGNOSTIC_LIMIT) return 0;
#endif
  if (!zero(p, 32, RP_LZMA_HEADER_SIZE) ||
      !zero(p, RP_LZMA_HEADER_SIZE + (size_t)info.compressed_size, size)) return 0;
  p += RP_LZMA_HEADER_SIZE;
  // The shared SEC/DXE validator never decompresses or scans the compressed body.
  if (p[0] != 0x5d || little(p + 1, 4) != 0x1000000 || little(p + 5, 8) != UINT64_MAX) return 0;
  *out = info;
  return 1;
}
#endif
int rp_archive(const void *data, size_t size, RP_FILE out[2]) {
  const uint8_t *p = data;
  const char magic[] = "DUORAM01";
  if (!p || !out || size < RP_PAGE || size > RP_DIAGNOSTIC_LIMIT) return 0;
  for (size_t i = 0; i < 8; i++) if (p[i] != (uint8_t)magic[i]) return 0;
  if (little(p + 8, 4) != 1 || little(p + 12, 4) != 64 || little(p + 16, 8) != size) return 0;
  RP_FILE k = {little(p + 24, 8), little(p + 32, 8), (uint32_t)little(p + 56, 4)};
  RP_FILE a = {little(p + 40, 8), little(p + 48, 8), (uint32_t)little(p + 60, 4)};
  if (k.offset != RP_PAGE || k.size < 32 || k.size > 48 * 1024 * 1024 ||
      a.size < 8 || a.size > 8 * 1024 * 1024 || a.offset != align(k.offset + k.size) ||
      a.offset > size || a.size > size - a.offset || size != align(a.offset + a.size)) return 0;
  if (!zero(p, 64, k.offset) || !zero(p, k.offset + k.size, a.offset) ||
      !zero(p, a.offset + a.size, size)) return 0;
  out[0] = k; out[1] = a;
  return 1;
}
int rp_archive_ramroot(const void *data, size_t size, RP_FILE out[3]) {
  const uint8_t *p = data;
  const char magic[] = "DUORAM02";
  if (!p || !out || size < RP_PAGE || size > RP_RAMROOT_LIMIT) return 0;
  for (size_t i = 0; i < 8; i++) if (p[i] != (uint8_t)magic[i]) return 0;
  if (little(p + 8, 4) != 2 || little(p + 12, 4) != 88 || little(p + 16, 8) != size) return 0;
  RP_FILE k = {little(p + 24, 8), little(p + 32, 8), (uint32_t)little(p + 72, 4)};
  RP_FILE a = {little(p + 40, 8), little(p + 48, 8), (uint32_t)little(p + 76, 4)};
  RP_FILE r = {little(p + 56, 8), little(p + 64, 8), (uint32_t)little(p + 80, 4)};
  if (k.offset != RP_PAGE || k.size < 32 || k.size > 128 * 1024 * 1024 ||
      a.size < 8 || a.size > 8 * 1024 * 1024 || a.offset != align(k.offset + k.size) ||
      r.size < RP_PAGE || r.size > 256 * 1024 * 1024 || (r.size & (RP_PAGE - 1)) ||
      r.offset != align(a.offset + a.size) || r.offset > size || r.size > size - r.offset ||
      size != align(r.offset + r.size)) return 0;
  if (!zero(p, 84, k.offset) || !zero(p, k.offset + k.size, a.offset) ||
      !zero(p, a.offset + a.size, r.offset) || !zero(p, r.offset + r.size, size)) return 0;
  if (p[r.offset + 32] != 'N' || p[r.offset + 33] != 'X' ||
      p[r.offset + 34] != 'S' || p[r.offset + 35] != 'B') return 0;
  out[0] = k; out[1] = a; out[2] = r;
  return 1;
}
int rp_archive_ramroot_trust(const void *data, size_t size, RP_FILE out[4]) {
  const uint8_t *p = data;
  const char magic[] = "DUORAM03";
  if (!p || !out || size < RP_PAGE || size > RP_RAMROOT_LIMIT) return 0;
  for (size_t i = 0; i < 8; i++) if (p[i] != (uint8_t)magic[i]) return 0;
  if (little(p + 8, 4) != 3 || little(p + 12, 4) != 104 || little(p + 16, 8) != size) return 0;
  RP_FILE k = {little(p + 24, 8), little(p + 32, 8), (uint32_t)little(p + 88, 4)};
  RP_FILE a = {little(p + 40, 8), little(p + 48, 8), (uint32_t)little(p + 92, 4)};
  RP_FILE r = {little(p + 56, 8), little(p + 64, 8), (uint32_t)little(p + 96, 4)};
  RP_FILE t = {little(p + 72, 8), little(p + 80, 8), (uint32_t)little(p + 100, 4)};
  if (k.offset != RP_PAGE || k.size < 32 || k.size > 128 * 1024 * 1024 ||
      a.size < 8 || a.size > RP_V3_APPLE_ADT_LIMIT || a.offset != align(k.offset + k.size) ||
      r.size < RP_PAGE || r.size > 256 * 1024 * 1024 || (r.size & (RP_PAGE - 1)) ||
      r.offset != align(a.offset + a.size) || r.offset > size || r.size > size - r.offset ||
      t.size < 32 || t.size > 16 * 1024 * 1024 || t.offset != align(r.offset + r.size) ||
      t.offset > size || t.size > size - t.offset || size != align(t.offset + t.size)) return 0;
  if (!zero(p, 104, k.offset) || !zero(p, k.offset + k.size, a.offset) ||
      !zero(p, a.offset + a.size, r.offset) || !zero(p, r.offset + r.size, t.offset) ||
      !zero(p, t.offset + t.size, size)) return 0;
  if (p[r.offset + 32] != 'N' || p[r.offset + 33] != 'X' ||
      p[r.offset + 34] != 'S' || p[r.offset + 35] != 'B') return 0;
  out[0] = k; out[1] = a; out[2] = r; out[3] = t;
  return 1;
}
int rp_packed_seed(const void *data, size_t size, uint64_t *logical) {
  const uint8_t *p = data;
  const char magic[] = "DBRDISK1";
  if (!p || size < 32 || size > 256ULL * 1024 * 1024) return 0;
  for (size_t i = 0; i < 8; i++) if (p[i] != (uint8_t)magic[i]) return 0;
  if (little(p + 8, 4) != 1 || little(p + 12, 4) != RP_PAGE) return 0;
  uint64_t bytes = little(p + 16, 8), count = little(p + 24, 8);
  if (!bytes || bytes > (1ULL << 40) || (bytes & (RP_PAGE - 1)) ||
      count > 65536 || count > (size - 32) / 16) return 0;
  uint64_t cursor = 32 + count * 16, end = 0;
  for (uint64_t i = 0; i < count; i++) {
    uint64_t offset = little(p + 32 + i * 16, 8), length = little(p + 40 + i * 16, 8);
    if (!length || ((offset | length) & (RP_PAGE - 1)) || offset < end ||
        offset > bytes || length > bytes - offset || length > size - cursor) return 0;
    end = offset + length;
    cursor += length;
  }
  if (cursor != size) return 0;
  if (logical) *logical = bytes;
  return 1;
}
int rp_archive_installation_seed(const void *data, size_t size, RP_FILE out[4]) {
  const uint8_t *p = data;
  const char magic[] = "DUORAM04";
  if (!p || !out || size < RP_PAGE || size > RP_INSTALLATION_LIMIT) return 0;
  for (size_t i = 0; i < 8; i++) if (p[i] != (uint8_t)magic[i]) return 0;
  if (little(p + 8, 4) != 4 || little(p + 12, 4) != 104 || little(p + 16, 8) != size) return 0;
  RP_FILE k = {little(p + 24, 8), little(p + 32, 8), (uint32_t)little(p + 88, 4)};
  RP_FILE a = {little(p + 40, 8), little(p + 48, 8), (uint32_t)little(p + 92, 4)};
  RP_FILE r = {little(p + 56, 8), little(p + 64, 8), (uint32_t)little(p + 96, 4)};
  RP_FILE t = {little(p + 72, 8), little(p + 80, 8), (uint32_t)little(p + 100, 4)};
  if (k.offset != RP_PAGE || k.size < 32 || k.size > 48 * 1024 * 1024 ||
      a.size < 8 || a.size > 8 * 1024 * 1024 || a.offset != align(k.offset + k.size) ||
      r.size < 32 || r.offset != align(a.offset + a.size) || r.offset > size || r.size > size - r.offset ||
      t.size < 32 || t.size > 16 * 1024 * 1024 || t.offset != align(r.offset + r.size) ||
      t.offset > size || t.size > size - t.offset || size != align(t.offset + t.size)) return 0;
  if (!zero(p, 104, k.offset) || !zero(p, k.offset + k.size, a.offset) ||
      !zero(p, a.offset + a.size, r.offset) || !zero(p, r.offset + r.size, t.offset) ||
      !zero(p, t.offset + t.size, size) || !rp_packed_seed(p + r.offset, r.size, NULL)) return 0;
  out[0] = k; out[1] = a; out[2] = r; out[3] = t;
  return 1;
}
size_t rp_split(RP_RANGE region, const RP_HANDOFF *handoff, RP_SEGMENT out[5]) {
  if (!valid(region) || ((region.base | region.size) & (RP_PAGE - 1)) || !handoff || !out) return 0;
  RP_RANGE reserves[2] = {pages(handoff->fdt), handoff->payload};
  if (!valid(reserves[0]) || !valid(reserves[1]) ||
      ((reserves[1].base | reserves[1].size) & (RP_PAGE - 1)) || overlaps(reserves[0], reserves[1])) return 0;
  if (reserves[1].base < reserves[0].base) {
    RP_RANGE swap = reserves[0]; reserves[0] = reserves[1]; reserves[1] = swap;
  }
  uint64_t cursor = region.base, end = region.base + region.size;
  size_t count = 0;
  for (size_t i = 0; i < 2; i++) if (overlaps(region, reserves[i])) {
    uint64_t start = reserves[i].base > region.base ? reserves[i].base : region.base;
    uint64_t stop = reserves[i].base + reserves[i].size;
    if (stop > end) stop = end;
    if (start > cursor) out[count++] = (RP_SEGMENT){{cursor, start - cursor}, 0};
    out[count++] = (RP_SEGMENT){{start, stop - start}, 1};
    cursor = stop;
  }
  if (cursor < end) out[count++] = (RP_SEGMENT){{cursor, end - cursor}, 0};
  return count;
}
