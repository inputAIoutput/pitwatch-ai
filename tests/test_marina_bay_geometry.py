import pytest
from pitwatch.state.geometry import CoordinateNormalizer

def test_marina_bay_centerline_and_bounds():
    norm = CoordinateNormalizer.for_circuit("singapore")
    assert norm.centerline is not None
    assert len(norm.centerline.waypoints) >= 19
    
    # Start / Finish point should project close to progress 0.0 or 1.0
    sf_x, sf_y = 1016.0, -230.0
    prog = norm.calculate_lap_progress(sf_x, sf_y)
    assert prog < 0.05 or prog > 0.95
    
    # Memorial corner Turn 7 should project around progress 0.28 - 0.40
    t7_x, t7_y = -7814.0, 2014.0
    prog_t7 = norm.calculate_lap_progress(t7_x, t7_y)
    assert 0.28 <= prog_t7 <= 0.42
