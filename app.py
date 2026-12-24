"""GUI entry point. `--selftest` checks a build without opening a window (see README.md)."""

import sys

if __name__ == "__main__" and "--selftest" in sys.argv:
    import battery_optimizer
    from app_paths import bundle_dir

    has_milp = battery_optimizer._HAS_MILP
    template_found = (bundle_dir() / "excel_template.xlsx").exists()
    print("HAS_MILP:", has_milp)
    print("template exists:", template_found)
    sys.exit(0 if (has_milp and template_found) else 1)

from gui.main_window import main

if __name__ == "__main__":
    main()
