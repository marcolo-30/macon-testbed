import unittest

from macon import contract, scenario


def fake(series):
    """q(expr) answering from {metric name: result list}."""
    def q(expr):
        for name, result in series.items():
            if name + "{" in expr or name + "_count{" in expr:
                return result
        return []
    return q


def s(value, **labels):
    return {"metric": labels, "value": [0, str(value)]}


GOOD = {
    "app_qos": [s(0.97, app="chain", domain="d1", continuum_node="edge-1")],
    "app_arrivals_total": [s(240, app="chain")],
    "app_stage_duration_seconds": [s(240, component=c) for c in ("gateway", "logic", "store")],
    "app_offered_cores": [s(0.3, component=c) for c in ("gateway", "logic", "store")],
}


class Contract(unittest.TestCase):
    def setUp(self):
        self.sc = scenario.load("scenarios/ub-4arms.yaml")
        self.app = self.sc["apps"][0]

    def statuses(self, series):
        return [st for st, _ in contract.check_app(self.app, self.sc, fake(series), log=lambda *_: None)]

    def test_complete_contract_passes(self):
        self.assertNotIn(contract.FAIL, self.statuses(GOOD))
        self.assertNotIn(contract.WARN, self.statuses(GOOD))

    def test_several_processes_of_the_entry_are_fine(self):
        two = [s(0.9, app="chain", domain="d1", continuum_node="edge-1", component="gateway", service_instance_id=i)
               for i in ("p1", "p2")]
        self.assertNotIn(contract.WARN, self.statuses(dict(GOOD, app_qos=two)))

    def test_qos_from_two_components_warns(self):
        two = [s(0.9, app="chain", domain="d1", continuum_node="edge-1", component=c) for c in ("gateway", "logic")]
        self.assertIn(contract.WARN, self.statuses(dict(GOOD, app_qos=two)))

    def test_missing_qos_fails(self):
        self.assertIn(contract.FAIL, self.statuses(dict(GOOD, app_qos=[])))

    def test_qos_out_of_range_fails(self):
        bad = [s(1.4, app="chain", domain="d1", continuum_node="edge-1")]
        self.assertIn(contract.FAIL, self.statuses(dict(GOOD, app_qos=bad)))

    def test_missing_labels_fail(self):
        self.assertIn(contract.FAIL, self.statuses(dict(GOOD, app_qos=[s(0.9, app="chain")])))

    def test_wrong_domain_fails(self):
        bad = [s(0.9, app="chain", domain="d2", continuum_node="edge-1")]
        self.assertIn(contract.FAIL, self.statuses(dict(GOOD, app_qos=bad)))

    def test_arrivals_required_by_reactive(self):
        self.assertIn(contract.FAIL, self.statuses(dict(GOOD, app_arrivals_total=[])))

    def test_stage_missing_fails_with_proactive(self):
        partial = [s(1, component="gateway")]
        self.assertIn(contract.FAIL, self.statuses(dict(GOOD, app_stage_duration_seconds=partial)))


if __name__ == "__main__":
    unittest.main()
