#import "SafeInputTraits.h"

#include <stdio.h>

// Written and read on the main thread only, so one buffer is enough.
static char lastFailure[256] = "";

static const char *utf8(NSString *text) {
    const char *bytes = text.UTF8String;
    return bytes ? bytes : "";
}

// -[_UITextDocumentInterface returnKeyType] and keyboardType both build the
// traits through _textInputTraits, which has thrown in a keyboard process a
// few seconds old. @try turns that exception into ok == false.
//
// It does not cover everything: the same UIKit path has also crashed with
// EXC_BAD_ACCESS on a dangling pointer, which is not an exception and cannot
// be caught here. And UIKit does not promise to be in a clean state after an
// exception has unwound through it, so callers treat a failure as "unknown
// for now" and read again later rather than retrying at once.
//
// The code holds no object references, so it is correct with and without ARC.
TinyPYInputTraits TinyPYSafeInputTraits(id<UITextDocumentProxy> proxy) {
    TinyPYInputTraits traits = {false, false, false, UIReturnKeyDefault,
                                UIKeyboardTypeDefault};
    @try {
        TinyPYInputTraits read = traits;
        if ([proxy respondsToSelector:@selector(returnKeyType)]) {
            read.returnKeyType = [proxy returnKeyType];
            read.hasReturnKeyType = true;
        }
        if ([proxy respondsToSelector:@selector(keyboardType)]) {
            read.keyboardType = [proxy keyboardType];
            read.hasKeyboardType = true;
        }
        read.ok = true;
        traits = read;
    } @catch (NSException *exception) {
        snprintf(lastFailure, sizeof(lastFailure), "%s: %s",
                 utf8(exception.name), utf8(exception.reason));
    } @catch (...) {
        snprintf(lastFailure, sizeof(lastFailure),
                 "an exception that is not an NSException");
    }
    return traits;
}

const char *TinyPYInputTraitsFailure(void) { return lastFailure; }

static unsigned long proxyReadFailures = 0;

// Runs one read of the proxy and turns an exception into nil. The limits
// written above TinyPYSafeInputTraits hold here too.
static NSString *guardedRead(const char *what, NSString * (^read)(void)) {
    @try {
        return read();
    } @catch (NSException *exception) {
        snprintf(lastFailure, sizeof(lastFailure), "%s: %s: %s", what,
                 utf8(exception.name), utf8(exception.reason));
    } @catch (...) {
        snprintf(lastFailure, sizeof(lastFailure),
                 "%s: an exception that is not an NSException", what);
    }
    proxyReadFailures += 1;
    return nil;
}

NSString *TinyPYSafeDocumentIdentifier(id<UITextDocumentProxy> proxy) {
    return guardedRead("documentIdentifier", ^NSString * {
      if (![proxy respondsToSelector:@selector(documentIdentifier)]) {
          return nil;
      }
      NSUUID *identifier = [proxy documentIdentifier];
      if (![identifier isKindOfClass:[NSUUID class]]) {
          return nil;
      }
      return [identifier UUIDString];
    });
}

NSString *TinyPYSafeTextBefore(id<UITextDocumentProxy> proxy) {
    return guardedRead("documentContextBeforeInput", ^NSString * {
      return [proxy documentContextBeforeInput];
    });
}

NSString *TinyPYSafeTextSelected(id<UITextDocumentProxy> proxy) {
    return guardedRead("selectedText", ^NSString * {
      if (![proxy respondsToSelector:@selector(selectedText)]) {
          return nil;
      }
      return [proxy selectedText];
    });
}

NSString *TinyPYSafeTextAfter(id<UITextDocumentProxy> proxy) {
    return guardedRead("documentContextAfterInput", ^NSString * {
      return [proxy documentContextAfterInput];
    });
}

unsigned long TinyPYProxyReadFailures(void) { return proxyReadFailures; }
