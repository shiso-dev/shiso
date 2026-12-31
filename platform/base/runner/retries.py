"""The retry policy that workflows of more than one module share. Plain data for workflow code."""

from datetime import timedelta

from temporalio.common import RetryPolicy

from base.runner.names import NON_RETRYABLE

# For what nobody says a second time: `finish`, without which nobody can end an operation, and the
# reading of an approval. Tried until the database is back; an error that cannot heal still ends it.
FINISH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    non_retryable_error_types=[NON_RETRYABLE],
)
