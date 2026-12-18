"""Hosts, their agents and the tasks issued to them (contract: docs/protocol/agent-v1.md).

Only public keys are stored (a database leak cannot impersonate an agent) and only the SHA-256 of
an enrolment token. Hosts are partner-level infrastructure: no client or project owns one.
"""

from fleet.agents.models.agent import Agent
from fleet.agents.models.agent_nonce import AgentNonce
from fleet.agents.models.agent_task import AgentTask
from fleet.agents.models.agent_task_result import AgentTaskResult
from fleet.agents.models.enrollment_token import (
    ENROLLMENT_TOKEN_LIFETIME,
    EnrollmentToken,
    _token_expiry,
)
from fleet.agents.models.host import Host

__all__ = [
    "Agent",
    "AgentNonce",
    "AgentTask",
    "AgentTaskResult",
    "ENROLLMENT_TOKEN_LIFETIME",
    "EnrollmentToken",
    "Host",
    "_token_expiry",
]
