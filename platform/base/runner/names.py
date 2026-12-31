"""Names that workflow code, activities and the web process share. No import: workflow code may not
load Django."""

NON_RETRYABLE = "NonRetryable"  # ApplicationError type for permission/validation failures
# What a start event calls the queue of the background worker: SHISO_TASK_QUEUE may change before
# the event is delivered. Not in `queues.py`, which reads that setting when it is imported.
BACKGROUND = "background"
# seconds between two questions for a turn on a server, at most
LONGEST_TURN_GAP = 10 * 60
COMMAND_LIMIT = 29 * 60  # seconds a command may run, unless its job declares another `limit`
