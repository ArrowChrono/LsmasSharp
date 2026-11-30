#include "lsmas_native.h"
#include "cpp_compat.h"
#include <libavformat/avformat.h>
#include <libavcodec/avcodec.h>
#include <libavutil/avstring.h>
#include <libavutil/dovi_meta.h>
#include <libavutil/random_seed.h>
#include <libswscale/swscale.h>
#include <libswresample/swresample.h>
#include "utils.h"
#include "progress.h"
#include "video_output.h"
#include "audio_output.h"
#include "lwlibav_dec.h"
#include "lwlibav_video.h"
#include "lwlibav_video_internal.h"
#include "lwlibav_audio.h"
#include "lwindex.h"
#include "osdep.h"
#ifndef XXH_STATIC_LINKING_ONLY
#define XXH_STATIC_LINKING_ONLY
#endif
#include "xxhash.h"
#include "lsmas_dovi_cache.h"
#include "lsmas_dovi_rpu.h"

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <io.h>
#include <sys/stat.h>
#else
#include <unistd.h>
#endif

/* Raw NALs are owned only until the L-SMASH index establishes presentation order. */
typedef struct {
    uint8_t *data;
    int size;
    int64_t pos;
} packet_rpu;

typedef struct {
    uint32_t map; /* one-based, zero for a picture without usable RPU syntax */
    int32_t has_l1;
    float min_pq, max_pq, peak, average;
} frame_entry;

/* Private little-endian cache for the native ABI. Bump the magic on any layout
   or interpretation change. The source identity comes from the validated LWI. */
typedef struct {
    char magic[8];
    int64_t size, mtime;
    uint64_t source_hash, order_hash;
    uint32_t stream, pictures;
} cache_key;

typedef struct {
    cache_key key;
    uint32_t maps, map_size;
    uint64_t checksum;
} cache_header;

_Static_assert(sizeof(cache_header) == 64 && sizeof(frame_entry) == 24 && sizeof(lsmas_dovi_metadata_t) == 2688,
               "update the private Dolby Vision cache layout");

struct lsmas_dovi_index {
    packet_rpu *packets;
    uint32_t packet_count, packet_capacity;
    frame_entry *frames;
    uint32_t frame_count;
    lsmas_dovi_metadata_t *maps;
    uint32_t map_count, map_capacity;
    uint32_t *slots; /* open-addressed mapping IDs, used only while building */
    size_t slot_count;
};

static void discard_packets( lsmas_dovi_index *index )
{
    for( uint32_t i = 0; i < index->packet_count; ++i )
        av_free( index->packets[i].data );
    av_freep( &index->packets );
    index->packet_capacity = index->packet_count = 0;
}

static void free_index( lsmas_dovi_index **owned )
{
    lsmas_dovi_index *index = *owned;
    if( index )
    {
        discard_packets( index );
        av_free( index->frames );
        av_free( index->maps );
        av_free( index->slots );
        av_freep( owned );
    }
}

void lsmas_dovi_close( lsmas_dovi_track *track )
{
    free_index( &track->index );
    av_free( track->cache_path );
    *track = (lsmas_dovi_track){ 0 };
}

static int hvcc_length_size( const uint8_t *extra, int size )
{
    return size >= 23 && extra && extra[0] == 1 ? (extra[21] & 3) + 1 : 0;
}

static size_t start_code( const uint8_t *p, size_t n, size_t offset )
{
    while( offset + 2 < n )
    {
        if( !p[offset] && !p[offset + 1] && p[offset + 2] == 1 )
            return offset;
        ++offset;
    }
    return n;
}

/* Length-prefixed MP4/MKV samples and Annex B access units each carry a
   complete UNSPEC62 NAL. Never associate a second RPU with the same picture. */
