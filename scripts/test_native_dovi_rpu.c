/* Link this test with lsmas_dovi_rpu.c and libdovi 3.4.0. */
#include "lsmas_dovi_rpu.h"
#include <stdio.h>

/* Complete HEVC NALs with CRCs. The full P5 DM base uses the matrices and
 * source PQ values of the dee p5_bt2020_prev_mapping_2f fixture. The smaller
 * RPUs vary the referenced IDs, the linear gain and the presence of L1. */
static const uint8_t first[] =
    "\x7c\x01\x19\x08\x09\x00\x40\x61\xb6\x50\x63\x70\x03\xff\x80\x1f\xfc\x00\xff\xfd"
    "\x00\x00\x03\x00\x80\x00\x00\x68\x00\x00\x04\x00\x00\x03\x03\x40\x00\x00\x20\x00"
    "\x00\x12\x22\x00\x00\x31\xf0\x69\x12\x00\x0f\xc5\xb0\x44\x32\x00\x00\x10\xbe\xa5"
    "\x70\x00\x00\x03\x00\x00\x80\x00\x00\x03\x00\x80\x00\x00\x04\x2b\x9f\xea\x3f\xea"
    "\x3f\xea\x34\x2b\x9f\xea\x3f\xea\x3f\xea\x34\x2b\x9f\xff\xf0\x00\x00\x03\x00\x00"
    "\x03\x00\x00\x03\x00\x06\x42\x00\xf8\x0e\x15\x20\x30\x08\x00\x60\xe2\x58\x00\x78"
    "\x63\xff\x03\x80";
static const uint8_t second[] =
    "\x7c\x01\x19\x08\x09\x00\x40\x61\xb6\x50\x41\x5c\x00\xff\xe0\x07\xff\x00\x3f\xff"
    "\x40\x00\x00\x10\x00\x00\x06\x80\x00\x00\x20\x00\x00\x0d\x00\x00\x03\x00\x40\x00"
    "\x00\x03\x00\xbe\x05\x48\x79\x80";
static const uint8_t override[] =
    "\x7c\x01\x19\x08\x09\x00\x40\x61\xb6\x51\x73\x10\xa9\x00\x30\x08\x00\x4b\x01\xc2"
    "\x00\xc8\x12\x43\x98\x80";
static const uint8_t inherit[] =
    "\x7c\x01\x19\x08\x09\x00\x40\x61\xb6\x51\x71\x44\x3a\x80\xde\xf8\x3d\x52\x80";
static const uint8_t use_override[] =
    "\x7c\x01\x19\x08\x09\x00\x40\x61\xb6\x51\x73\x14\xea\xe5\x61\xb8\x7e\x80";
static const uint8_t no_dm[] =
    "\x7c\x01\x19\x08\x09\x00\x40\x61\xb6\x50\x53\x00\x24\x36\x68\x38\x80";
static const uint8_t bad_dm[] =
    "\x7c\x01\x19\x08\x09\x00\x40\x61\xb6\x51\x63\x70\x03\xff\x80\x1f\xfc\x00\xff\xfd"
    "\x00\x00\x03\x00\x60\x00\x00\x1a\x00\x00\x03\x00\xc0\x00\x00\x34\x00\x00\x03\x01"
    "\x80\x00\x00\x08\x2a\x80\xc4\x78\x51\xe3\x80";
static const uint8_t compressed_without_dm[] =
    "\x7c\x01\x19\x08\x09\x00\x40\x61\xb6\x51\x53\x00\x25\xee\xc4\xbf\x80";
static const uint8_t wrong_context[] =
    "\x7c\x01\x19\x08\x09\x00\x40\x5d\xb6\x50\x53\x00\xc5\x9c\xe3\x1e\x80";
static const uint8_t fresh_dm[] =
    "\x7c\x01\x19\x08\x09\x00\x40\x61\xb6\x50\x73\x4a\x88\x00\x00\xc7\xc1\xa4\x48\x00"
    "\x3f\x16\xc1\x10\xc8\x00\x00\x42\xfa\x95\xc0\x00\x00\x03\x00\x02\x00\x00\x03\x00"
    "\x02\x00\x00\x03\x00\x10\xae\x7f\xa8\xff\xa8\xff\xa8\xd0\xae\x7f\xa8\xff\xa8\xff"
    "\xa8\xd0\xae\x7f\xff\xc0\x00\x00\x03\x00\x00\x03\x00\x00\x03\x00\x19\x08\x03\xe0"
    "\x38\x55\x2a\x41\xdf\xa7\x80";

#define CHECK(expr) do { \
    if( !(expr) ) { \
        fprintf( stderr, "line %d failed: %s\n", __LINE__, #expr ); \
        return 1; \
    } \
} while( 0 )
#define PARSE(packet) lsmas_dovi_rpu_parse( state, packet, sizeof(packet) - 1, &out )

int main( void )
{
    lsmas_dovi_rpu_state *state = lsmas_dovi_rpu_create();
    lsmas_dovi_metadata_t out;
    CHECK( state );
    CHECK( PARSE( override ) < 0 );
    CHECK( out.valid == 0 );

    /* A local mapping without any color history is usable by later frames. */
    CHECK( PARSE( second ) == 0 && out.valid == 0 && out.disable_residual_flag == 1 );
    CHECK( PARSE( first ) == 0 && out.valid == 1 && out.bl_bit_depth == 10 && out.coefficient_log2_denom == 23 );
    CHECK( out.has_l1 && out.avg_pq_y == 1200 / 4095.0f && out.max_pq_y == 3100 / 4095.0f );
    CHECK( out.comp[0].poly_coeffs[0][1] == 1.0f );
    CHECK( out.nonlinear[2] == 1681 / 8192.0f && out.linear[0] == 17081 / 16384.0f );

    /* Reference mapping 5 and create DM 4 from DM 3 with new L1. */
    CHECK( PARSE( override ) == 0 && out.valid && out.has_l1 );
    CHECK( out.avg_pq_y == 900 / 4095.0f && out.max_pq_y == 2400 / 4095.0f );
    CHECK( out.source_max_pq == 3079 / 4095.0f && out.nonlinear_offset[1] == 0.5f );

    /* Reuse older mapping 9 and DM 3, although mapping 5 and DM 4 were last. */
    CHECK( PARSE( inherit ) == 0 && out.valid && out.comp[0].poly_coeffs[0][1] == 2.0f );
    CHECK( out.has_l1 && out.avg_pq_y == 1200 / 4095.0f );
    CHECK( PARSE( use_override ) == 0 && out.has_l1 && out.avg_pq_y == 900 / 4095.0f );

    /* This frame proposes gain 3 for mapping 5, then references missing DM 7. */
    CHECK( PARSE( bad_dm ) < 0 && out.valid == 0 );
    CHECK( PARSE( wrong_context ) < 0 );
    CHECK( PARSE( compressed_without_dm ) < 0 );
    CHECK( lsmas_dovi_rpu_parse( state, first, sizeof(first) - 2, &out ) < 0 );
    CHECK( PARSE( no_dm ) == 0 && out.valid && out.comp[0].poly_coeffs[0][1] == 1.0f );
    CHECK( out.has_l1 && out.avg_pq_y == 900 / 4095.0f );

    /* A full DM replacement clears the old L1 even for an existing DM ID. */
    CHECK( PARSE( fresh_dm ) == 0 && out.valid && !out.has_l1 && out.avg_pq_y == 0.0f );
    CHECK( PARSE( use_override ) == 0 && out.valid && !out.has_l1 && out.max_pq_y == 0.0f );
    lsmas_dovi_rpu_free( state );
    return 0;
}
