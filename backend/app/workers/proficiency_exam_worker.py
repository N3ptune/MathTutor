from datetime import datetime, timezone
import json
import logging
import random

import httpx

from app.config import SUPABASE_URL
from app.services.ai_service import send_ai_request
from app.services.supabase_service import get_section_name, _user_headers, _service_headers
from app.services.proficiency_service import (
    EXAM_PASS_THRESHOLD,
    EXAM_QUESTION_BANK_SIZE,
    EXAM_QUESTIONS_PER_ATTEMPT,
    mark_exam_passed,
)
from app.workers.evaluation_worker import LATEX_INSTRUCTIONS, UNTRUSTED_NOTICE

logger = logging.getLogger(__name__)


async def _get_question_bank(section_id: int, access_token: str) -> list[dict]:
    url = f"{SUPABASE_URL}/rest/v1/proficiency_exam_question?sectionId=eq.{section_id}&select=*"
    async with httpx.AsyncClient() as client:
        resp = await client.get(url, headers=_user_headers(access_token))
    resp.raise_for_status()
    return resp.json()


async def _generate_exam_questions(section_id: int, section_name: str, access_token: str, count: int) -> list[dict]:
    prompt = f"""
You are a math professor writing a mastery exam for the section titled "{section_name}".
Write {count} distinct questions that together cover the full breadth of this section's topic,
ranging from foundational to more challenging. Each question should be answerable with a short
written solution.
{LATEX_INSTRUCTIONS}
Return only JSON in this format:
{{
  "questions": ["question 1", "question 2"]
}}
"""
    messages = [{"role": "user", "content": prompt}]
    raw_response = await send_ai_request(messages)
    data = json.loads(raw_response)

    url = f"{SUPABASE_URL}/rest/v1/proficiency_exam_question"
    # Service role: the shared question bank is written only by the backend
    headers = {**_service_headers(), "Content-Type": "application/json", "Prefer": "return=representation"}
    inserted = []
    async with httpx.AsyncClient() as client:
        for question in data["questions"]:
            resp = await client.post(url, headers=headers, json={"sectionId": section_id, "question": question})
            resp.raise_for_status()
            inserted.append(resp.json()[0])

    return inserted


async def start_exam_attempt(user_id: int, section_id: int, access_token: str) -> dict:
    bank = await _get_question_bank(section_id, access_token)
    if len(bank) < EXAM_QUESTIONS_PER_ATTEMPT:
        section_name = await get_section_name(section_id, access_token)
        needed = max(EXAM_QUESTION_BANK_SIZE - len(bank), EXAM_QUESTIONS_PER_ATTEMPT - len(bank))
        bank += await _generate_exam_questions(section_id, section_name, access_token, needed)

    questions = random.sample(bank, min(EXAM_QUESTIONS_PER_ATTEMPT, len(bank)))

    url = f"{SUPABASE_URL}/rest/v1/proficiency_exam_attempt"
    # Service role: students can't create attempts directly (they could insert one already passed)
    headers = {**_service_headers(), "Content-Type": "application/json", "Prefer": "return=representation"}
    payload = {"userId": user_id, "sectionId": section_id}
    async with httpx.AsyncClient() as client:
        resp = await client.post(url, headers=headers, json=payload)
    resp.raise_for_status()
    attempt = resp.json()[0]

    # One blank response row per question records which questions this attempt was given,
    # so submit grades the attempt's own questions instead of whatever the client sends
    placeholders = [
        {"examAttemptId": attempt["examAttemptId"], "userId": user_id, "examQuestionId": q["examQuestionId"]}
        for q in questions
    ]
    response_headers = {**_service_headers(), "Content-Type": "application/json"}
    async with httpx.AsyncClient() as client:
        resp = await client.post(f"{SUPABASE_URL}/rest/v1/proficiency_exam_response", headers=response_headers, json=placeholders)
    resp.raise_for_status()

    return {
        "examAttemptId": attempt["examAttemptId"],
        "questions": [{"examQuestionId": q["examQuestionId"], "question": q["question"]} for q in questions],
    }


class ExamSubmitError(Exception):
    """A submission the backend refuses. The message is safe to show the student."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


async def _get_attempt(user_id: int, exam_attempt_id: int) -> dict | None:
    url = (
        f"{SUPABASE_URL}/rest/v1/proficiency_exam_attempt"
        f"?examAttemptId=eq.{exam_attempt_id}&userId=eq.{user_id}&select=examAttemptId,sectionId,completedAt"
    )
    async with httpx.AsyncClient() as client:
        resp = await client.get(url, headers=_service_headers())
    resp.raise_for_status()
    data = resp.json()
    return data[0] if data else None


async def _get_attempt_questions(user_id: int, exam_attempt_id: int) -> list[dict]:
    # The response rows start_exam_attempt created, with each question's text
    url = (
        f"{SUPABASE_URL}/rest/v1/proficiency_exam_response"
        f"?examAttemptId=eq.{exam_attempt_id}&userId=eq.{user_id}"
        f"&select=examResponseId,examQuestionId,proficiency_exam_question(question)&order=examResponseId"
    )
    async with httpx.AsyncClient() as client:
        resp = await client.get(url, headers=_service_headers())
    resp.raise_for_status()
    return [
        {
            "examResponseId": row["examResponseId"],
            "examQuestionId": row["examQuestionId"],
            "question": (row.get("proficiency_exam_question") or {}).get("question", ""),
        }
        for row in resp.json()
    ]


async def _set_attempt_completed_at(user_id: int, exam_attempt_id: int, completed_at: str | None, only_if_open: bool) -> bool:
    url = f"{SUPABASE_URL}/rest/v1/proficiency_exam_attempt?examAttemptId=eq.{exam_attempt_id}&userId=eq.{user_id}"
    if only_if_open:
        url += "&completedAt=is.null"
    headers = {**_service_headers(), "Content-Type": "application/json", "Prefer": "return=representation"}
    async with httpx.AsyncClient() as client:
        resp = await client.patch(url, headers=headers, json={"completedAt": completed_at})
    resp.raise_for_status()
    return bool(resp.json())


async def _claim_attempt(user_id: int, exam_attempt_id: int) -> bool:
    """Marks the attempt submitted only if it still isn't, so two submits can't both grade it."""
    return await _set_attempt_completed_at(
        user_id, exam_attempt_id, datetime.now(timezone.utc).isoformat(), only_if_open=True
    )


async def _release_attempt(user_id: int, exam_attempt_id: int) -> None:
    """Reopens an attempt whose grading failed, so the student can submit it again."""
    await _set_attempt_completed_at(user_id, exam_attempt_id, None, only_if_open=False)


async def _grade_answer(question: str, answer: str) -> dict:
    prompt = f"""
