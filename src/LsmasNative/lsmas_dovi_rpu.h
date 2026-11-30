#pragma once

#include "lsmas_native.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct lsmas_dovi_rpu_state lsmas_dovi_rpu_state;

/* Own one state per stream and feed it in presentation order. */
lsmas_dovi_rpu_state *lsmas_dovi_rpu_create( void );
void lsmas_dovi_rpu_free( lsmas_dovi_rpu_state *state );

/* nal includes the two-byte HEVC UNSPEC62 header. On success, out owns a
 * value copy. valid requires a BL-only mapping and effective color metadata.
 * On failure, return a negative value, clear out and retain the prior state. */
int lsmas_dovi_rpu_parse( lsmas_dovi_rpu_state *state, const uint8_t *nal, size_t size,
                          lsmas_dovi_metadata_t *out );

#ifdef __cplusplus
}
#endif
