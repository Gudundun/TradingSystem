"""T17 crash worker: ``python -m tests.t17_crash_worker --packet <absolute-json>``.

Crash modes persist their evidence, fsync the receipt and call ``os._exit(17)``
from inside the owning transaction. RESUME and SNAPSHOT return normally.
"""

from tests.t17_process_support import main

if __name__ == "__main__":
    raise SystemExit(main())
