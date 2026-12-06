#include <stdio.h>
#include <string.h>
#include <time.h>
#include "zcan.h"

enum { MINI = 43, INDEX = 0, PORT = 0, CAPACITY = 64 };

int main(void) {
    if (VCI_OpenDevice(MINI, INDEX, 0) != 1) {
        fputs("VCI_OpenDevice failed\n", stderr);
        return 2;
    }

    ZCAN_DEV_INF board = {0};
    int result = 3;
    if (VCI_ReadBoardInfo(MINI, INDEX, &board) != 1 || board.chn != 1) {
        fputs("Could not confirm a one-channel adapter\n", stderr);
        goto close_device;
    }
    printf("Adapter %.40s, firmware %04x, %u CAN channel\n", board.id, board.fwv, board.chn);

    /* DexRobot's published 1/5 Mbps timings. Bit 0 selects listen-only mode. */
    ZCAN_INIT configuration = {
        .clk = 60000000,
        .mode = 1,
        .aset = {.tseg1 = 14, .tseg2 = 3, .sjw = 3, .brp = 2},
        .dset = {.tseg1 = 1, .tseg2 = 0, .sjw = 0, .brp = 2}
    };
    if (VCI_InitCAN(MINI, INDEX, PORT, &configuration) != 1) {
        fputs("CAN channel initialization failed\n", stderr);
        goto close_device;
    }
    if (VCI_StartCAN(MINI, INDEX, PORT) != 1) {
        fputs("CAN channel start failed\n", stderr);
        goto reset_channel;
    }

    ZCAN_FD_MSG frames[CAPACITY];
    unsigned long count = 0;
    struct timespec started, current;
    clock_gettime(CLOCK_MONOTONIC, &started);
    do {
        unsigned received = VCI_ReceiveFD(MINI, INDEX, PORT, frames, CAPACITY, 100);
        if (received > CAPACITY) {
            fprintf(stderr, "Invalid receive result: %u\n", received);
            goto reset_channel;
        }
        for (unsigned i = 0; i < received; ++i) {
            if (!frames[i].hdr.inf.err && !frames[i].hdr.inf.tx && frames[i].hdr.len <= 64) {
                if (count < 16) {
                    printf("CAN ID=%03x length=%u\n", frames[i].hdr.id, frames[i].hdr.len);
                }
                ++count;
            }
        }
        clock_gettime(CLOCK_MONOTONIC, &current);
    } while ((current.tv_sec - started.tv_sec) +
             (current.tv_nsec - started.tv_nsec) / 1000000000.0 < 5.0);
    printf("Listen-only CAN FD data frames: %lu\n", count);
    result = count ? 0 : 4;

reset_channel:
    VCI_ResetCAN(MINI, INDEX, PORT);
close_device:
    VCI_CloseDevice(MINI, INDEX);
    return result;
}
