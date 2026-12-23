from app.engine5_gradual_move import GradualMoveEngine
from app.models import MarketSnapshot

def test_target_and_horizon_are_project_constants():
    result = GradualMoveEngine().evaluate(MarketSnapshot('PF_XBTUSD', 1))
    assert result.values['target_up'] == 0.10
    assert result.values['target_down'] == -0.10
    assert result.values['horizon_hours'] == (3, 12)
    assert result.values['probability_up_10pct'] is None
