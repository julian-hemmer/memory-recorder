idf_component_register(SRCS "mr_chunkbuf.c" "mr_chunkstore.c"
                       INCLUDE_DIRS "include"
                       REQUIRES chunker
                       PRIV_REQUIRES heap log)