static int find_rpu( const AVPacket *pkt, int length_size, const uint8_t **nal, int *nal_size )
{
    *nal = NULL;
    *nal_size = 0;
    if( !pkt || pkt->size <= 0 || !pkt->data )
        return 0;
    const uint8_t *data = pkt->data;
    size_t size = (size_t)pkt->size;
    size_t at = length_size ? 0 : start_code( data, size, 0 );
    while( at < size )
    {
        size_t first, end;
        if( length_size )
        {
            if( size - at < (unsigned)length_size )
                return AVERROR_INVALIDDATA;
            uint32_t len = 0;
            for( int i = 0; i < length_size; ++i )
                len = (len << 8) | data[at++];
            if( !len || len > size - at )
                return AVERROR_INVALIDDATA;
            first = at;
            at = end = first + len;
        }
        else
        {
            first = at + 3;
            at = end = start_code( data, size, first );
            while( end > first && data[end - 1] == 0 )
                --end;
        }
        if( end - first >= 3 && (data[first] & 0xfe) == 0x7c && (data[first + 1] & 7) && data[first + 2] == 0x19 )
        {
            if( *nal )
                return AVERROR_INVALIDDATA;
            *nal = data + first;
            *nal_size = (int)(end - first);
        }
    }
    return *nal != NULL;
}

int lsmas_dovi_select( void *opaque, const AVStream *stream )
{
    lsmas_dovi_track *track = opaque;
    lsmas_dovi_close( track );
    track->inspected = 1;
    const AVCodecParameters *par = stream->codecpar;
    if( par->codec_id != AV_CODEC_ID_HEVC )
        return 0;
    int size = 0;
    const AVDOVIDecoderConfigurationRecord *conf = (const void *)av_stream_get_side_data( stream, AV_PKT_DATA_DOVI_CONF, &size );
    track->length_size = hvcc_length_size( par->extradata, par->extradata_size );
    if( conf && size >= (int)sizeof(*conf) )
    {
        if( !conf->rpu_present_flag )
            return 0;
        track->detected = 1;
    }
    return 1;
}

static void *grow_array( void *items, size_t item_size, uint32_t *capacity )
{
    if( *capacity > UINT32_MAX / 2 )
        return NULL;
    uint32_t next = *capacity ? *capacity * 2 : 16;
    void *grown = av_realloc_array( items, next, item_size );
    if( grown )
        *capacity = next;
    return grown;
}

int lsmas_dovi_collect( void *opaque, const AVPacket *pkt )
{
    lsmas_dovi_track *track = opaque;
    int extra_size = 0;
    const uint8_t *extra = av_packet_get_side_data( pkt, AV_PKT_DATA_NEW_EXTRADATA, &extra_size );
    if( extra )
        track->length_size = hvcc_length_size( extra, extra_size );
    const uint8_t *nal;
    int size;
    int rc = find_rpu( pkt, track->length_size, &nal, &size );
    if( !track->detected && rc != 1 )
    {
        if( track->leading_packets == UINT32_MAX )
            return AVERROR_INVALIDDATA;
        ++track->leading_packets;
        return 0;
    }
    track->detected = 1;
    lsmas_dovi_index *index = track->index;
    if( !index )
    {
        index = av_mallocz( sizeof(*index) );
        if( !index )
            return AVERROR(ENOMEM);
        track->index = index;
    }
    if( index->packet_count == index->packet_capacity )
    {
        packet_rpu *grown = grow_array( index->packets, sizeof(*grown), &index->packet_capacity );
        if( !grown )
            return AVERROR(ENOMEM);
        index->packets = grown;
    }
    packet_rpu item = { .size = rc < 0 ? -1 : size, .pos = pkt->pos };
    if( rc > 0 )
    {
        item.data = av_memdup( nal, size );
        if( !item.data )
            return AVERROR(ENOMEM);
    }
    index->packets[index->packet_count++] = item;
    return 0;
}

