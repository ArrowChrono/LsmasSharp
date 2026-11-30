#include "lsmas_dovi_rpu.h"

#include <libdovi/rpu_parser.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

/* RPU mapping IDs and DM metadata IDs each occupy their own [0, 15] space. */
enum { DOVI_ID_COUNT = 16 };

typedef struct
{
    uint8_t bl_depth, el_depth, vdr_depth;
    uint8_t coefficient_type, log2_denom;
} mapping_format;

typedef struct
{
    mapping_format format;
    lsmas_dovi_reshape_component_t comp[3];
} mapping_slot;

typedef struct
{
    int offset_denom;
    uint32_t offset[3];
    int16_t ycc_to_rgb[9], rgb_to_lms[9];
    uint16_t min_pq, max_pq;
    bool has_l1;
    DoviExtMetadataBlockLevel1 l1;
} dm_slot;

struct lsmas_dovi_rpu_state
{
    mapping_slot mapping[DOVI_ID_COUNT];
    dm_slot dm[DOVI_ID_COUNT];
    const dm_slot *last_dm;
};

/* The libdovi C ABI gives each dimension a separate pointer and length. */
#define HAS_DATA(buf, count) ((buf).len == (count) && (buf).data != NULL)
#define HAS_ROWS(buf, count) ((buf).len == (count) && (buf).list != NULL)

static int copy_coefficients( float *dst, size_t count, const DoviI64Data *integer,
                              const DoviU64Data *value, mapping_format format )
{
    if( !value || !HAS_DATA( *value, count ) )
        return -1;
    if( format.coefficient_type == 1 )
    {
        /* Here the unsigned field carries the IEEE binary32 bit pattern. */
        for( size_t i = 0; i < count; i++ )
        {
            uint32_t bits = (uint32_t)value->data[i];
            if( value->data[i] > UINT32_MAX || (bits & 0x7f800000) == 0x7f800000 )
                return -1;
            memcpy( &dst[i], &bits, sizeof(bits) );
        }
    }
    else
    {
        uint64_t denominator = UINT64_C(1) << format.log2_denom;
        if( !integer || !HAS_DATA( *integer, count ) )
            return -1;
        for( size_t i = 0; i < count; i++ )
        {
            if( value->data[i] >= denominator )
                return -1;
            dst[i] = (float)((double)integer->data[i] + (double)value->data[i] / (double)denominator);
        }
    }
    return 0;
}

static int copy_polynomial( lsmas_dovi_reshape_component_t *dst, const DoviPolynomialCurve *poly,
                            size_t pieces, mapping_format format )
{
    if( !poly || !HAS_DATA( poly->poly_order_minus1, pieces ) || !HAS_DATA( poly->linear_interp_flag, pieces )
        || !HAS_ROWS( poly->poly_coef_int, pieces ) || !HAS_ROWS( poly->poly_coef, pieces ) )
        return -1;
    for( size_t i = 0; i < pieces; i++ )
    {
        if( poly->poly_order_minus1.data[i] > 1 || poly->linear_interp_flag.data[i] )
            return -1;
        size_t coeffs = (size_t)poly->poly_order_minus1.data[i] + 2;
        if( copy_coefficients( dst->poly_coeffs[i], coeffs, poly->poly_coef_int.list[i],
                               poly->poly_coef.list[i], format ) < 0 )
            return -1;
    }
    return 0;
}

static int copy_mmr( lsmas_dovi_reshape_component_t *dst, const DoviMMRCurve *mmr,
                     size_t pieces, mapping_format format )
{
    if( !mmr || !HAS_DATA( mmr->mmr_order_minus1, pieces ) || !HAS_ROWS( mmr->mmr_coef_int, pieces )
        || !HAS_ROWS( mmr->mmr_coef, pieces )
        || copy_coefficients( dst->mmr_constant, pieces, &mmr->mmr_constant_int, &mmr->mmr_constant, format ) < 0 )
        return -1;
    for( size_t i = 0; i < pieces; i++ )
    {
        size_t order = (size_t)mmr->mmr_order_minus1.data[i] + 1;
        const DoviI64Data2D *integer = mmr->mmr_coef_int.list[i];
        const DoviU64Data2D *value = mmr->mmr_coef.list[i];
        if( order > 3 || !integer || !HAS_ROWS( *integer, order ) || !value || !HAS_ROWS( *value, order ) )
            return -1;
        dst->method[i] = 1;
        dst->mmr_order[i] = (uint8_t)order;
        for( size_t j = 0; j < order; j++ )
            if( copy_coefficients( dst->mmr_coeffs[i][j], 7, integer->list[j], value->list[j], format ) < 0 )
                return -1;
    }
    return 0;
}

