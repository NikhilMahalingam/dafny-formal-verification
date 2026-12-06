int array_max(const int *values, int length)
{
    int maximum = values[0];

    for (int next = 1; next < length; ++next) {
        if (values[next] > maximum) {
            maximum = values[next];
        }
    }

    return maximum;
}

/* Give GCC's analyzer a caller with a known buffer capacity. */
int array_max_probe(void)
{
    const int values[] = {1, 3, 10};

    return array_max(values, 3);
}
