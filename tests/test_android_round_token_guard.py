import pytest
from database import Database

class RoundStub:
    def android_round_token(self, slot, row=None):
        return f"round-{slot}"

@pytest.mark.parametrize("slot", [1, 2])
@pytest.mark.parametrize("token", [None, "", 123, "stale"])
def test_native_round_token_required(slot, token):
    with pytest.raises(ValueError):
        Database._android_check_round(RoundStub(), slot, token, required=True)

@pytest.mark.parametrize("slot", [1, 2])
def test_valid_round_and_legacy_calls(slot):
    Database._android_check_round(RoundStub(), slot, f"round-{slot}", required=True)
    Database._android_check_round(RoundStub(), slot, None)
    with pytest.raises(ValueError):
        Database._android_check_round(RoundStub(), slot, f"round-{3-slot}")


@pytest.mark.parametrize("slot", [1, 2])
def test_previous_round_token_rejected_after_reopen(slot):
    class ReopenedRound:
        def android_round_token(self, selected_slot, row=None):
            return f"new-round-{selected_slot}"

    db = ReopenedRound()
    with pytest.raises(ValueError):
        Database._android_check_round(db, slot, f"round-{slot}", required=True)
    with pytest.raises(ValueError):
        Database._android_check_round(db, slot, f"new-round-{3-slot}", required=True)
    Database._android_check_round(db, slot, f"new-round-{slot}", required=True)
