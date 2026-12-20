"""Apply Linux process limits before starting the standard transform worker."""
import resource
import runpy
import sys


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    # Go reserves virtual address space at startup, in addition to the live heap.
    resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024**2, 1536 * 1024**2))
    runpy.run_path(sys.argv[1], run_name="__main__")
