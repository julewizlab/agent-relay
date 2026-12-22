// User login Keychain access. No credential in arguments, terminal output, or logs.
#include <Security/Security.h>
#include <unistd.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    static const char service[] = "local.agent-relay.v1";
    if (argc != 3) return 2;
    const char *account = argv[2];
    if (strlen(account)!=32 || strspn(account, "0123456789abcdef")!=32) return 2;
    int remove = !strcmp(argv[1], "delete");
    int put = !strcmp(argv[1], "store");
    if (!put && !remove && strcmp(argv[1], "load")) return 2;
    if (!remove && isatty(put ? STDIN_FILENO : STDOUT_FILENO)) return 2;
    if (SecKeychainSetUserInteractionAllowed(false) != errSecSuccess) return 3;
    UInt32 length = 0;
    void *data = NULL;
    SecKeychainItemRef item = NULL;
    OSStatus rc = SecKeychainFindGenericPassword(NULL, sizeof(service)-1, service,
                (UInt32)strlen(account), account, &length, &data, &item);
    if (remove) {
        if (rc == errSecItemNotFound) return 0;
        if (rc != errSecSuccess) return 5;
        SecKeychainItemFreeContent(NULL, data);
        rc = SecKeychainItemDelete(item);
        CFRelease(item);
        return rc == errSecSuccess ? 0 : 9;
    }
    if (!put) {
        if (rc == errSecItemNotFound) return 4;
        if (rc != errSecSuccess) return 5;
        int ok = fwrite(data, 1, length, stdout) == length && fflush(stdout) == 0;
        SecKeychainItemFreeContent(NULL, data);
        CFRelease(item);
        return ok ? 0 : 6;
    }
    unsigned char buf[32768];
    size_t n = fread(buf,1,sizeof(buf),stdin);
    if (!n || n == sizeof(buf) || ferror(stdin)) return 7;
    if (rc == errSecItemNotFound) {
        rc = SecKeychainAddGenericPassword(NULL, sizeof(service)-1, service,
                        (UInt32)strlen(account), account, (UInt32)n, buf, NULL);
    } else if (rc == errSecSuccess) {
        SecKeychainItemFreeContent(NULL,data);
        rc = SecKeychainItemModifyAttributesAndData(item,NULL,(UInt32)n,buf);
        CFRelease(item);
    }
    memset_s(buf, sizeof(buf), 0, sizeof(buf));
    return rc == errSecSuccess ? 0 : 8;
}
