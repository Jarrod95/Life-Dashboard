from app.services.withings_advanced import (efficiency_percent, recovery, pace_group,
    regularity, residual_model, scan_associations, sleep_window)


def test_units_and_recovery():
    assert efficiency_percent(.9)==90
    assert efficiency_percent(90)==90
    assert efficiency_percent(101) is None
    assert recovery({100:150,160:125,220:100},100)=={"hrr1":25,"hrr2":50}
    assert recovery({100:150,140:125},100)["hrr1"] is None
    assert recovery({100:150,160:125},100,[(120,170)])["hrr1"] is None
    assert pace_group(2,5000,30)==(2,10)
    assert pace_group(16,5000,30) is None


def test_sparse_advanced_metrics():
    assert regularity([(0,8*3600,1)])["value"] is None
    assert residual_model([(90,60,2500)]*79)["status"]=="insufficient_data"
    assert sleep_window([(8,90)]*9)["status"]=="insufficient_data"
    assert scan_associations([],[])[0]["r"] is None