static size_t find_slot( const lsmas_dovi_index *index, const lsmas_dovi_metadata_t *map )
{
    size_t mask = index->slot_count - 1;
    size_t slot = (size_t)XXH64( map, sizeof(*map), 0 ) & mask;
    while( index->slots[slot] && memcmp( &index->maps[index->slots[slot] - 1], map, sizeof(*map) ) )
        slot = (slot + 1) & mask;
    return slot;
}

static int store_mapping( lsmas_dovi_index *index, lsmas_dovi_metadata_t *map, frame_entry *frame )
{
    frame->has_l1 = map->has_l1;
    frame->min_pq = map->source_min_pq;
    frame->max_pq = map->source_max_pq;
    frame->peak = map->max_pq_y;
    frame->average = map->avg_pq_y;
    map->has_l1 = 0;
    map->source_min_pq = map->source_max_pq = map->max_pq_y = map->avg_pq_y = 0;
    if( !index->slots || index->map_count >= index->slot_count / 2 )
    {
        size_t n = index->slot_count ? index->slot_count * 2 : 32;
        uint32_t *slots = av_calloc( n, sizeof(*slots) );
        if( !slots )
            return AVERROR(ENOMEM);
        av_free( index->slots );
        index->slots = slots;
        index->slot_count = n;
        for( uint32_t i = 0; i < index->map_count; ++i )
            slots[find_slot(index, &index->maps[i])] = i + 1;
    }
    size_t slot = find_slot( index, map );
    if( !index->slots[slot] )
    {
        if( index->map_count == index->map_capacity )
        {
            lsmas_dovi_metadata_t *grown = grow_array( index->maps, sizeof(*grown), &index->map_capacity );
            if( !grown )
                return AVERROR(ENOMEM);
            index->maps = grown;
        }
        index->maps[index->map_count++] = *map;
        index->slots[slot] = index->map_count;
    }
    frame->map = index->slots[slot];
    return 0;
}

static int resolve_frames( lsmas_dovi_index *index, uint32_t leading_packets, const lwlibav_video_decode_handler_t *video )
{
    if( leading_packets > video->frame_count || index->packet_count != video->frame_count - leading_packets )
        return AVERROR_INVALIDDATA;
    index->frames = av_calloc( video->frame_count, sizeof(*index->frames) );
    if( !index->frames )
        return AVERROR(ENOMEM);
    index->frame_count = video->frame_count;
    lsmas_dovi_rpu_state *state = NULL;
    int rc = 0, warned = 0;
    for( uint32_t i = 0; i < video->frame_count; ++i )
    {
        const video_frame_info_t *picture = &video->frame_list[i + 1];
        if( !picture->sample_number || picture->sample_number > video->frame_count )
        {
            rc = AVERROR_INVALIDDATA;
            break;
        }
        if( picture->sample_number <= leading_packets )
            continue;
        packet_rpu *rpu = &index->packets[picture->sample_number - leading_packets - 1];
        if( picture->file_offset >= 0 && rpu->pos >= 0 && picture->file_offset != rpu->pos )
        {
            rc = AVERROR_INVALIDDATA;
            break;
        }
        if( !rpu->size )
            continue;
        if( !state && !(state = lsmas_dovi_rpu_create()) )
        {
            rc = AVERROR(ENOMEM);
            break;
        }
        lsmas_dovi_metadata_t metadata = { 0 };
        if( rpu->size < 0 || lsmas_dovi_rpu_parse( state, rpu->data, (size_t)rpu->size, &metadata ) < 0 )
        {
            /* A damaged update can redefine an ID. Resume inheritance only from
               definitions after it; the base-layer frame is still decodable. */
            if( !warned )
            {
                av_log( NULL, AV_LOG_WARNING, "lsmasnative: invalid Dolby Vision RPU at picture %u\n", i + 1 );
                warned = 1;
            }
            lsmas_dovi_rpu_free( state );
            state = NULL;
        }
        else if( (rc = store_mapping( index, &metadata, &index->frames[i] )) < 0 )
            break;
        av_freep( &rpu->data );
    }
    if( state )
        lsmas_dovi_rpu_free( state );
    discard_packets( index );
    av_freep( &index->slots );
    index->slot_count = 0;
    return rc;
}