static int copy_mapping( mapping_slot *dst, const DoviRpuDataMapping *src, mapping_format format )
{
    unsigned max_pivot = (1u << format.bl_depth) - 1u;
    float scale = 1.0f / (float)max_pivot;
    dst->format = format;
    for( size_t c = 0; c < 3; c++ )
    {
        const DoviReshapingCurve *curve = &src->curves[c];
        lsmas_dovi_reshape_component_t *comp = &dst->comp[c];
        size_t count = curve->pivots.len;
        if( count < 2 || count > 9 || curve->num_pivots_minus2 != count - 2 || !curve->pivots.data )
            return -1;
        comp->num_pivots = (uint8_t)count;
        unsigned pivot = 0;
        for( size_t i = 0; i < count; i++ )
        {
            pivot += curve->pivots.data[i];
            if( pivot > max_pivot )
                return -1;
            comp->pivots[i] = (float)pivot * scale;
        }
        /* libdovi reports one method per component. Mixed pieces cannot be
         * reconstructed from this ABI when both method arrays are present. */
        if( curve->mapping_idc == 0 && !curve->mmr )
        {
            if( copy_polynomial( comp, curve->polynomial, count - 1, format ) < 0 )
                return -1;
        }
        else if( curve->mapping_idc == 1 && !curve->polynomial )
        {
            if( copy_mmr( comp, curve->mmr, count - 1, format ) < 0 )
                return -1;
        }
        else
            return -1;
    }
    return 0;
}

static dm_slot full_dm( const DoviVdrDmData *d, uint8_t profile )
{
    dm_slot dm = {
        .offset_denom = profile == 4 ? 1 << 30 : 1 << 28,
        .offset = { d->ycc_to_rgb_offset0, d->ycc_to_rgb_offset1, d->ycc_to_rgb_offset2 },
        .ycc_to_rgb = { d->ycc_to_rgb_coef0, d->ycc_to_rgb_coef1, d->ycc_to_rgb_coef2,
                        d->ycc_to_rgb_coef3, d->ycc_to_rgb_coef4, d->ycc_to_rgb_coef5,
                        d->ycc_to_rgb_coef6, d->ycc_to_rgb_coef7, d->ycc_to_rgb_coef8 },
        .rgb_to_lms = { d->rgb_to_lms_coef0, d->rgb_to_lms_coef1, d->rgb_to_lms_coef2,
                        d->rgb_to_lms_coef3, d->rgb_to_lms_coef4, d->rgb_to_lms_coef5,
                        d->rgb_to_lms_coef6, d->rgb_to_lms_coef7, d->rgb_to_lms_coef8 },
        .min_pq = d->source_min_pq,
        .max_pq = d->source_max_pq,
    };
    return dm;
}

