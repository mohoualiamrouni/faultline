"""Settings shared by every test suite."""

from hypothesis import settings

# No Hypothesis deadline anywhere. The deadline measures speed, not the property under test, and
# this machine stalls under load (WSL 2, 11 GB VM, the demo running): on 2026-10-11, one run in 20
# of `make check` failed with DeadlineExceeded on test_json_roundtrip[CritiqueDecision] (304 ms on
# the first call, 2.32 ms replayed, so Hypothesis reported FlakyFailure). test_manifest.py measured
# the same pattern on 2026-09-25. Tests whose property is speed measure it themselves with explicit
# bounds (test_redaction_linear.py, the regular expression sweep). Example counts are unchanged.
settings.register_profile("faultline", deadline=None)
settings.load_profile("faultline")
