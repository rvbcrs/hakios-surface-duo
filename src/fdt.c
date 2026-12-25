#include "fdt.h"

uint32_t be32(const uint8_t *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}
static size_t length(const char *s) { size_t n = 0; while (s[n]) n++; return n; }
static int equal(const uint8_t *a, size_t n, const char *b) {
    if (length(b) != n) return 0;
    for (size_t i = 0; i < n; i++) if (a[i] != (uint8_t)b[i]) return 0;
    return 1;
}
int property_string(struct property p, const char *value) {
    size_t start = 0;
    for (size_t i = 0; i < p.size; i++) if (p.data[i] == 0) {
        if (equal(p.data + start, i - start, value)) return 1;
        start = i + 1;
    }
    return 0;
}

/* Bounded read-only FDT v17 traversal. Visitors commit results only after success. */
int fdt_visit(const void *blob, size_t capacity, fdt_visitor visitor, void *context) {
    const uint8_t *b = blob;
    if (!b || !visitor || capacity < 40 || be32(b) != 0xd00dfeed) return 0;
    uint32_t total = be32(b + 4), st = be32(b + 8), ss = be32(b + 12);
    uint32_t sn = be32(b + 32), tn = be32(b + 36);
    if (total < 40 || total > capacity || total > 8 * 1024 * 1024 ||
        be32(b + 20) < 17 || be32(b + 24) > 17 || (st & 3) ||
        st < 40 || ss < 40 || st > total || ss > total ||
        tn > total - st || sn > total - ss ||
        ((uint64_t)st < (uint64_t)ss + sn && (uint64_t)ss < (uint64_t)st + tn)) return 0;
    size_t pos = st, end = st + tn, used = 0, saved[32];
    unsigned depth = 0;
    char current[256] = {0};
    while (pos <= end && end - pos >= 4) {
        uint32_t token = be32(b + pos); pos += 4;
        if (token == 1) {
            size_t start = pos;
            while (pos < end && b[pos]) pos++;
            if (pos == end || depth == 32) return 0;
            size_t n = pos - start;
            if ((!depth && n) || (depth && !n)) return 0;
            saved[depth] = used;
            if (depth) {
                if (used + n + 1 >= sizeof(current)) return 0;
                current[used++] = '/';
                for (size_t i = 0; i < n; i++) current[used++] = (char)b[start + i];
                current[used] = 0;
            }
            depth++;
            pos = (pos + 4) & ~(size_t)3;
        } else if (token == 2) {
            if (!depth) return 0;
            used = saved[--depth]; current[used] = 0;
        } else if (token == 3) {
            if (!depth || end - pos < 8) return 0;
            uint32_t n = be32(b + pos), no = be32(b + pos + 4); pos += 8;
            if (n > end - pos || no >= sn) return 0;
            size_t z = no;
            while (z < sn && b[ss + z]) z++;
            if (z == sn || !visitor(current, (const char *)b + ss + no,
                                   (struct property){b + pos, n}, context)) return 0;
            pos = (pos + n + 3) & ~(size_t)3;
        } else if (token == 9) {
            return depth == 0;
        } else if (token != 4) return 0;
    }
    return 0;
}

struct property_search { const char *path, *key; struct property found; };
static int find_property(const char *path, const char *key, struct property value, void *context) {
    struct property_search *search = context;
    if (equal((const uint8_t *)path, length(path), search->path) &&
        equal((const uint8_t *)key, length(key), search->key)) {
        if (search->found.data) return 0;
        search->found = value;
    }
    return 1;
}

struct property fdt_property(const void *blob, size_t capacity, const char *path, const char *key) {
    struct property_search search = {path, key, {0, 0}};
    return fdt_visit(blob, capacity, find_property, &search) ? search.found : (struct property){0, 0};
}
