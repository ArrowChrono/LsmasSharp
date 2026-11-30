#pragma once

/* Private Akarin interface. Include after the L-SMASH-Works handler headers. */
typedef struct lsmas_dovi_index lsmas_dovi_index;
typedef struct {
    lsmas_dovi_index *index;
    int inspected;
} lsmas_dovi_track;

int lsmas_dovi_open_input( AVFormatContext **format, const char *path, lw_log_handler_t *log );
int lsmas_dovi_select( void *opaque, const AVStream *stream, const AVPacket *first );
int lsmas_dovi_collect( void *opaque, const AVPacket *packet );
int lsmas_dovi_prepare( lsmas_dovi_track *track, lwlibav_video_decode_handler_t *video,
                        const char *media_path, lwlibav_option_t *options,
                        lsmas_progress_callback_t progress, void *userdata );
int lsmas_dovi_copy_frame( const lsmas_dovi_index *index, uint32_t picture, lsmas_dovi_metadata_t **out );
void lsmas_dovi_close( lsmas_dovi_track *track );
