#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "zcan.h"

enum { MINI = 43, INDEX = 0, PORT = 0, CAPACITY = 64 };

enum {
    MIDDLE_BOARD_FEEDBACK = 0x18a,
    MIDDLE_BOARD_COMMAND = 0x10a,
    MOTOR2_ENABLE = 0x02,
    TARGET_DELTA = 1500,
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

static int send_frame(int target) {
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
    if (target >= 0) {
        /* SDK MotorCommand format for right-hand board index 3 only. */
        memset(frame.dat, 0, sizeof(frame.dat));
        frame.hdr.id = MIDDLE_BOARD_COMMAND;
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

static int get_feedback(int *angle, int *velocity, unsigned *error) {
    ZCAN_FD_MSG frames[CAPACITY];
    for (int window = 0; window < 8; ++window) {
        unsigned count = VCI_ReceiveFD(MINI, INDEX, PORT, frames, CAPACITY, 100);
        if (count > CAPACITY) {
            return 0;
        }
        for (unsigned i = 0; i < count; ++i) {
            ZCAN_FD_MSG *frame = &frames[i];
            if (!frame->hdr.inf.err && !frame->hdr.inf.tx &&
                frame->hdr.id == MIDDLE_BOARD_FEEDBACK && frame->hdr.len >= 48) {
                *angle = read_i16(&frame->dat[14]);
                *velocity = read_i16(&frame->dat[8]);
                *error = frame->dat[47];
                printf("MCP raw encoder=%u, current=%d mA\n",
                       (unsigned)(frame->dat[44] | (frame->dat[45] << 8)),
                       read_i16(&frame->dat[6]));
                return 1;
            }
        }
    }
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


    int before, velocity;
    unsigned error;
    result = 4;
    if (!send_frame(-1) || !get_feedback(&before, &velocity, &error)) {
        fputs("Aborted before motion: no middle MCP feedback\n", stderr);
        goto reset_channel;
    }
    printf("Before: %.2f deg, velocity %d, error 0x%02x\n",
           before / 100.0, velocity, error);
    if (error || velocity || before < -50 || before > 1000) {
        fputs("Aborted before motion: unexpected starting pose, movement, or motor error\n", stderr);
        goto reset_channel;
    }
    int target = before + TARGET_DELTA;
    if (!send_frame(target)) {
        fputs("Motion submission failed; no retry\n", stderr);
        goto reset_channel;
    }
    printf("Single motion frame submitted: target %.2f deg\n", target / 100.0);
    for (int sample = 0; sample < 3; ++sample) {
        nanosleep(&(struct timespec){.tv_nsec = 450000000}, NULL);
        int angle;
        if (!send_frame(-1) || !get_feedback(&angle, &velocity, &error)) {
            fputs("Post-command feedback unavailable\n", stderr);
            break;
        }
        printf("After %d: %.2f deg, delta %+.2f deg, velocity %d, error 0x%02x\n",
               sample + 1, angle / 100.0, (angle - before) / 100.0, velocity, error);
        if (error) {
            result = 4;
            break;
        }
        if (angle - before >= 50) {
            result = 0;
        }
    }

reset_channel:
    VCI_ResetCAN(MINI, INDEX, PORT);
close_device:
    VCI_CloseDevice(MINI, INDEX);
    return result;
}
