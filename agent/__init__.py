"""macon_agent: the MACON migration agent (SPADE, MAPE-K, Contract Net over XMPP).

The agent's modules keep their flat names (`agent`, `agentconf`, `backends`,
`cnp`, `narrate`, `placement_cost`, `policy_lib`, `predict_features`,
`predict_tree`): policies, including your own, do `import policy_lib`, and the
image and the tests run them from the source directory. Importing this package
puts its directory first on sys.path so those names resolve to these modules,
with one copy each. Use the flat names, e.g. `import macon_agent, policy_lib`.

Run the agent with the console script `macon-agent` (or `python -m macon_agent`);
it is configured by environment variables (README, "Configuration reference").
"""
import os
import sys

__version__ = "0.10.0.dev0"

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
POLICIES_DIR = os.path.join(PACKAGE_DIR, "policies")   # the bundled policies

if PACKAGE_DIR not in sys.path:
    sys.path.insert(0, PACKAGE_DIR)
