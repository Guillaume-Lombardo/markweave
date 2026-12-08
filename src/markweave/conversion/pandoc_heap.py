"""GHC runtime heap caps for every Pandoc process (T210).

The GHC runtime stops Pandoc with exit status 251 once its heap reaches the
``-M`` cap. Its resident memory runs about 8 to 11 percent above the cap, so a
cap must leave room below the container memory limit for that overhead, the
worker's Python process, memory-backed temporary storage and, in the standalone
profile, the API. See docs/configuration.md for the derivation.
"""

from __future__ import annotations

MIB = 1024 * 1024
# Service writer cap: half the worker memory budget, clamped to this range.
# 384 MiB at the default 768 MiB budget.
PANDOC_WRITER_HEAP_FLOOR_BYTES = 256 * MIB
PANDOC_WRITER_HEAP_CEILING_BYTES = 640 * MIB
PANDOC_WRITER_HEAP_BYTES = 384 * MIB
# A configured writer cap leaves at least this much of the budget unused.
PANDOC_WORKER_HEAP_RESERVE_BYTES = 256 * MIB
# Fixed reader and citeproc cap, only ever lowered to the writer cap.
PANDOC_READER_HEAP_BYTES = 384 * MIB
LOCAL_PANDOC_WRITER_HEAP_BYTES = 1024 * MIB
LOCAL_PANDOC_READER_HEAP_BYTES = 512 * MIB
PANDOC_PROBE_HEAP_BYTES = 128 * MIB
# GHC's EXIT_HEAPOVERFLOW. Stack growth is heap-allocated, so ``-M`` also
# reports stack exhaustion with this status. 252 means an interrupted run.
GHC_HEAP_EXHAUSTED_STATUSES = frozenset({251})


def pandoc_heap_arguments(heap_bytes: int) -> list[str]:
    """Return the GHC runtime options that cap Pandoc's heap.

    ``--RTS`` ends runtime option parsing, so no later argument can reopen an
    ``+RTS`` block and replace the cap.
    """

    size = f"{heap_bytes // MIB}m" if heap_bytes % MIB == 0 else str(heap_bytes)
    return ["+RTS", f"-M{size}", "-RTS", "--RTS"]
