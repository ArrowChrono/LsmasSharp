/* Exercise the installed header, AVFrame ABI and decoder using a seekable 4 s
 * 160x96 YUV420P + 48 kHz mono clip and FFmpeg's independent raw decode. */
#include <lsmas_native.h>
#include <libavutil/frame.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(expr) do { if (!(expr)) { \
    fprintf(stderr, "%s:%d: %s failed (%s)\n", __FILE__, __LINE__, #expr, error ? error : "no diagnostic"); \
    goto done; \
} } while (0)

int main(int argc, char **argv)
{
    if (argc < 3 || argc > 4) {
        fprintf(stderr, "usage: %s VIDEO REFERENCE.yuv [DECODER]\n", argv[0]);
        return 2;
    }
    enum { W = 160, H = 96, FRAME_BYTES = W * H * 3 / 2 };
    lsmas_video_open_options_t v = { .stream_index = -1, .threads = 2, .seek_threshold = 10,
        .fpsden = 1, .soft_reset = 1, .decoder = argv[3] };
    lsmas_audio_open_options_t a = { .stream_index = -1, .threads = 1, .sample_format = LSMAS_AUDIO_S16 };
    int result = 1;
    char *error = NULL;
    FILE *ref = fopen(argv[2], "rb");
    lsmas_handle_t *handle = NULL;
    lsmas_video_frame_t *frame = NULL, *held = NULL;
    lsmas_video_info_t video;
    lsmas_audio_info_t audio;
    CHECK(ref && lsmas_get_api_version() == LSMAS_NATIVE_API_VERSION);
    handle = lsmas_av_open_utf8(argv[1], &v, &a, &error);
    CHECK(handle && !error);
    CHECK(lsmas_video_get_info(handle, &video, &error) == 0);
    CHECK(video.width == W && video.height == H && video.num_frames == 96);
    CHECK(lsmas_audio_get_info(handle, &audio, &error) == 0);
    CHECK(audio.channels == 1 && audio.sample_rate == 48000 && audio.bytes_per_sample == 2);
    int16_t pcm[1024];
    CHECK(lsmas_audio_get_samples(handle, pcm, 48000, 1024, &error) == 1024);
    int peak = 0;
    for (int i = 0; i < 1024; ++i)
        if (abs(pcm[i]) > peak) peak = abs(pcm[i]);
    CHECK(peak > 100);
    uint8_t expected[FRAME_BYTES], pixels[W * H * 4];
    const int seeks[] = {0, 73, 7, 95, 0};
    for (size_t i = 0; i < sizeof(seeks) / sizeof(seeks[0]); ++i) {
        int n = seeks[i];
        CHECK(!fseek(ref, n * FRAME_BYTES, SEEK_SET));
        CHECK(fread(expected, 1, FRAME_BYTES, ref) == FRAME_BYTES);
        CHECK(lsmas_video_seek_frame(handle, n, &error) == 0);
        CHECK(lsmas_video_acquire_avframe(handle, n, &frame, &error) == 0 && frame);
        const AVFrame *av = lsmas_video_frame_get_avframe(frame);
        CHECK(av && av->width == W && av->height == H && av->format == AV_PIX_FMT_YUV420P);
        const uint8_t *reference = expected;
        for (int p = 0; p < 3; ++p) {
            const uint8_t *data;
            int32_t stride, width, height;
            CHECK(lsmas_video_frame_get_plane(frame, p, &data, &stride, &width, &height, &error) == 0);
            CHECK(data == av->data[p] && stride == av->linesize[p]);
            CHECK(width == (p ? W/2 : W) && height == (p ? H/2 : H));
            for (int y = 0; y < height; ++y, reference += width)
                CHECK(!memcmp(data + y * stride, reference, width));
        }
        for (int format = LSMAS_VIDEO_FRAME_OUTPUT_NATIVE; format <= LSMAS_VIDEO_FRAME_OUTPUT_YUV420P8; ++format) {
            lsmas_video_frame_buffer_layout_t layout;
            int64_t bytes = lsmas_video_get_frame(handle, n, format, NULL, 0, &layout, &error);
            CHECK(bytes > 0 && bytes <= (int64_t)sizeof(pixels) && layout.required_bytes == bytes);
            CHECK(lsmas_video_get_frame(handle, n, format, pixels, 0, &layout, &error) == bytes);
            if (format == LSMAS_VIDEO_FRAME_OUTPUT_NATIVE || format == LSMAS_VIDEO_FRAME_OUTPUT_YUV420P8)
                CHECK(bytes == FRAME_BYTES && !memcmp(pixels, expected, FRAME_BYTES));
        }
        if (!held)
            held = frame;
        else
            lsmas_video_release_frame(frame);
        frame = NULL;
    }
    lsmas_av_close(handle);
    handle = NULL;
    /* Retaining the wrapper must keep the original pixels alive through seeks and close. */
    const AVFrame *original = lsmas_video_frame_get_avframe(held);
    CHECK(original && !memcmp(original->data[0], expected, W));
    CHECK(!error);
    puts("PASS combined audio, seek, AVFrame planes, six output formats, retained frame after close");
    result = 0;
done:
    if (ref) fclose(ref);
    if (frame) lsmas_video_release_frame(frame);
    if (held) lsmas_video_release_frame(held);
    if (handle) lsmas_av_close(handle);
    lsmas_free(error);
    return result;
}
