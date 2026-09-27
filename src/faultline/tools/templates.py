"""Log template mining with Drain3 (SPEC 12). The only module that imports drain3.

Drain3 is deterministic for a given configuration and input order, so the caller sorts lines first
(by time, then by the hash of the body), which makes the templates independent of the order a
backend returned the lines in. The configuration is always passed explicitly: without one, Drain3
reads `drain3.ini` from the working directory. No persistence handler is used, so Drain3 never
serializes or deserializes state (its `jsonpickle` dependency stays unused).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from drain3 import TemplateMiner
from drain3.template_miner_config import TemplateMinerConfig

SIMILARITY: Final = 0.4  # Drain3's default `sim_th`
DEPTH: Final = 4  # Drain3's default `depth`


@dataclass(frozen=True)
class Mined:
    templates: dict[int, str]  # cluster id -> final template
    assignments: list[int]  # cluster id of each input line, in input order


def mine(lines: Sequence[str]) -> Mined:
    config = TemplateMinerConfig()
    config.drain_sim_th = SIMILARITY
    config.drain_depth = DEPTH
    config.profiling_enabled = False
    miner = TemplateMiner(persistence_handler=None, config=config)
    assignments = [int(miner.add_log_message(line)["cluster_id"]) for line in lines]
    templates = {int(c.cluster_id): str(c.get_template()) for c in miner.drain.clusters}
    return Mined(templates, assignments)
