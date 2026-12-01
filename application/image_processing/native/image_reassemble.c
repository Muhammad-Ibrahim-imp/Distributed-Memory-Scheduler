#include <stddef.h>
#include <string.h>

#ifdef _WIN32
#define DSM_EXPORT __declspec(dllexport)
#else
#define DSM_EXPORT __attribute__((visibility("default")))
#endif

typedef struct {
    const unsigned char *data;
    size_t row_stride;
    size_t col_stride;
    size_t y;
    size_t x;
    size_t source_y;
    size_t source_x;
    size_t height;
    size_t width;
} ImageTile;

DSM_EXPORT int copy_image_cores(
    unsigned char *output,
    size_t output_row_stride,
    size_t pixel_bytes,
    const ImageTile *tiles,
    size_t tile_count
) {
    for (size_t i = 0; i < tile_count; ++i) {
        const ImageTile *tile = &tiles[i];
        const unsigned char *source = tile->data + tile->source_y * tile->row_stride
                                      + tile->source_x * tile->col_stride;
        unsigned char *destination = output + tile->y * output_row_stride
                                     + tile->x * pixel_bytes;
        const size_t row_bytes = tile->width * pixel_bytes;
        for (size_t row = 0; row < tile->height; ++row) {
            memcpy(destination + row * output_row_stride,
                   source + row * tile->row_stride,
                   row_bytes);
        }
    }
    return 0;
}
