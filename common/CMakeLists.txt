add_library(SwiftUtil util.swift TinyPYFullAccessProbe.swift logging.swift locale.swift ClipboardStore.swift ClipboardSync.swift ClipboardTransport.swift ClipboardSuggestion.swift ClipboardShare.swift ClipboardEdit.swift "${PROJECT_SOURCE_DIR}/src/Voice/VoiceShared.swift" "${PROJECT_SOURCE_DIR}/src/Voice/VoiceRelayClient.swift" "${PROJECT_SOURCE_DIR}/src/VoiceText/PrivatePolish.swift" "${PROJECT_SOURCE_DIR}/src/VoiceText/TinyPyVoiceHotwords.swift" "${PROJECT_SOURCE_DIR}/src/VoiceText/TinyPyVoicePolish.swift" "${PROJECT_SOURCE_DIR}/src/VoiceText/VoiceTextPipeline.swift" "${PROJECT_SOURCE_DIR}/src/VoiceText/VoiceTextStore.swift")
if (TINYPY_VOICE_RELAY_ENABLED)
    target_sources(SwiftUtil PRIVATE "${TINYPY_VOICE_RELAY_SOURCE}")
    target_compile_options(SwiftUtil PUBLIC "$<$<COMPILE_LANGUAGE:Swift>:-DTINYPY_VOICE_RELAY>")
endif()
set_target_properties(SwiftUtil PROPERTIES Swift_MODULE_NAME SwiftUtil)
target_link_libraries(SwiftUtil PUBLIC GRDB)

set(CMAKE_SHARED_LINKER_FLAGS "")
add_library(FcitxRuntime SHARED
    inputmethod.cpp
    runtime_main.cpp
    runtime_keyboard.cpp
    runtime_config.cpp
    keycode.cpp
    RimeUserDataBridge.cpp
    "${PROJECT_SOURCE_DIR}/src/Sync/RimeSnapshots.cpp"
)
set_target_properties(FcitxRuntime PROPERTIES
    FRAMEWORK TRUE
    MACOSX_FRAMEWORK_IDENTIFIER "${BUNDLE_IDENTIFIER}.FcitxRuntime"
)
target_include_directories(FcitxRuntime PRIVATE
    "${PROJECT_SOURCE_DIR}/fcitx5/src/modules/notifications"
    "${PROJECT_SOURCE_DIR}/fcitx5/src/modules/unicode"
    "${PROJECT_SOURCE_DIR}/fcitx5/src/modules/quickphrase"
    # rime_api.h for RimeUserDataBridge.cpp: librime is linked in through the rime addon.
    "${PREBUILDER_INCLUDE_DIR}"
)
target_compile_definitions(FcitxRuntime PRIVATE TINYPY_BUNDLE_ID="${BUNDLE_IDENTIFIER}")
target_compile_options(FcitxRuntime PRIVATE
    "$<$<COMPILE_LANGUAGE:CXX>:-fvisibility=default>"
)
target_link_libraries(FcitxRuntime
    Fcitx5::Core
    nlohmann_json
    SwiftFrontend
    KeyboardUI
    NotifySwift
    SwiftUtil
    FcitxProtocol
    "-framework AVFoundation"
    "-framework Security"
    "-framework WebKit"
)
# Export the complete shared API, including backup methods used only by the app.
# Consumers import the Swift modules but use the implementation in FcitxRuntime.
set_target_properties(FcitxRuntime PROPERTIES
    LINK_LIBRARY_OVERRIDE "WHOLE_ARCHIVE,SwiftUtil,GRDB"
)
