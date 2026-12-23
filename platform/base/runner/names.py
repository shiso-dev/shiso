"""Names that workflow code and activities share. No import: workflow code may not load Django."""

NON_RETRYABLE = "NonRetryable"  # ApplicationError type for permission/validation failures
COMMAND_LIMIT = 29 * 60  # seconds a command may run, unless its job declares another `limit`
