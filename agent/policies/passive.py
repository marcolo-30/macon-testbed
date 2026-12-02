# passive.py - never migrates (the "no agent" baseline, with the agent still monitoring).
class CustomPolicy(Policy):

    def get_required_metrics(self):
        return {"app_qos": 'avg(app_qos{app="{app}"})'}

    def should_migrate(self):
        return False

    def select_target_node(self):
        return None
