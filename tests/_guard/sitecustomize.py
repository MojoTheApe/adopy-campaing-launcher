"""ACL-3650: Python imports this at start-up in every process a test starts (see ``acl_test_guard``)."""
import os

if os.environ.get("ACL_TEST_GUARD_PROTECTED"):
    import acl_test_guard

    acl_test_guard.install()
