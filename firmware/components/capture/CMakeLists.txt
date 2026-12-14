idf_component_register(SRCS "mr_capture.c"
                       INCLUDE_DIRS "include"
                       REQUIRES pcm_ring
                       PRIV_REQUIRES chunkbuf chunker dsp esp_driver_i2s esp_timer heap log)
