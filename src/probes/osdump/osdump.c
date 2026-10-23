/* Dumps OS code ranges to /documents/osdump_out.tns so the host can disassemble
 * them (CX II CAS 6.2.0.333 and 6.4.0.74).  Runs entirely in main(): no task,
 * no NavNet, it only reads OS code and writes one file.  Each range is
 * written as a 8-byte header (start, length, both little endian) followed by
 * the raw bytes.
 *
 * The 6.4.0.74 ranges are the 6.2.0.333 ones moved by the offsets the Ndless
 * symbol maps show for the neighbouring functions (TCC_* +0xC8, TCT_* +0xD0,
 * usbd_delay_ms +0xD0), widened so a guess that is off still lands inside. */
#include <os.h>
#include <stdint.h>
#include <stdio.h>

extern unsigned int nl_osid(void);

static const uint32_t ranges_6_2_0_333[][2] = {
    {0x1048A300u, 0x400u},  /* usbd_delay_ms at 0x1048A464 */
    {0x10429800u, 0x1200u}, /* TCC_* incl. Create 0x1042A8C8 */
    {0x1042BC00u, 0x800u},  /* TCT_* control / protect */
    {0x103A5E00u, 0xA00u},  /* QUC_Receive/Send_To_Queue */
    {0x100BAC00u, 0x100u},  /* TI_NN_Read 0x100BAC30, TI_NN_Write 0x100BAC58 */
};

static const uint32_t ranges_6_4_0_74[][2] = {
    {0x1048A300u, 0x600u},  /* usbd_delay_ms at 0x1048A534 */
    {0x10429800u, 0x1400u}, /* TCC_* incl. Create 0x1042A990, Sleep ~0x1042A28C */
    {0x1042BC00u, 0x900u},  /* TCT_* incl. Local_Control_Interrupts 0x1042BD70 */
    {0x100BAB00u, 0x200u},  /* TI_NN_Read 0x100BAC24, TI_NN_Write 0x100BAC4C */
};

static int dump(const uint32_t (*ranges)[2], unsigned count) {
    FILE *f = fopen("/documents/osdump_out.tns", "wb");
    if (!f) return 1;
    for (unsigned i = 0; i < count; ++i) {
        uint32_t header[2] = {ranges[i][0], ranges[i][1]};
        fwrite(header, sizeof(header), 1, f);
        fwrite((const void *)(uintptr_t)ranges[i][0], 1, ranges[i][1], f);
    }
    fclose(f);
    return 0;
}

int main(void) {
    switch (nl_osid()) {
    case 46u:
        return dump(ranges_6_2_0_333, sizeof(ranges_6_2_0_333) / sizeof(ranges_6_2_0_333[0]));
    case 49u:
        return dump(ranges_6_4_0_74, sizeof(ranges_6_4_0_74) / sizeof(ranges_6_4_0_74[0]));
    default:
        return 1;
    }
}