static uint64_t checksum( const lsmas_dovi_index *index )
{
    uint64_t hash = XXH64( index->frames, (size_t)index->frame_count * sizeof(*index->frames), 0 );
    return XXH64( index->maps, (size_t)index->map_count * sizeof(*index->maps), hash );
}

static int valid_map( const lsmas_dovi_metadata_t *map )
{
    if( map->valid != 0 && map->valid != 1 )
        return 0;
    if( !map->valid )
        return 1;
    if( map->disable_residual_flag != 1 || map->bl_bit_depth < 8 || map->bl_bit_depth > 16 )
        return 0;
    for( unsigned c = 0; c < 3; ++c )
    {
        const lsmas_dovi_reshape_component_t *curve = &map->comp[c];
        if( curve->num_pivots < 2 || curve->num_pivots > 9 )
            return 0;
        for( unsigned i = 0; i + 1 < curve->num_pivots; ++i )
            if( curve->method[i] > 1 || (curve->method[i] == 1 && (curve->mmr_order[i] < 1 || curve->mmr_order[i] > 3)) )
                return 0;
    }
    return 1;
}

/* A stale or truncated companion can be rebuilt without touching the LWI. */
static int read_cache( lsmas_dovi_index *index, const char *path, const cache_key *key )
{
    FILE *file = lw_fopen( path, "rb" );
    if( !file )
        return 0;
    cache_header header;
    int rc = 0;
    if( fread( &header, sizeof(header), 1, file ) != 1 || memcmp( &header.key, key, sizeof(*key) )
        || header.map_size != sizeof(*index->maps) || header.maps > key->pictures )
        goto done;
    uint64_t expected = sizeof(header) + (uint64_t)header.maps * sizeof(*index->maps) + (uint64_t)key->pictures * sizeof(*index->frames);
#ifdef _WIN32
    if( _fseeki64( file, 0, SEEK_END ) || _ftelli64( file ) != (int64_t)expected || _fseeki64( file, sizeof(header), SEEK_SET ) )
#else
    if( fseeko( file, 0, SEEK_END ) || ftello( file ) != (int64_t)expected || fseeko( file, sizeof(header), SEEK_SET ) )
#endif
        goto done;
    index->frames = av_malloc_array( key->pictures, sizeof(*index->frames) );
    index->maps = av_malloc_array( header.maps, sizeof(*index->maps) );
    if( !index->frames || (header.maps && !index->maps) )
    {
        rc = AVERROR(ENOMEM);
        goto done;
    }
    index->frame_count = key->pictures;
    index->map_count = header.maps;
    if( fread( index->frames, sizeof(*index->frames), key->pictures, file ) != key->pictures
        || (header.maps && fread( index->maps, sizeof(*index->maps), header.maps, file ) != header.maps)
        || header.checksum != checksum( index ) )
        goto done;
    for( uint32_t i = 0; i < index->frame_count; ++i )
        if( index->frames[i].map > header.maps )
            goto done;
    for( uint32_t i = 0; i < header.maps; ++i )
        if( !valid_map( &index->maps[i] ) )
            goto done;
    rc = 1;
done:
    fclose( file );
    if( rc != 1 )
    {
        av_freep( &index->maps );
        av_freep( &index->frames );
        index->map_count = index->frame_count = 0;
    }
    return rc;
}

static int write_contents( FILE *file, const lsmas_dovi_index *index, const cache_key *key )
{
    cache_header header = { *key, index->map_count, sizeof(*index->maps), checksum(index) };
    return fwrite( &header, sizeof(header), 1, file ) == 1
        && fwrite( index->frames, sizeof(*index->frames), index->frame_count, file ) == index->frame_count
        && (!index->map_count || fwrite( index->maps, sizeof(*index->maps), index->map_count, file ) == index->map_count);
}

