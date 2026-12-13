"""Console script `macon-agent` (also `python -m macon_agent`): runs the agent
exactly as `python agent.py` does. All settings come from the environment."""
import argparse
import sys


def main(argv=None):
    import macon_agent
    parser = argparse.ArgumentParser(
        prog="macon-agent",
        description="MACON agent: keeps applications at a good QoS by moving their components "
                    "between Kubernetes nodes (MAPE-K loop, hot-swappable policy, Contract Net "
                    "over XMPP). Runs until SIGTERM or Ctrl+C.",
        epilog="Configuration is read from environment variables (XMPP_*, AGENT_*, PROMETHEUS_URL, "
               "NODE_*_LABEL, KUBE_*, AGENT_CONFIG_DIR, ...); see 'Configuration reference' in the "
               "README of macon-agent. Bundled policies: " + macon_agent.POLICIES_DIR)
    parser.add_argument("--version", action="version", version=f"macon-agent {macon_agent.__version__}")
    parser.parse_args(argv)
    import agent   # flat module, resolved inside the package (see macon_agent/__init__.py)
    agent.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
