/* CPU microbenchmark harness. Compile separately from the archived LUT code. */
#define _POSIX_C_SOURCE 200809L
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <time.h>

enum { LANES = 4, LIMIT = 16 };
typedef void (*lookup)(const uint8_t *, float *, size_t, const float *);
typedef struct {
    const uint8_t *input;
    float *output;
    size_t n;
    const float *table;
    const uint8_t *expected;
} tile;
typedef struct { uint64_t ready, release, begin, end; } sample;
typedef struct {
    _Alignas(128) atomic_uint count;
    _Atomic uint64_t release;
} gate;
static gate gates[LIMIT];

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return 0;
    return (uint64_t)t.tv_sec * UINT64_C(1000000000) + (uint64_t)t.tv_nsec;
}

/* Called only between measurements, after joining all four futures. */
void reset_gates(void) {
    for (int i=0; i<LIMIT; ++i) {
        atomic_store(&gates[i].count,0);
        atomic_store(&gates[i].release,0);
    }
}

int dispatch(lookup fn, const tile *tiles, int nt, int repeats, sample *out) {
    if (repeats<1 || repeats>LIMIT || nt<1) return -1;
    if (fn) {
        for (int j=0; j<nt; ++j)
            memset(tiles[j].output-1,0xa5,(tiles[j].n+2)*sizeof(float));
    }
    for (int i=0; i<repeats; ++i) {
        gate *g=&gates[i];
        uint64_t arrival=now();
        unsigned rank=atomic_fetch_add_explicit(&g->count,1,memory_order_acq_rel);
        if (rank==LANES-1)
            atomic_store_explicit(&g->release,now(),memory_order_release);
        uint64_t release;
        unsigned loops=0;
        while (!(release=atomic_load_explicit(&g->release,memory_order_acquire))) {
            if ((++loops & 65535u)==0 && now()-arrival>UINT64_C(5000000000))
                return -2;
        }
        uint64_t begin=now();
        if (fn) {
            for (int j=0; j<nt; ++j)
                fn(tiles[j].input,tiles[j].output,tiles[j].n,tiles[j].table);
        }
        uint64_t end=now();
        out[i]=(sample){arrival,release,begin,end};
    }
    /* Validate both sentinels and the final image outside all timed spans. */
    for (int j=0; j<nt; ++j)
        if (memcmp(tiles[j].output-1,tiles[j].expected,(tiles[j].n+2)*sizeof(float)))
            return 0;
    return 1;
}