static int apply_rpu( lsmas_dovi_rpu_state *state, const DoviRpuDataHeader *h,
                      const DoviRpuDataMapping *mapping, const DoviVdrDmData *dm, lsmas_dovi_metadata_t *out )
{
    uint8_t dm_compression = h->reserved_zero_3bits;
    if( h->bl_bit_depth_minus8 > 8 || h->el_bit_depth_minus8 > 8 || h->vdr_bit_depth_minus8 > 8
        || h->coefficient_data_type > 1 || h->coefficient_log2_denom > 32
        || dm_compression > 1 || (dm_compression && !h->vdr_dm_metadata_present_flag) )
        return -1;
    mapping_format format = {
        (uint8_t)(8 + h->bl_bit_depth_minus8), (uint8_t)(8 + h->el_bit_depth_minus8),
        (uint8_t)(8 + h->vdr_bit_depth_minus8), h->coefficient_data_type,
        h->coefficient_data_type == 1 ? 32 : (uint8_t)h->coefficient_log2_denom,
    };
    mapping_slot new_mapping = { 0 };
    const mapping_slot *effective_mapping = &new_mapping;
    if( h->use_prev_vdr_rpu_flag )
    {
        if( h->prev_vdr_rpu_id >= DOVI_ID_COUNT )
            return -1;
        effective_mapping = &state->mapping[h->prev_vdr_rpu_id];
        mapping_format old = effective_mapping->format;
        if( old.bl_depth != format.bl_depth || old.el_depth != format.el_depth || old.vdr_depth != format.vdr_depth
            || old.coefficient_type != format.coefficient_type || old.log2_denom != format.log2_denom )
            return -1;
    }
    else if( !mapping || mapping->vdr_rpu_id >= DOVI_ID_COUNT || copy_mapping( &new_mapping, mapping, format ) < 0 )
        return -1;

    if( h->vdr_dm_metadata_present_flag )
    {
        dm_slot new_dm;
        if( !dm || dm->affected_dm_metadata_id >= DOVI_ID_COUNT || dm->current_dm_metadata_id >= DOVI_ID_COUNT )
            return -1;
        if( dm->compressed )
        {
            new_dm = state->dm[dm->affected_dm_metadata_id];
            if( !new_dm.offset_denom )
                return -1;
        }
        else
            new_dm = full_dm( dm, h->guessed_profile );
        if( dm->dm_data.level1 )
        {
            new_dm.l1 = *dm->dm_data.level1;
            new_dm.has_l1 = true;
        }
        /* Both references and all curves are resolved before either slot changes. */
        state->dm[dm->current_dm_metadata_id] = new_dm;
        state->last_dm = &state->dm[dm->current_dm_metadata_id];
    }
    if( mapping )
        state->mapping[mapping->vdr_rpu_id] = new_mapping;

    const dm_slot *effective_dm = state->last_dm;
    out->disable_residual_flag = h->disable_residual_flag;
    out->bl_bit_depth = format.bl_depth;
    out->coefficient_log2_denom = format.log2_denom;
    if( !h->disable_residual_flag || !effective_dm )
        return 0;

    out->valid = 1;
    memcpy( out->comp, effective_mapping->comp, sizeof(out->comp) );
    for( size_t i = 0; i < 3; i++ )
        out->nonlinear_offset[i] = (float)effective_dm->offset[i] / (float)effective_dm->offset_denom;
    for( size_t i = 0; i < 9; i++ )
    {
        out->nonlinear[i] = (float)effective_dm->ycc_to_rgb[i] / 8192.0f;
        out->linear[i] = (float)effective_dm->rgb_to_lms[i] / 16384.0f;
    }
    out->source_min_pq = (float)effective_dm->min_pq / 4095.0f;
    out->source_max_pq = (float)effective_dm->max_pq / 4095.0f;
    out->has_l1 = effective_dm->has_l1;
    out->max_pq_y = (float)effective_dm->l1.max_pq / 4095.0f;
    out->avg_pq_y = (float)effective_dm->l1.avg_pq / 4095.0f;
    return 0;
}

lsmas_dovi_rpu_state *lsmas_dovi_rpu_create( void )
{
    return calloc( 1, sizeof(lsmas_dovi_rpu_state) );
}

void lsmas_dovi_rpu_free( lsmas_dovi_rpu_state *state )
{
    free( state );
}

int lsmas_dovi_rpu_parse( lsmas_dovi_rpu_state *state, const uint8_t *nal, size_t size, lsmas_dovi_metadata_t *out )
{
    if( !out )
        return -1;
    memset( out, 0, sizeof(*out) );
    if( !state || !nal || size < 3 || size > PTRDIFF_MAX || (nal[0] & 0xfe) != 0x7c
        || !(nal[1] & 7) || nal[2] != 0x19 )
        return -1;

    /* libdovi 3.4.0 accepts escaped payloads but requires 25 input bytes.
     * A previous-mapping RPU can be shorter. Trailing zeroes are discarded. */
    const uint8_t *payload = nal + 2;
    size_t length = size - 2;
    uint8_t padded[25] = { 0 };
    if( length < sizeof(padded) )
    {
        memcpy( padded, payload, length );
        payload = padded;
        length = sizeof(padded);
    }
    DoviRpuOpaque *rpu = dovi_parse_unspec62_nalu( payload, length );
    if( !rpu )
        return -1;
    int result = -1;
    const DoviRpuDataHeader *header = NULL;
    const DoviRpuDataMapping *mapping = NULL;
    const DoviVdrDmData *dm = NULL;
    if( !dovi_rpu_get_error( rpu ) && (header = dovi_rpu_get_header( rpu )) != NULL )
    {
        if( !header->use_prev_vdr_rpu_flag )
            mapping = dovi_rpu_get_data_mapping( rpu );
        if( header->vdr_dm_metadata_present_flag )
            dm = dovi_rpu_get_vdr_dm_data( rpu );
        result = apply_rpu( state, header, mapping, dm, out );
    }
    if( dm )
        dovi_rpu_free_vdr_dm_data( dm );
    if( mapping )
        dovi_rpu_free_data_mapping( mapping );
    if( header )
        dovi_rpu_free_header( header );
    dovi_rpu_free( rpu );
    return result;
}
