"""Inventory found by scans: candidates with stable identities, their relations and drift.

A scan never adopts anything (decision 0043) and never overwrites an adopted resource (decision
0040): a change becomes a `DriftProposal`. `Resource.attributes` holds what was observed (secret
values never reach it: the agent sends `{"present": true}`, decision 0037), `evidence` says which
probe saw it and when, `status` is volatile state (unit or container state), and `derived` is
recomputed by correlation on every scan.
"""

from discovery.models.candidate import Candidate
from discovery.models.drift_proposal import DriftProposal
from discovery.models.place_name import PlaceName
from discovery.models.relation import Relation
from discovery.models.resource import Resource
from discovery.models.scan import Scan

__all__ = [
    "Candidate",
    "DriftProposal",
    "PlaceName",
    "Relation",
    "Resource",
    "Scan",
]
