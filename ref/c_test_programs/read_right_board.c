#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "zcan.h"

enum { MINI = 43, INDEX = 0, PORT = 0, CAPACITY = 64 };

int main(int argc, char **argv) {
    char *end = NULL;
    unsigned long board_id = argc == 2 ? strtoul(argv[1], &end, 0) : 0;
    if (!end || *end || board_id < 7 || board_id > 12) {
        fputs("Provide a documented right-hand board ID (7 through 12)\n", stderr);
        return 5;
    }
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

    /* DexRobot's published 1/5 Mbps timings. Normal channel for a single-shot read request. */
    ZCAN_INIT configuration = {
        .clk = 60000000,
        .mode = 0,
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


    enum { RESPONSE_OFFSET = 0x80, READ = 0x01,
           FIRMWARE_ADDRESS = 0x02 };
    ZCAN_FD_MSG query = {0};
    query.hdr.id = (unsigned)board_id;
    query.hdr.inf.fmt = 1;
    query.hdr.inf.brs = 1;
    query.hdr.inf.txm = ZCAN_TX_ONCE;
    query.hdr.len = 2;
    query.dat[0] = READ;
    query.dat[1] = FIRMWARE_ADDRESS;
    if (VCI_TransmitFD(MINI, INDEX, PORT, &query, 1) != 1) {
        fputs("Firmware read request could not be queued\n", stderr);
        goto reset_channel;
    }

    ZCAN_FD_MSG frames[CAPACITY];
    for (int window = 0; window < 8; ++window) {
        unsigned received = VCI_ReceiveFD(MINI, INDEX, PORT, frames, CAPACITY, 100);
        if (received > CAPACITY) {
            fprintf(stderr, "Invalid receive result: %u\n", received);
            goto reset_channel;
        }
        for (unsigned i = 0; i < received; ++i) {
            if (!frames[i].hdr.inf.err && !frames[i].hdr.inf.tx &&
                frames[i].hdr.id == RESPONSE_OFFSET + (unsigned)board_id &&
                frames[i].hdr.len >= 4 &&
                frames[i].dat[0] == READ && frames[i].dat[1] == FIRMWARE_ADDRESS) {
                unsigned firmware = frames[i].dat[2] | ((unsigned)frames[i].dat[3] << 8);
                printf("DexHand right-hand board 0x%02x replied: firmware 0x%04x (%u)\n",
                       (unsigned)board_id, firmware, firmware);
                result = 0;
                goto reset_channel;
            }
        }
    }
    ZCAN_STAT status = {0};
    if (VCI_ReadCANStatus(MINI, INDEX, PORT, &status) == 1) {
        printf("No DexHand reply. CAN RX errors=%u, TX errors=%u\n", status.RXE, status.TXE);
    } else {
        puts("No DexHand reply");
    }
    result = 4;

reset_channel:
    VCI_ResetCAN(MINI, INDEX, PORT);
close_device:
    VCI_CloseDevice(MINI, INDEX);
    return result;
}