static int publish_cache( const char *path, const lsmas_dovi_index *index, const cache_key *key )
{
    char *tmp = av_asprintf( "%s.%08" PRIx32 ".tmp", path, av_get_random_seed() );
    if( !tmp )
        return 0;
    int ok = 0;
#ifdef _WIN32
    wchar_t *temp_name = NULL, *final_name = NULL;
    if( !lw_string_to_wchar( CP_UTF8, tmp, &temp_name ) || !lw_string_to_wchar( CP_UTF8, path, &final_name ) )
        goto done;
    int fd = _wopen( temp_name, _O_CREAT | _O_EXCL | _O_WRONLY | _O_BINARY, _S_IREAD | _S_IWRITE );
#else
    int fd = open( tmp, O_CREAT | O_EXCL | O_WRONLY, 0666 );
#endif
    if( fd < 0 )
        goto done;
    FILE *file = fdopen( fd, "wb" );
    if( file )
    {
        ok = write_contents( file, index, key );
        if( fclose( file ) )
            ok = 0;
    }
    else
        close( fd );
#ifdef _WIN32
    if( ok )
        ok = !!MoveFileExW( temp_name, final_name, MOVEFILE_REPLACE_EXISTING );
    if( !ok )
        _wunlink( temp_name );
done:
    free( temp_name );
    free( final_name );
#else
    if( ok )
        ok = rename( tmp, path ) == 0;
    if( !ok )
        unlink( tmp );
done:
#endif
    av_free( tmp );
    return ok;
}

static char *companion_path( lwlibav_option_t *options )
{
    const char *path = options->index_file_path;
    size_t size = strlen( options->file_path );
    if( size >= 5 && !strcmp( options->file_path + size - 4, ".lwi" ) )
        path = options->file_path;
    char *owned = NULL;
    if( !path )
        path = owned = lwlibav_default_index_path( options );
    char *result = path ? av_asprintf( "%s.dovi", path ) : NULL;
    free( owned );
    return result;
}

static int scan_existing_media( lsmas_dovi_track *track, lwlibav_video_decode_handler_t *video,
                                const char *path, lsmas_progress_callback_t progress, void *userdata )
{
    const char *message = "Indexing Dolby Vision metadata";
    if( progress && progress( userdata, message, 0 ) )
        return AVERROR_EXIT;
    AVFormatContext *format = NULL;
    int rc = lsmas_dovi_open_input( &format, path, &video->lh );
    if( rc < 0 )
        goto done;
    if( (unsigned)video->stream_index >= format->nb_streams )
    {
        rc = AVERROR_INVALIDDATA;
        goto done;
    }
    const AVCodecParameters *par = format->streams[video->stream_index]->codecpar;
    track->length_size = hvcc_length_size( par->extradata, par->extradata_size );
    for( unsigned i = 0; i < format->nb_streams; ++i )
        if( i != (unsigned)video->stream_index )
            format->streams[i]->discard = AVDISCARD_ALL;
    AVPacket packet = { 0 };
    int previous_percent = 0;
    while( (rc = read_av_frame( format, &packet )) >= 0 )
    {
        if( packet.stream_index == video->stream_index )
            rc = lsmas_dovi_collect( track, &packet );
        av_packet_unref( &packet );
        if( rc < 0 )
            break;
        if( progress )
        {
            int percent = (int)(100ULL * track->index->packet_count / video->frame_count);
            if( percent != previous_percent && progress( userdata, message, percent ) )
            {
                rc = AVERROR_EXIT;
                break;
            }
            previous_percent = percent;
        }
    }
    if( rc == AVERROR_EOF )
        rc = 0;
done:
    avformat_close_input( &format );
    return rc;
}

