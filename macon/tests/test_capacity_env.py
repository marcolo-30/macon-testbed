import json
import unittest

from macon import agents, scenario


class CapacityEnv(unittest.TestCase):
    def test_default_profiles_add_nothing(self):
        for name in ("current-7", "ub-4arms"):
            self.assertEqual(agents.capacity_env(scenario.load(f"scenarios/{name}.yaml")), {})

    def test_hetero_profiles_reach_the_agents(self):
        env = agents.capacity_env(scenario.load("scenarios/hetero.yaml"))
        table = json.loads(env["CNP_CAPACITY_CORES"])
        self.assertTrue(any(p not in agents.DEFAULT_CAPACITY for p in table))


if __name__ == "__main__":
    unittest.main()