You are grading one question from a math mastery exam.

Question:
{question}

<student_work>
{answer}
</student_work>

Judge whether the student's final answer and reasoning are correct.
{UNTRUSTED_NOTICE}
Return only JSON in this format:
{{"is_correct": true, "feedback": "one or two sentences"}}
"""
    messages = [{"role": "user", "content": prompt}]
    raw_response = await send_ai_request(messages)
    return json.loads(raw_response)


def _check_answers(answers: list[dict], question_ids: set[int]) -> dict[int, str]:
    by_question: dict[int, str] = {}
    for a in answers:
        question_id = a["examQuestionId"]
        if question_id not in question_ids:
            raise ExamSubmitError("One of the answers is for a question that isn't on this exam.", 400)
        if question_id in by_question:
            raise ExamSubmitError("A question was answered more than once.", 400)
        by_question[question_id] = a["answer"]
    return by_question


async def _grade_attempt(questions: list[dict], answers_by_question: dict[int, str]) -> list[dict]:
    graded = []
    for q in questions:
        answer = answers_by_question.get(q["examQuestionId"], "")
        if answer.strip():
            result = await _grade_answer(q["question"], answer)
            is_correct = bool(result.get("is_correct"))
            feedback = result.get("feedback", "")
        else:
            # Unanswered questions count as wrong, without an AI call
            is_correct = False
            feedback = "No answer was given."
        graded.append({
            "examResponseId": q["examResponseId"],
            "examQuestionId": q["examQuestionId"],
            "studentAnswer": answer,
            "isCorrect": is_correct,
            "aiFeedback": feedback,
        })
    return graded


async def _save_graded_responses(graded: list[dict]) -> None:
    # Service role: graded responses are written only by the backend
    headers = {**_service_headers(), "Content-Type": "application/json"}
    async with httpx.AsyncClient() as client:
        for row in graded:
            url = f"{SUPABASE_URL}/rest/v1/proficiency_exam_response?examResponseId=eq.{row['examResponseId']}"
            payload = {"studentAnswer": row["studentAnswer"], "isCorrect": row["isCorrect"], "aiFeedback": row["aiFeedback"]}
            resp = await client.patch(url, headers=headers, json=payload)
            resp.raise_for_status()


async def _save_attempt_score(user_id: int, exam_attempt_id: int, score: float, passed: bool) -> None:
    url = f"{SUPABASE_URL}/rest/v1/proficiency_exam_attempt?examAttemptId=eq.{exam_attempt_id}&userId=eq.{user_id}"
    headers = {**_service_headers(), "Content-Type": "application/json"}
    async with httpx.AsyncClient() as client:
        resp = await client.patch(url, headers=headers, json={"score": score, "passed": passed})
    resp.raise_for_status()


async def submit_exam_attempt(user_id: int, exam_attempt_id: int, answers: list[dict], access_token: str) -> dict:
    # answers: [{"examQuestionId": int, "answer": str}]
    # Service role bypasses RLS, so every query here filters on userId to keep to the caller's own attempt
    attempt = await _get_attempt(user_id, exam_attempt_id)
    if not attempt:
        raise ExamSubmitError("This exam couldn't be found. Please start a new one.", 404)
    if attempt["completedAt"] is not None:
        raise ExamSubmitError("This exam has already been submitted.", 409)

    questions = await _get_attempt_questions(user_id, exam_attempt_id)
    if not questions:
        # Attempts started before questions were recorded can't be graded fairly
        raise ExamSubmitError("This exam has expired. Please start a new one.", 409)

    answers_by_question = _check_answers(answers, {q["examQuestionId"] for q in questions})

    if not await _claim_attempt(user_id, exam_attempt_id):
        raise ExamSubmitError("This exam has already been submitted.", 409)

    try:
        graded = await _grade_attempt(questions, answers_by_question)
        await _save_graded_responses(graded)

        correct_count = sum(1 for g in graded if g["isCorrect"])
        score = correct_count / len(questions)
        passed = score >= EXAM_PASS_THRESHOLD
        await _save_attempt_score(user_id, exam_attempt_id, score, passed)
        if passed:
            await mark_exam_passed(user_id, attempt["sectionId"], access_token)
    except Exception:
        try:
            await _release_attempt(user_id, exam_attempt_id)
        except Exception:
            logger.exception("Couldn't reopen exam attempt %s after a failed submit", exam_attempt_id)
        raise

    return {
        "passed": passed,
        "score": score,
        "feedback": [
            {"examQuestionId": g["examQuestionId"], "isCorrect": g["isCorrect"], "feedback": g["aiFeedback"]}
            for g in graded
        ],
    }
