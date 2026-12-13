import pytest
from aperture import api, domain, experiments, research_cleanup


@pytest.fixture
def expose_archived(monkeypatch):
    """Exercise historical recipes through their original Research entry points."""

    def expose(*identifiers):
        for module in (domain, api, experiments):
            monkeypatch.setattr(
                module,
                "ARCHIVED_STRATEGIES",
                module.ARCHIVED_STRATEGIES.difference(identifiers),
            )
        for module in (domain, api, experiments, research_cleanup):
            monkeypatch.setattr(
                module,
                "HIDDEN_STRATEGIES",
                module.HIDDEN_STRATEGIES.difference(identifiers),
            )

    return expose
