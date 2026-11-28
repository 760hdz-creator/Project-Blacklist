/*
 * EDAT/SDATA decryption cache outside the dump.
 *
 * Same contract as upstream's edat_resolve (libs/filesystem/edat.c): return the
 * host path to open, decrypting an NPD container into a cache file once. The only
 * change is where that file lives: <PS3_HDD1_ROOT>/edat_cache/<name>.<hash>.dec
 * instead of "<file>.dec" beside the source. The hash covers the full host path, so
 * two files with one name never share a cache entry. PS3_EDAT=0 still disables it.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#include <filesystem>
#include <string>

extern "C" int edat_is_npd(const char* host_path);
extern "C" int edat_decrypt_file(const char* in_path, const char* out_path);

static uint64_t fnv1a(const char* s)
{
    uint64_t h = 1469598103934665603ull;
    for (; *s; s++) { h ^= (unsigned char)*s; h *= 1099511628211ull; }
    return h;
}

extern "C" const char* bl_edat_resolve(const char* host_path, char* buf, size_t cap)
{
    static int enabled = -1;
    if (enabled < 0) {
        const char* e = getenv("PS3_EDAT");
        enabled = (e && e[0] == '0') ? 0 : 1;
    }
    if (!enabled || !host_path || !edat_is_npd(host_path)) return host_path;

    const char* hdd1 = getenv("PS3_HDD1_ROOT");
    if (!hdd1 || !*hdd1) {
        fprintf(stderr, "[edat-cache] PS3_HDD1_ROOT unset: not decrypting %s\n", host_path);
        return host_path;
    }
    std::error_code ec;
    std::filesystem::path dir = std::filesystem::path(hdd1) / "edat_cache";
    std::filesystem::create_directories(dir, ec);

    std::string name = std::filesystem::path(host_path).filename().string();
    char leaf[64];
    snprintf(leaf, sizeof leaf, ".%016llx.dec", (unsigned long long)fnv1a(host_path));
    std::string out = (dir / (name + leaf)).generic_string();
    if (out.size() + 1 > cap) return host_path;
    memcpy(buf, out.c_str(), out.size() + 1);

    struct stat ss, ds;
    if (stat(host_path, &ss) == 0 && stat(buf, &ds) == 0 && ds.st_mtime >= ss.st_mtime)
        return buf;   /* cache still valid */
    if (edat_decrypt_file(host_path, buf) != 0) return host_path;
    return buf;
}
