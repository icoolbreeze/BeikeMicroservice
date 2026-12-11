from __future__ import annotations
import pytest
from app.application import archive_vision as vision


def test_other_alias_is_a_valid_non_plan_and_preserves_unknown_features(monkeypatch):
    raw={"image_kind":"other","readability":"no_text","labels":["阳台"]}
    monkeypatch.setattr(vision,"call_vision_chat_completion",lambda *a,**k:(raw,"test-model"))
    result=vision.default_call_model(b"\xff\xd8test")
    assert result is not None
    assert result[:3]==("其他","no_text",["阳台"])
    assert result[3]["image_kind"]=="其他"
    assert raw["image_kind"]=="other"
    derived=vision.derive_labels(*result[:3])
    assert derived.status=="miss" and derived.has_balcony is None


@pytest.mark.parametrize("value",["another_kind","其它_unknown",None,17])
def test_unrecognized_model_kind_is_still_rejected(monkeypatch,value):
    raw={"image_kind":value,"readability":"no_text","labels":[]}
    monkeypatch.setattr(vision,"call_vision_chat_completion",lambda *a,**k:(raw,"test-model"))
    assert vision.default_call_model(b"\xff\xd8test") is None
