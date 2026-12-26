"""The plain-float voxel walk must give the same cells as the original array walk, ray for ray."""
import random

import numpy as np
import pytest

from walkthrough import occlusion_map
from walkthrough.report import _walk_voxels_arrays, walk_voxels

SIZE = .25


def reference(start, end, size=SIZE):
    return list(_walk_voxels_arrays(np.asarray(start, float) / size, np.asarray(end, float) / size))


def rays(count=6000):
    rng = random.Random(11)
    for _ in range(count):
        yield [rng.uniform(-4, 4) for _ in range(3)], [rng.uniform(-4, 4) for _ in range(3)]
    for _ in range(count // 2):
        # Grid-aligned ends, flat axes and near-zero segments are where rounding could split the two.
        start = [rng.choice([rng.randint(-16, 16) * SIZE, rng.uniform(-4, 4)]) for _ in range(3)]
        end = [value if rng.random() < .4 else rng.choice(
            [rng.randint(-16, 16) * SIZE, value + rng.uniform(-1e-6, 1e-6), rng.uniform(-4, 4)]) for value in start]
        yield start, end
    yield [0, 0, 0], [0, 0, 0]
    yield [.1, .1, .1], [3.9, .1, .1]
    yield (1, 2, 3), np.array([-1., 2, 3])


def test_same_cells_as_the_array_walk():
    for start, end in rays():
        assert list(walk_voxels(start, end, SIZE)) == reference(start, end), (start, end)


def test_cells_are_plain_int_tuples():
    cells = list(walk_voxels([0, 1, 0], [2, 1.3, -.7], SIZE))
    assert cells and all(type(cell) is tuple and all(type(value) is int for value in cell) for cell in cells)


def test_non_finite_input_keeps_the_original_behaviour():
    start, end = [0, 0, 0], [float('inf'), 0, 0]
    walk = walk_voxels(start, end, SIZE)
    assert next(walk) == next(_walk_voxels_arrays(np.asarray(start, float) / SIZE, np.asarray(end, float) / SIZE))


def test_unusual_sizes_match_the_array_walk():
    import warnings

    rng = np.random.default_rng(3)
    for size in (np.float32(.25), np.float64(.25), 1, 0, 0.):
        for start, end in zip(rng.uniform(-4, 4, (300, 3)), rng.uniform(-4, 4, (300, 3))):
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                expected = list(_walk_voxels_arrays(np.asarray(start) / size, np.asarray(end) / size))
                assert list(walk_voxels(start, end, size)) == expected, (size, start, end)
            if size == 0:
                break  # degenerate: one ray is enough to show it does not raise


@pytest.mark.parametrize('low, high, columns', [(-4, 5, 3), (0, 200, 2), (7, 8, 3), (-2**40, 2**40, 3), (-2**63, 2**63 - 1, 2)])
def test_unique_rows_equals_numpy(low, high, columns):
    """The coverage map groups its rows with a faster sort. Same rows, same order, same numbers."""
    rng = np.random.default_rng(5)
    for count in (0, 1, 2, 3000):
        rows = rng.integers(low, high, (count, columns), endpoint=high == 2**63 - 1)
        rows = np.concatenate((rows, rows[: count // 3]))
        keys, which = np.unique(rows, axis=0, return_inverse=True)
        found, number = occlusion_map.unique_rows(rows, inverse=True)
        assert np.array_equal(keys, found) and np.array_equal(which.ravel(), np.ravel(number))
        assert keys.dtype == found.dtype and np.array_equal(occlusion_map.unique_rows(rows), keys)
