"""Run the product's required demo scenarios from app/ using Python's standard library."""

import os
from pathlib import Path
import sys
import unittest


def main() -> int:
    app = Path(__file__).resolve().parents[1] / "app"
    scenarios = app / "acceptance"
    if not scenarios.is_dir():
        print("Приёмка пока не настроена. Ожидаются сценарии в app/acceptance/.", file=sys.stderr)
        return 2

    os.chdir(app)
    sys.path.insert(0, str(app))
    suite = unittest.defaultTestLoader.discover(str(scenarios), pattern="test_*.py")
    if not suite.countTestCases():
        print("Не найдено ни одного приёмочного теста в app/acceptance/.", file=sys.stderr)
        return 2

    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        return 1
    if result.skipped or result.expectedFailures:
        print("Приёмка не завершена. Есть пропуски или ожидаемые падения.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
