from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from hypothesis import settings

from gapcarve import synth
from gapcarve.carve import carve_image
from gapcarve.image import Image
from gapcarve.naive import naive_carve

settings.register_profile("gapcarve", database=None, deadline=None, derandomize=True)
settings.load_profile("gapcarve")


def pytest_configure(config):
    """`--basetemp=.tmp/pytest` needs .tmp, which is gitignored and absent in a clean clone."""
    basetemp = config.option.basetemp
    if basetemp is not None:
        Path(basetemp).parent.mkdir(parents=True, exist_ok=True)


@pytest.fixture(scope="session")
def demo(tmp_path_factory):
    """The seed-133 image carved once, shared by every test that needs it."""
    directory = tmp_path_factory.mktemp("demo")
    image_path, truth_path = synth.write_image(directory)
    truth = synth.Truth.from_json(truth_path.read_text(encoding="utf-8"))
    with Image(image_path, truth.sector_size, truth.cluster_size) as image:
        outcomes = carve_image(image)
        naive = naive_carve(image)
        yield SimpleNamespace(
            image=image,
            path=image_path,
            truth_path=truth_path,
            truth=truth,
            outcomes=outcomes,
            by_offset={o.offset: o for o in outcomes},
            naive=naive,
            naive_by_offset={n.offset: n for n in naive},
        )
