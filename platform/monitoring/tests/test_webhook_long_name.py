"""A host name that cannot be encoded for a lookup is refused like an unknown one. No fake name
service here: Python's own `getaddrinfo` fails before anything is asked."""

import pytest

from monitoring.channels.target_check import TargetRefused, check_target


@pytest.mark.parametrize("host", ["a" * 64 + ".example.com", "hooks..example.com"])
def test_a_name_with_a_part_that_no_name_may_have_is_refused(host):
    with pytest.raises(TargetRefused, match=f"The name {host} cannot be resolved."):
        check_target(f"https://{host}/x")
