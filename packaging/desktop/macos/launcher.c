// Finder supplies neither a useful working directory nor a shell profile.
// Locate the private runtime relative to the real executable, even after a move.
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    char image[PATH_MAX], contents[PATH_MAX], python[PATH_MAX], script[PATH_MAX];
    uint32_t size = sizeof(image);
    if (_NSGetExecutablePath(image, &size) != 0 || !realpath(image, contents)) {
        fputs("Cannot locate ChemRefine.app. Move the application to Applications.\n", stderr);
        return EXIT_FAILURE;
    }
    // Strip the executable name and the MacOS directory.
    for (int i = 0; i < 2; ++i) {
        char *sep = strrchr(contents, '/');
        if (!sep) return EXIT_FAILURE;
        *sep = '\0';
    }
    int n = snprintf(python, sizeof(python), "%s/Resources/python/bin/python3", contents);
    int m = snprintf(script, sizeof(script), "%s/Resources/launch.py", contents);
    if (n < 0 || m < 0 || (size_t)n >= sizeof(python) || (size_t)m >= sizeof(script)) {
        fputs("The ChemRefine application path is too long.\n", stderr);
        return EXIT_FAILURE;
    }
    char **args = calloc((size_t)argc + 7, sizeof(*args));
    if (!args) return EXIT_FAILURE;
    args[0] = python;
    args[1] = "-I";
    args[2] = "-B";
    args[3] = "-X";
    args[4] = "utf8";
    args[5] = script;
    for (int i = 1; i < argc; ++i) args[i + 5] = argv[i];
    execv(python, args);
    perror("Cannot launch the bundled ChemRefine interpreter");
    free(args);
    return EXIT_FAILURE;
}
