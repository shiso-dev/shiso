"""The retry policy that workflows of more than one module share. Plain data for workflow code."""

from datetime import timedelta

from temporalio.common import RetryPolicy

from base.runner.names import NON_RETRYABLE

# `finish` is an operation's last word: without it nobody can end the operation, so it is tried
# until the database is back. An error that cannot heal still ends it.
FINISH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    non_retryable_error_types=[NON_RETRYABLE],
)
