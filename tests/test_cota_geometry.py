import pytest
from pitwatch.state.geometry import CoordinateNormalizer


def test_cota_centerline_and_bounds():
    norm = CoordinateNormalizer.for_circuit("austin")
    assert norm.centerline is not None
    assert len(norm.centerline.waypoints) >= 20

    # Also check alias "cota" and "circuit of the americas"
    norm_cota = CoordinateNormalizer.for_circuit("cota")
    assert norm_cota.centerline is not None
    assert len(norm_cota.centerline.waypoints) == len(norm.centerline.waypoints)

    # Start / Finish line should project close to progress 0.0 or 1.0
    sf_x, sf_y = -1113.0, -560.0
    prog_sf = norm.calculate_lap_progress(sf_x, sf_y)
    assert prog_sf < 0.05 or prog_sf > 0.95

    # Turn 11 Hairpin (entry to 1.1 km back straight) should project around progress 0.38 - 0.46
    t11_x, t11_y = 15319.0, 5742.0
    prog_t11 = norm.calculate_lap_progress(t11_x, t11_y)
    assert 0.38 <= prog_t11 <= 0.46

    # Turn 12 (end of 1.1km back straight) projects around progress 0.65 - 0.72
    t12_x, t12_y = 4010.0, 3727.0
    prog_t12 = norm.calculate_lap_progress(t12_x, t12_y)
    assert 0.65 <= prog_t12 <= 0.72

    # Verify normalize_point clamps within [-1.0, 1.0]
    nx, ny = norm.normalize_point(sf_x, sf_y)
    assert -1.0 <= nx <= 1.0
    assert -1.0 <= ny <= 1.0
