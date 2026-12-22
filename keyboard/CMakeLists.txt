function(generate_profile keyboard relative_path input_methods)
    set(file_path "${PROJECT_BINARY_DIR}/${relative_path}/profile")
    add_custom_command(
        OUTPUT "${file_path}"
        COMMAND python scripts/configure.py "${file_path}" ${input_methods}
        WORKING_DIRECTORY "${PROJECT_SOURCE_DIR}"
        COMMENT "Generating profile"
    )
    add_custom_target("${keyboard}Profile" DEPENDS "${file_path}")
endfunction()

function(add_keyboard_extension keyboard language targets)
    # Create a new target name RimeExtension not to be conflict with fcitx5-rime's rime target.
    # NSExtensionPrincipalClass is extension.KeyboardViewController for Ninja generator,
    # and keyboard.KeyboardViewController for Xcode generator.
    set(extension "${keyboard}Extension")
    # Objective-C++ (for @try) lives in a C++ library of its own, so the extension target stays
    # Swift only like every other Swift target here. OBJCXX is not an enabled language: the
    # C++ compiler takes the .mm file and picks the language from its extension. Swift imports
    # the header through keyboard/module.modulemap (module TinyPYSafeTraits).
    if (NOT TARGET TinyPYSafeTraits)
        add_library(TinyPYSafeTraits STATIC
            "${PROJECT_SOURCE_DIR}/keyboard/SafeInputTraits.mm"
        )
        target_include_directories(TinyPYSafeTraits PUBLIC "${PROJECT_SOURCE_DIR}/keyboard")
    endif()
    set(keyboard_display_name "${keyboard}")
    if (ARGC GREATER 3)
        set(keyboard_display_name "${ARGV3}")
    endif()
    add_executable(${extension} MACOSX_BUNDLE
        "${PROJECT_SOURCE_DIR}/keyboard/KeyboardViewController.swift"
        "${PROJECT_SOURCE_DIR}/keyboard/QueuedInputGate.swift"
        "${PROJECT_SOURCE_DIR}/keyboard/EngineRelease.swift"
        "${PROJECT_SOURCE_DIR}/keyboard/RimeDataMigration.swift"
        "${PROJECT_SOURCE_DIR}/src/Sync/KeyboardSnapshots.swift"
        "${PROJECT_SOURCE_DIR}/keyboard/UndoRedo.swift"
        "${PROJECT_SOURCE_DIR}/keyboard/util.swift"
        "${PROJECT_SOURCE_DIR}/keyboard/SyncConfig.swift"
    )

    configure_file(
        "${PROJECT_SOURCE_DIR}/keyboard/Info.plist.in"
        "${PROJECT_BINARY_DIR}/${keyboard}.plist" @ONLY
    )
    set_target_properties(${extension} PROPERTIES
        XCODE_ATTRIBUTE_TARGETED_DEVICE_FAMILY "1,2"
        MACOSX_BUNDLE_INFO_PLIST "${PROJECT_BINARY_DIR}/${keyboard}.plist"
        OUTPUT_NAME "${keyboard}"
    )

    target_include_directories(${extension} PRIVATE
        "${PROJECT_SOURCE_DIR}/keyboard"
        "${PROJECT_SOURCE_DIR}/common"
        "${PROJECT_SOURCE_DIR}/uipanel"
        "${PROJECT_SOURCE_DIR}/fcitx5/src/modules/unicode"
        "${PROJECT_SOURCE_DIR}/fcitx5/src/modules/quickphrase"
        "${PROJECT_BINARY_DIR}/common"
        "${PROJECT_BINARY_DIR}/iosfrontend"
        "${PROJECT_BINARY_DIR}/uipanel"
        "${PROJECT_BINARY_DIR}/protocol"
    )

    target_compile_options(${extension} PUBLIC
        "$<$<COMPILE_LANGUAGE:Swift>:-cxx-interoperability-mode=default>"
    )

    target_link_directories(${extension} PRIVATE
        "${PROJECT_BINARY_DIR}/protocol"
    )
    target_link_libraries(${extension}
        "-Xlinker -e -Xlinker _NSExtensionMain -application-extension"
        "-Xlinker -rpath -Xlinker @executable_path/../../Frameworks"
        FcitxRuntime
        TinyPYSafeTraits
        "-framework AVFoundation"
        "-framework WebKit"
    )

    add_dependencies(${extension} "${keyboard}Profile")

    # Track imported Swift module changes without duplicating their implementation,
    # which is already linked into FcitxRuntime.
    target_link_libraries(${extension}
        "$<COMPILE_ONLY:KeyboardUI;SwiftUtil;FcitxProtocol;SwiftFrontend>"
    )

    set_property(GLOBAL APPEND PROPERTY FCITX_RUNTIME_ADDONS ${targets})

    copy_to(
        ${keyboard} copy_directory
        "${PROJECT_SOURCE_DIR}/assets/SwiftTranslations/${keyboard}" ""
    )
    copy_to(${keyboard} copy_directory "${PROJECT_SOURCE_DIR}/assets/SwiftTranslations/Keyboard" "")
endfunction()
