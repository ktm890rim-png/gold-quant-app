"""Browser experiments register disabled observers, leaving owner pins intact."""
def test_browser_dispatch_observer_pins():
    from backend.app.strategies.user_registry import load_user_strategies
    registry = load_user_strategies()
    for key, magic in [('ultra_b',52001),('pro_dyn_g2_causal',52002),('ai_dispatch_v2',52005),('fixed_round3',52006)]:
        assert registry[key]['magic'] == magic
        assert registry[key]['enabled'] is False
        assert registry[key]['lifecycle'] == 'observe'