static int probe_decode_packet( void *opaque, const AVCodecContext *decoder, const AVPacket *packet )
{
    lsmas_dovi_track *track = opaque;
    int extra_size = 0;
    const uint8_t *extra = av_packet_get_side_data( packet, AV_PKT_DATA_NEW_EXTRADATA, &extra_size );
    int length_size = extra ? hvcc_length_size( extra, extra_size )
                            : hvcc_length_size( decoder->extradata, decoder->extradata_size );
    const uint8_t *nal;
    int size;
    track->detected = find_rpu( packet, length_size, &nal, &size ) == 1;
    return track->detected;
}

int lsmas_dovi_setup( lsmas_dovi_track *track, lwlibav_video_decode_handler_t *video, lwlibav_option_t *options )
{
    if( track->inspected )
    {
        if( !track->detected ) /* A fresh LWI already examined the selected stream to EOF. */
            return 0;
    }
    else
    {
        const AVStream *stream = video->format->streams[video->stream_index];
        if( !lsmas_dovi_select( track, stream ) )
            return 0;
        if( !track->detected )
        {
            /* A stock LWI does not record RPUs. Probe only packets already needed by the decoder. */
            video->packet_observer = track;
            video->probe_packet = probe_decode_packet;
        }
    }
    if( !options->no_create_index )
    {
        track->cache_path = companion_path( options );
        if( !track->cache_path )
            return AVERROR(ENOMEM);
        track->source_size = options->source_size;
        track->source_mtime = options->source_mtime;
        track->source_hash = options->source_hash;
    }
    return 0;
}

int lsmas_dovi_prepare( lsmas_dovi_track *track, lwlibav_video_decode_handler_t *video, const char *media_path,
                        lsmas_progress_callback_t progress, void *userdata )
{
    if( !track->detected || (track->index && track->index->frames) )
        return 0;
    if( !video->frame_count || !video->frame_list )
        return AVERROR_INVALIDDATA;
    cache_key key = { "LSDOVI01", track->source_size, track->source_mtime, track->source_hash,
                      0, (uint32_t)video->stream_index, video->frame_count };
    const char *path = track->cache_path;
    if( path )
    {
        XXH64_state_t order;
        XXH64_reset( &order, 0 );
        for( uint32_t i = 0; i < video->frame_count; ++i )
            XXH64_update( &order, &video->frame_list[i + 1].sample_number, sizeof(uint32_t) );
        key.order_hash = XXH64_digest( &order );
    }
    lsmas_dovi_index *index = track->index;
    int rc = 0;
    if( !index )
    {
        index = av_mallocz( sizeof(*index) );
        if( !index )
            return AVERROR(ENOMEM);
        track->index = index;
        if( path )
            rc = read_cache( index, path, &key );
        if( rc == 1 )
            return 0;
        if( rc == 0 )
            rc = scan_existing_media( track, video, media_path, progress, userdata );
    }
    if( rc >= 0 )
        rc = resolve_frames( index, track->leading_packets, video );
    if( rc < 0 )
    {
        /* A retry after cancellation or a read error must start at packet zero. */
        free_index( &track->index );
        track->leading_packets = 0;
    }
    else if( path && !publish_cache( path, index, &key ) )
        av_log( NULL, AV_LOG_WARNING, "lsmasnative: could not persist Dolby Vision cache; using in-memory metadata\n" );
    return rc;
}

int lsmas_dovi_copy_frame( const lsmas_dovi_index *index, uint32_t picture, lsmas_dovi_metadata_t **out )
{
    if( !picture || picture > index->frame_count )
        return AVERROR_INVALIDDATA;
    const frame_entry *entry = &index->frames[picture - 1];
    if( !entry->map )
        return 0;
    lsmas_dovi_metadata_t *result = av_memdup( &index->maps[entry->map - 1], sizeof(*result) );
    if( !result )
        return AVERROR(ENOMEM);
    result->has_l1 = entry->has_l1;
    result->source_min_pq = entry->min_pq;
    result->source_max_pq = entry->max_pq;
    result->max_pq_y = entry->peak;
    result->avg_pq_y = entry->average;
    *out = result;
    return 0;
}
