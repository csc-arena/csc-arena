import os
import resource
import sys


def main(command):
    for resource_id, limit in (
        (resource.RLIMIT_CPU, 600),
        (resource.RLIMIT_AS, 1024 * 1024 * 1024),
        (resource.RLIMIT_NOFILE, 64),
        (resource.RLIMIT_CORE, 0),
    ):
        _, hard = resource.getrlimit(resource_id)
        bound = limit if hard == resource.RLIM_INFINITY else min(limit, hard)
        resource.setrlimit(resource_id, (bound, bound))
    os.execv(command[0], command)


if __name__ == "__main__":
    main(sys.argv[1:])
