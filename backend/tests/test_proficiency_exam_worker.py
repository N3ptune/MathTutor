import asyncio
import json

import httpx
import pytest

from app.workers import proficiency_exam_worker as worker

QUESTIONS = [
    {"examResponseId": 100 + i, "examQuestionId": i, "question": f"Question {i}"} for i in range(1, 6)
]


@pytest.fixture
def exam(monkeypatch):
    """A fake open attempt with five questions, graded by a fake AI that accepts the answer "right"."""
    state = {
        "attempt": {"examAttemptId": 9, "sectionId": 3, "completedAt": None},
        "questions": [dict(q) for q in QUESTIONS],
        "claimable": True,
        "claims": 0,
        "releases": 0,
        "graded_calls": [],
        "saved_responses": None,
        "saved_score": None,
        "passed_sections": [],
        "fail_grading": False,
    }

    async def get_attempt(user_id, attempt_id):
        return state["attempt"]

    async def get_questions(user_id, attempt_id):
        return state["questions"]

    async def claim(user_id, attempt_id):
        state["claims"] += 1
        return state["claimable"]

    async def release(user_id, attempt_id):
        state["releases"] += 1

    async def grade(question, answer):
        if state["fail_grading"]:
            raise RuntimeError("AI is down")
        state["graded_calls"].append(question)
        return {"is_correct": answer == "right", "feedback": "ok"}

    async def save_responses(graded):
        state["saved_responses"] = graded

    async def save_score(user_id, attempt_id, score, passed):
        state["saved_score"] = (score, passed)

    async def mark_passed(user_id, section_id, token):
        state["passed_sections"].append(section_id)

    monkeypatch.setattr(worker, "_get_attempt", get_attempt)
    monkeypatch.setattr(worker, "_get_attempt_questions", get_questions)
    monkeypatch.setattr(worker, "_claim_attempt", claim)
    monkeypatch.setattr(worker, "_release_attempt", release)
    monkeypatch.setattr(worker, "_grade_answer", grade)
    monkeypatch.setattr(worker, "_save_graded_responses", save_responses)
    monkeypatch.setattr(worker, "_save_attempt_score", save_score)
    monkeypatch.setattr(worker, "mark_exam_passed", mark_passed)
    return state


def submit(answers):
    return asyncio.run(worker.submit_exam_attempt(7, 9, answers, "token"))


def submit_error(answers):
    with pytest.raises(worker.ExamSubmitError) as info:
        submit(answers)
    return info.value


def test_all_correct_passes(exam):
    result = submit([{"examQuestionId": q["examQuestionId"], "answer": "right"} for q in QUESTIONS])

    assert result["score"] == 1.0
    assert result["passed"] is True
    assert exam["passed_sections"] == [3]


def test_one_correct_answer_alone_fails(exam):
    result = submit([{"examQuestionId": 1, "answer": "right"}])

    assert result["score"] == pytest.approx(1 / 5)
    assert result["passed"] is False
    assert exam["saved_score"] == (pytest.approx(0.2), False)
    assert exam["passed_sections"] == []


def test_unanswered_questions_are_wrong_and_not_sent_to_the_ai(exam):
    result = submit([
        {"examQuestionId": 1, "answer": "right"},
        {"examQuestionId": 2, "answer": "   "},
    ])

    assert exam["graded_calls"] == ["Question 1"]
    assert [f["examQuestionId"] for f in result["feedback"]] == [1, 2, 3, 4, 5]
    assert [f["isCorrect"] for f in result["feedback"]] == [True, False, False, False, False]
    assert [r["examResponseId"] for r in exam["saved_responses"]] == [101, 102, 103, 104, 105]


def test_grades_against_the_attempts_own_question_text(exam):
    submit([{"examQuestionId": 3, "answer": "right"}])

    assert exam["graded_calls"] == ["Question 3"]


def test_four_of_five_meets_the_threshold(exam):
    answers = [{"examQuestionId": i, "answer": "right"} for i in (1, 2, 3, 4)]
    answers.append({"examQuestionId": 5, "answer": "wrong"})

    result = submit(answers)

    assert result["score"] == pytest.approx(0.8)
    assert result["passed"] is True


def test_rejects_question_not_on_the_attempt(exam):
    err = submit_error([{"examQuestionId": 99, "answer": "right"}])

    assert err.status_code == 400
    assert exam["claims"] == 0
    assert exam["graded_calls"] == []


def test_rejects_duplicate_answers(exam):
    err = submit_error([
        {"examQuestionId": 1, "answer": "right"},
        {"examQuestionId": 1, "answer": "right"},
    ])

    assert err.status_code == 400
    assert exam["claims"] == 0


def test_rejects_attempt_that_is_not_the_callers(exam):
    exam["attempt"] = None

    assert submit_error([]).status_code == 404


def test_rejects_already_submitted_attempt(exam):
    exam["attempt"]["completedAt"] = "2026-12-18T00:00:00+00:00"

    err = submit_error([{"examQuestionId": 1, "answer": "right"}])

    assert err.status_code == 409
    assert exam["graded_calls"] == []


def test_rejects_when_a_concurrent_submit_claimed_it_first(exam):
    exam["claimable"] = False

    err = submit_error([{"examQuestionId": 1, "answer": "right"}])

    assert err.status_code == 409
    assert exam["graded_calls"] == []
    assert exam["saved_score"] is None


def test_rejects_attempt_with_no_recorded_questions(exam):
    exam["questions"] = []

    assert submit_error([{"examQuestionId": 1, "answer": "right"}]).status_code == 409


def test_failed_grading_reopens_the_attempt(exam):
    exam["fail_grading"] = True

    with pytest.raises(RuntimeError):
        submit([{"examQuestionId": 1, "answer": "right"}])

    assert exam["releases"] == 1
    assert exam["saved_score"] is None


def test_start_records_each_question_on_the_attempt(monkeypatch):
    bank = [{"examQuestionId": i, "question": f"Q{i}"} for i in range(1, 9)]
    posts = {}

    async def get_bank(section_id, token):
        return list(bank)

    def handler(request):
        posts[request.url.path] = json.loads(request.content)
        if request.url.path.endswith("/proficiency_exam_attempt"):
            return httpx.Response(201, json=[{"examAttemptId": 9}])
        return httpx.Response(201)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(worker, "_get_question_bank", get_bank)
    monkeypatch.setattr(worker.httpx, "AsyncClient", lambda: real_client(transport=httpx.MockTransport(handler)))

    result = asyncio.run(worker.start_exam_attempt(7, 3, "token"))

    placeholders = posts["/rest/v1/proficiency_exam_response"]
    assert len(placeholders) == worker.EXAM_QUESTIONS_PER_ATTEMPT
    assert placeholders == [
        {"examAttemptId": 9, "userId": 7, "examQuestionId": q["examQuestionId"]} for q in result["questions"]
    ]


def test_claim_only_matches_an_open_attempt_of_the_caller(monkeypatch):
    urls = []

    def handler(request):
        urls.append(str(request.url))
        return httpx.Response(200, json=[{"examAttemptId": 9}])

    real_client = httpx.AsyncClient
    monkeypatch.setattr(worker.httpx, "AsyncClient", lambda: real_client(transport=httpx.MockTransport(handler)))

    assert asyncio.run(worker._claim_attempt(7, 9)) is True
    assert "examAttemptId=eq.9" in urls[0]
    assert "userId=eq.7" in urls[0]
    assert "completedAt=is.null" in urls[0]
