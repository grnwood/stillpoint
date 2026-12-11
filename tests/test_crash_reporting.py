from sp.app.crash_reporting import latest_faulthandler_report


def test_latest_report_keeps_crash_header_and_faulting_thread_before_large_tail():
    old = "Fatal Python error: Old crash\nOld thread stack\n"
    latest = ("Fatal Python error: Segmentation fault\n\nCurrent thread 123:\n"
              "  Garbage-collecting\n  File anyio.py\n" + "Worker stack\n" * 700)
    report = latest_faulthandler_report(old + latest)
    assert report.startswith("Fatal Python error: Segmentation fault")
    assert "Garbage-collecting" in report
    assert "Old crash" not in report
    assert report.endswith("Worker stack")


def test_nonfatal_trace_and_empty_log_remain_readable():
    assert latest_faulthandler_report("  Timeout trace\nThread stack\n") == "Timeout trace\nThread stack"
    assert latest_faulthandler_report("") == ""


def test_oversized_report_preserves_header_and_last_stack_with_size_bound():
    report = latest_faulthandler_report("Fatal Python error: Abort\n" + "Frame\n" * 20000 + "Last frame")
    assert report.startswith("Fatal Python error: Abort")
    assert report.endswith("Last frame")
    assert "[Crash report truncated]" in report
    assert len(report) < 65000
