#ifndef TINYPY_RIME_USER_DATA_BRIDGE_H
#define TINYPY_RIME_USER_DATA_BRIDGE_H

#ifdef __cplusplus
extern "C" {
#endif

bool tinypy_rime_merge_user_data(const char *shared_data_dir,
                                 const char *source_user_data_root,
                                 const char *destination_user_data_root,
                                 const char *work_dir);

#ifdef __cplusplus
}
#endif

#endif
