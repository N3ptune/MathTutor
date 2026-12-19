import pytest
from fastapi.testclient import TestClient

from app.auth import require_user
from app.main import app
from app.routers import proficiency_router
from app.workers.proficiency_exam_worker import ExamSubmitError


@pytest.fixture
def client(monkeypatch):
    async def fake_user():
        return {"id": "auth-uid", "access_token": "token"}

    async def fake_app_user_id(access_token, auth_uid):
        return 7

    monkeypatch.setattr(proficiency_router, "get_app_user_id", fake_app_user_id)
    app.dependency_overrides[require_user] = fake_user
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_refused_submit_returns_its_status_and_message(client, monkeypatch):
    async def refuse(user_id, attempt_id, answers, token):
        raise ExamSubmitError("This exam has already been submitted.", 409)

    monkeypatch.setattr(proficiency_router, "submit_exam_attempt", refuse)

    resp = client.post("/api/proficiency/exam/submit", json={"examAttemptId": 9, "answers": []})

    assert resp.status_code == 409
    assert resp.json()["detail"] == "This exam has already been submitted."


def test_unexpected_submit_failure_is_still_a_500(client, monkeypatch):
    async def crash(user_id, attempt_id, answers, token):
        raise RuntimeError("boom")

    monkeypatch.setattr(proficiency_router, "submit_exam_attempt", crash)

    resp = client.post("/api/proficiency/exam/submit", json={"examAttemptId": 9, "answers": []})

    assert resp.status_code == 500
