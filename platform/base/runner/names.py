"""Names that workflow code and activities share. No import: workflow code may not load Django."""

NON_RETRYABLE = "NonRetryable"  # ApplicationError type for permission/validation failures
