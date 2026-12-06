#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "zcan.h"

enum { MINI = 43, INDEX = 0, PORT = 0, CAPACITY = 64 };

enum {
    FEEDBACK_BASE = 0x180,
    MOTION_BASE = 0x100,
    MOTOR2_ENABLE = 0x02,
    TARGET_DELTA = 1200,
    MOTOR_SPEED = 5000,
    MOTOR_CURRENT = 20
};

static int read_i16(const unsigned char *data) {
    int value = data[0] | (data[1] << 8);
    return value < 32768 ? value : value - 65536;
}

static void write_i16(unsigned char *data, unsigned value) {
    data[0] = value & 0xff;
    data[1] = (value >> 8) & 0xff;
}

static int send_frame(unsigned board, int target) {
    ZCAN_FD_MSG frame = {0};
    frame.hdr.id = 0x100;
    frame.hdr.inf.fmt = 1;
    frame.hdr.inf.brs = 1;
    frame.hdr.inf.txm = ZCAN_TX_ONCE;
    frame.hdr.len = 64;
    frame.dat[0] = 0x44; /* Cascaded position control. */
    frame.dat[3] = 0x03; /* Right hand, request feedback. */
    for (unsigned offset = 4; offset < 64; offset += 10) {
        frame.dat[offset + 8] = MOTOR_CURRENT;
        frame.dat[offset + 9] = MOTOR_CURRENT;
    }
    if (board) {
        /* Address one right-hand controller and select its MCP motor. */
        memset(frame.dat, 0, sizeof(frame.dat));
        frame.hdr.id = MOTION_BASE + board;
        frame.hdr.len = 12;
        frame.dat[0] = 0x44;
        frame.dat[1] = MOTOR2_ENABLE;
        write_i16(&frame.dat[4], (unsigned)target);
        write_i16(&frame.dat[8], MOTOR_SPEED);
        frame.dat[10] = MOTOR_CURRENT;
        frame.dat[11] = MOTOR_CURRENT;
    }
    return VCI_TransmitFD(MINI, INDEX, PORT, &frame, 1) == 1;
}

static int get_feedback(unsigned board, int *angle, int *velocity, unsigned *error) {
    ZCAN_FD_MSG frames[CAPACITY];
    for (int window = 0; window < 8; ++window) {
        unsigned count = VCI_ReceiveFD(MINI, INDEX, PORT, frames, CAPACITY, 100);
        if (count > CAPACITY) {
            return 0;
        }
        for (unsigned i = 0; i < count; ++i) {
            ZCAN_FD_MSG *frame = &frames[i];
            if (!frame->hdr.inf.err && !frame->hdr.inf.tx &&
                frame->hdr.id == FEEDBACK_BASE + board && frame->hdr.len >= 48) {
                *angle = read_i16(&frame->dat[14]);
                *velocity = read_i16(&frame->dat[8]);
                *error = frame->dat[47];
                return 1;
            }
        }
    }
    return 0;
}

struct Finger {
    const char *name;
    unsigned board;
    int rest;
};

static int read_pose(unsigned board, int *angle, int *velocity, unsigned *error) {
    return send_frame(0, 0) && get_feedback(board, angle, velocity, error);
}

static int move_and_verify(const struct Finger *finger, int target) {
    int angle = 0, velocity;
    const int extending = target == finger->rest;
    unsigned error;
    if (!send_frame(finger->board, target)) {
        fprintf(stderr, "%s command was not submitted\n", finger->name);
        return 0;
    }
    for (int sample = 0; sample < 5; ++sample) {
        nanosleep(&(struct timespec){.tv_nsec = 300000000}, NULL);
        if (!read_pose(finger->board, &angle, &velocity, &error) || error) {
            fprintf(stderr, "%s feedback unavailable or motor reported an error\n", finger->name);
            return 0;
        }
        if ((extending && abs(angle - target) <= 300) ||
            (!extending && angle >= finger->rest + 450 && angle <= target + 300)) {
            printf("%s reached %.2f deg (target %.2f deg)\n",
                   finger->name, angle / 100.0, target / 100.0);
            return 1;
        }
    }
    fprintf(stderr, "%s stopped sequence at %.2f deg (target %.2f deg)\n",
            finger->name, angle / 100.0, target / 100.0);
    return 0;
}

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


    struct Finger fingers[] = {
        {"Index", 0x09, 0},
        {"Middle", 0x0a, 0},
        {"Ring", 0x0b, 0},
        {"Little", 0x0c, 0}
    };
    const unsigned count = sizeof(fingers) / sizeof(fingers[0]);
    const int starting_angles[] = {163, 1527, 0, 0};
    result = 4;
    for (unsigned i = 0; i < count; ++i) {
        struct Finger *finger = &fingers[i];
        int angle, velocity;
        unsigned error;
        finger->rest = starting_angles[i];
        if (!read_pose(finger->board, &angle, &velocity, &error) || error || velocity ||
            (i == 0 ? angle < 600 || angle > 1650 : abs(angle - finger->rest) > 200)) {
            fprintf(stderr, "Aborted before resuming: %s pose is unavailable or has changed\n",
                    finger->name);
            goto reset_channel;
        }
        printf("%s at %.2f deg (original %.2f deg)\n",
               finger->name, angle / 100.0, finger->rest / 100.0);
    }
    unsigned attempted = 1;
    int complete = 1;
    for (unsigned i = 1; i < count; ++i) {
        attempted = i + 1;
        if (!move_and_verify(&fingers[i], fingers[i].rest + TARGET_DELTA)) {
            complete = 0;
            break;
        }
    }
    for (unsigned i = 0; i < attempted; ++i) {
        const struct Finger *finger = &fingers[i];
        int angle, velocity;
        unsigned error;
        if (!read_pose(finger->board, &angle, &velocity, &error) || error ||
            abs(angle - finger->rest) > 1600) {
            fprintf(stderr, "%s return skipped: unexpected feedback\n", finger->name);
            complete = 0;
            continue;
        }
        if (!move_and_verify(finger, finger->rest)) {
            complete = 0;
        }
    }
    if (!complete) {
        goto reset_channel;
    }
    puts("One finger wave completed");
    result = 0;

reset_channel:
    VCI_ResetCAN(MINI, INDEX, PORT);
close_device:
    VCI_CloseDevice(MINI, INDEX);
    return result;
}
