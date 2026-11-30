"""
Sideburn Core organizer permissions (SID-236).

Run from the monorepo:
    cd src && pytest ../pretix-sideburn-core/tests/test_permissions.py -v
"""
import pytest

from pretix.base.permissions import get_all_organizer_permissions


@pytest.mark.django_db
def test_denylist_permissions_are_registered():
    perms = get_all_organizer_permissions()
    assert "organizer.sideburn_denylist:read" in perms
    assert "organizer.sideburn_denylist:write" in perms
