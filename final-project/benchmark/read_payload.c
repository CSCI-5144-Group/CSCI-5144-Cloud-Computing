#define _POSIX_C_SOURCE 200809L
#define _FILE_OFFSET_BITS 64

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

static int read_block(int fd, unsigned char *block, size_t size, uint64_t offset)
{
    size_t received = 0;
    while (received < size) {
        ssize_t count = pread(fd, block + received, size - received,
                              (off_t)(offset + received));
        if (count < 0 && errno == EINTR)
            continue;
        if (count <= 0)
            return -1;
        received += (size_t)count;
    }
    return 0;
}

static uint64_t monotonic_ns(void)
{
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) {
        perror("clock_gettime");
        exit(1);
    }
    return (uint64_t)now.tv_sec * UINT64_C(1000000000) + (uint64_t)now.tv_nsec;
}

int main(int argc, char **argv)
{
    if (argc != 4) {
        fputs("usage: reader PAYLOAD TRACE READ_BYTES\n", stderr);
        return 2;
    }
    char *end;
    errno = 0;
    unsigned long size = strtoul(argv[3], &end, 10);
    if (errno || *end || !size || size > 16 * 1024 * 1024)
        return 2;
    unsigned char *block = malloc(size);
    FILE *trace = fopen(argv[2], "rb");
    if (!block || !trace) {
        perror("workload setup");
        return 1;
    }

    /* Keep payload open and all demand reads on the workload side of READY. */
    printf("READY %" PRIu64 "\n", monotonic_ns());
    fflush(stdout);
    int payload = open(argv[1], O_RDONLY);
    if (payload < 0) {
        perror("open payload");
        return 1;
    }

    uint64_t checksum = 0;
    uint64_t total = 0;
    unsigned char encoded[8];
    size_t count;
    while ((count = fread(encoded, 1, sizeof(encoded), trace)) == sizeof(encoded)) {
        uint64_t offset = 0;
        for (unsigned int index = 0; index < sizeof(encoded); ++index)
            offset |= (uint64_t)encoded[index] << (8 * index);
        if (offset > (uint64_t)INT64_MAX - size || read_block(payload, block, size, offset)) {
            fprintf(stderr, "incomplete payload read at %" PRIu64 "\n", offset);
            return 1;
        }
        /* Sample each 4 KiB page for a cheap integrity check. pread copies the full block. */
        for (size_t index = 0; index < size; index += 4096)
            checksum = (checksum * UINT64_C(1099511628211)) ^ block[index];
        total += size;
    }
    if (count || ferror(trace) || !total) {
        fputs("empty, malformed, or unreadable trace\n", stderr);
        return 1;
    }
    uint64_t done = monotonic_ns();
    close(payload);
    fclose(trace);
    free(block);
    printf("DONE %" PRIu64 " %" PRIu64 " %016" PRIx64 "\n", done, total, checksum);
    return 0;
}
