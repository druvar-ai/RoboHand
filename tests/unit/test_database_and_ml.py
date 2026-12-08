"""Unit tests for SQLite migrations, repositories, and PyTorch ML pipeline."""

from __future__ import annotations

from pathlib import Path

import pytest
import torch

from core.geometry.strokes import Point2D, VectorStroke
from core.handwriting.features import HandwritingFeatures
from database.base import create_session_factory, create_sqlite_engine
from database.migrations import get_schema_version, run_migrations
from database.repositories import DatabaseRepository
from ml.inference.pipeline import HandwritingMLInferencePipeline
from ml.models.style_encoder import StyleConditionedTrajectoryNet
from ml.training.adapter import features_to_style_tensor


@pytest.mark.unit
def test_database_migrations_and_repository_crud(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    engine = create_sqlite_engine(db_path)
    ver = run_migrations(engine)
    assert ver == 5
    assert get_schema_version(engine) == 5

    repo = DatabaseRepository(create_session_factory(engine))
    proj = repo.create_project("Proj A", str(tmp_path / "proj_a"), description="Unit test")
    assert proj.id > 0

    prof = repo.upsert_handwriting_profile(
        name="Style1",
        profile_json_path=str(tmp_path / "style1.json"),
        features={"slant_angle_deg": 5.0},
        overall_confidence=0.8,
        template_count=1,
    )
    count = repo.replace_profile_templates(
        prof.id,
        [
            {
                "character": "a",
                "variant_index": 0,
                "stroke_count": 1,
                "width_norm": 0.5,
                "height_norm": 0.6,
                "confidence": 0.8,
                "is_inferred": True,
                "strokes": [{"points": [{"x": 0.0, "y": 0.0}, {"x": 0.4, "y": -0.5}]}],
            }
        ],
    )
    assert count == 1
    assert len(repo.list_profile_templates(prof.id)) == 1

    repo.set_setting("ui_theme", "light")
    assert repo.get_setting("ui_theme") == "light"
    engine.dispose()


@pytest.mark.unit
def test_ml_model_forward_and_honest_checkpoint_fallback(tmp_path: Path) -> None:
    model = StyleConditionedTrajectoryNet()
    stroke_tensor = torch.zeros((1, 32, 2), dtype=torch.float32)
    style_tensor = features_to_style_tensor(HandwritingFeatures())
    residual, conf = model(stroke_tensor, style_tensor)
    assert residual.shape == (1, 32, 2)
    assert 0.0 <= float(conf.item()) <= 1.0

    # Empty checkpoints dir must transparently fall back to geometry without faking checkpoints
    pipeline = HandwritingMLInferencePipeline(tmp_path / "empty_ckpt")
    assert not pipeline.is_neural_model_ready
    s = VectorStroke(points=[Point2D(x=0.0, y=0.0), Point2D(x=1.0, y=-0.5)])
    res = pipeline.refine_strokes([s], HandwritingFeatures(), enabled=True)
    assert res.used_neural_model is False
    assert len(res.strokes) == 1
