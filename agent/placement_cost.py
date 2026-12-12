"""Expected cost of running a component on a node, to decide whether to move it back.

Units are those of experiments/cost.json: seconds of SLO violation. Over a
horizon T (s), for a component using `cores` CPU cores:

  cost(node) = w_res * price(node tier) * cores * T     resource (edge 1, fog 2, cloud 4)
             + w_slo * P(breach at node) * T             expected QoS violation
  move       = w_mig + w_slo * downtime_s                one migration and its pause

The component goes home only if cost(home) + move + margin < cost(here).
"""


def node_cost(price, p_breach, cores, horizon_s, w_res, w_slo):
    return w_res * price * cores * horizon_s + w_slo * p_breach * horizon_s


def compare(here, home, cores, horizon_s, w_slo, w_mig, w_res, downtime_s, cost_margin=0.0):
    """here / home: {"price": tier price, "p_breach": 0..1}. Returns the costs and the decision."""
    stay = node_cost(here["price"], here["p_breach"], cores, horizon_s, w_res, w_slo)
    move = w_mig + w_slo * downtime_s
    back = node_cost(home["price"], home["p_breach"], cores, horizon_s, w_res, w_slo) + move
    return {"stay": stay, "home": back, "move": move, "go": back + cost_margin < stay,
            "p_here": here["p_breach"], "p_home": home["p_breach"], "cores": cores,
            "horizon_s": horizon_s}
