"""Provide isolated defaults even when tests call kernel helpers directly."""

import pytest


@pytest.fixture(autouse=True)
def isolate_directory_governance(request, tmp_path):
    root = tmp_path.resolve()
    home = root / "isolated-home"
    home.mkdir()
    # Keep isolation independent of a test's own monkeypatch.undo().
    with pytest.MonkeyPatch.context() as isolation:
        isolation.setenv("COCO_HOME", str(root / "isolated-control-plane"))
        if request.node.name == "test_m351_real_codex_and_agy_managed_workers_end_to_end_no_fake_bin":
            # Live host CLI inference needs real ~/.codex/auth.json & ~/.gemini auth,
            # while still isolating COCO_HOME and COCO_WORKSPACE_HOME inside tmp_path.
            isolation.setenv("COCO_WORKSPACE_HOME", str(root / "isolated-workspace"))
        else:
            isolation.setenv("HOME", str(home))
            # Never inherit a workspace override pointing at a real workspace.
            # The fake HOME supplies the default unless a test provides its own.
            isolation.delenv("COCO_WORKSPACE_HOME", raising=False)
        yield
