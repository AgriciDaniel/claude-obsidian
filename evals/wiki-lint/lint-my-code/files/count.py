import os
import sys


def count(path):
    with open(path) as handle:
        return sum(1 for _ in handle)


print(count(sys.argv[1]))
