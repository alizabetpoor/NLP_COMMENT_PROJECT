"""Original command entry point; settings now live in crawler_config.py."""
from crawler.parallel_runner import run


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="Run a small offline smoke test using only temporary files and mocked HTTP")
    args = parser.parse_args()
    if args.self_test:
        import unittest
        from pathlib import Path
        suite = unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parent / "tests"), pattern="test_crawler.py")
        names = {"test_end_to_end_both_modes_with_fake_http", "test_parallel_worker_bound_and_session_isolation",
                 "test_resume_legacy_cursor_and_reconcile_csv_counts"}
        def cases(suite):
            for item in suite:
                if isinstance(item, unittest.TestSuite):
                    yield from cases(item)
                else:
                    yield item
        smoke = unittest.TestSuite(case for case in cases(suite) if case.id().split(".")[-1] in names)
        if smoke.countTestCases() != len(names):
            raise RuntimeError("Offline smoke tests could not be loaded")
        return 0 if unittest.TextTestRunner(verbosity=2).run(smoke).wasSuccessful() else 1
    try:
        summary = run()
    except KeyboardInterrupt:
        print("Interrupted during discovery; saved data retained.")
        return 130
    except Exception as exc:
        print(f"Crawler stopped: {exc}")
        return 1
    return 1 if summary["failed_urls"] or summary["discovery_failures"] or summary["stopped"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
