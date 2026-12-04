import pytest
import web.autosave as mod

CASES = [
    ("asv_ime_guard", (1,)),
    ("asv_undo_granularity", (1,)),
    ("asv_version_conflict", (1,)),
    ("asv_empty_guard", (1,)),
    ("asv_fail_truth", (1,)),
    ("asv_local_draft", (1,)),
    ("load_autosave", (1,)),
    ("build_autosave", (1,)),
    ("render_autosave", (1,)),
    ("validate_autosave", (1,)),
    ("metrics_autosave", (1,)),
    ("audit_autosave", (1,)),
    ("fallback_autosave", (1,)),
    ("determinism_autosave", (1,)),
    ("replay_autosave", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
