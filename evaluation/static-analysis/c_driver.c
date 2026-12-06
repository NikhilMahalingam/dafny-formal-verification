#include <errno.h>
#include <stdio.h>
#include <stdlib.h>

enum {
    MIN_LENGTH = 1,
    MAX_LENGTH = 50,
    MIN_VALUE = -100,
    MAX_VALUE = 100,
};

int array_max(const int *values, int length);

int main(int argc, char **argv)
{
    if (argc < MIN_LENGTH + 1 || argc > MAX_LENGTH + 1) {
        fprintf(stderr, "Expected between %d and %d array elements.\n",
                MIN_LENGTH, MAX_LENGTH);
        return EXIT_FAILURE;
    }

    int length = argc - 1;
    int values[MAX_LENGTH];

    for (int index = 0; index < length; ++index) {
        const char *argument = argv[index + 1];
        const char *digits = argument;
        if (*digits == '+' || *digits == '-') {
            ++digits;
        }

        errno = 0;
        char *end;
        long value = strtol(argument, &end, 10);
        if (*digits < '0' || *digits > '9' || *end != '\0' || errno == ERANGE
            || value < MIN_VALUE || value > MAX_VALUE) {
            fprintf(stderr, "Array element %d must be a decimal integer in [%d, %d].\n",
                    index + 1, MIN_VALUE, MAX_VALUE);
            return EXIT_FAILURE;
        }
        values[index] = (int)value;
    }

    if (printf("%d\n", array_max(values, length)) < 0) {
        return EXIT_FAILURE;
    }
    return EXIT_SUCCESS;
}
