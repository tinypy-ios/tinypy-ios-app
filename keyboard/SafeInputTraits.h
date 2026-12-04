#ifndef TINYPY_SAFE_INPUT_TRAITS_H
#define TINYPY_SAFE_INPUT_TRAITS_H

#import <UIKit/UIKit.h>

NS_ASSUME_NONNULL_BEGIN

#ifdef __cplusplus
extern "C" {
#endif

// The return key and keyboard type of the host's text field, read without
// letting an Objective-C exception out. Swift cannot unwind one: it traps, and
// the keyboard process dies (crash reports of 2026-12-03, iOS 27 simulator).
typedef struct TinyPYInputTraits {
    // false: UIKit threw while reading. The other fields then hold the
    // defaults below and say nothing about the text field.
    bool ok;
    // The two properties are optional in UITextInputTraits.
    bool hasReturnKeyType;
    bool hasKeyboardType;
    UIReturnKeyType returnKeyType; // UIReturnKeyDefault unless read
    UIKeyboardType keyboardType;   // UIKeyboardTypeDefault unless read
} TinyPYInputTraits;

// Main thread only, like every use of the proxy.
TinyPYInputTraits TinyPYSafeInputTraits(id<UITextDocumentProxy> proxy);

// What the last failed read in this file caught, for the log.
const char *TinyPYInputTraitsFailure(void);

// The host's document identifier (a UUID string) and the text around the
// caret, read the same way. nil: UIKit threw, or it had nothing to give
// (documentIdentifier can be nil while the host switches fields, whatever the
// header promises). In the crash report of 2026-12-04 (iOS 27 simulator)
// documentIdentifier threw in viewWillAppear of a keyboard process 18 seconds
// old.
NSString *_Nullable TinyPYSafeDocumentIdentifier(id<UITextDocumentProxy> proxy);
NSString *_Nullable TinyPYSafeTextBefore(id<UITextDocumentProxy> proxy);
NSString *_Nullable TinyPYSafeTextSelected(id<UITextDocumentProxy> proxy);
NSString *_Nullable TinyPYSafeTextAfter(id<UITextDocumentProxy> proxy);

// How many of those four reads have thrown since the process started.
unsigned long TinyPYProxyReadFailures(void);

#ifdef __cplusplus
}
#endif

NS_ASSUME_NONNULL_END

#endif
