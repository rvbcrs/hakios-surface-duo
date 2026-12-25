#pragma once
#include <stddef.h>
#include <stdint.h>

struct property { const uint8_t *data; uint32_t size; };
typedef int (*fdt_visitor)(const char *path, const char *key, struct property value, void *context);
uint32_t be32(const uint8_t *p);
int fdt_visit(const void *blob, size_t capacity, fdt_visitor visitor, void *context);
struct property fdt_property(const void *blob, size_t capacity, const char *path, const char *key);
int property_string(struct property p, const char *value);
