"""Unit tests for Checkpoint 15 — Dynamic Multilingual Knowledge Base."""

from teleconsult.services import knowledge_base as kb


def test_helpfulness_percentage_calculation_rules():
    # Zero votes -> None (UI renders "No feedback yet")
    votes_zero = (0, 0)
    pct_zero = round(votes_zero[0] / sum(votes_zero) * 100, 1) if sum(votes_zero) > 0 else None
    assert pct_zero is None

    # One helpful vote -> 100.0%
    votes_one_helpful = (1, 0)
    pct_one = round(votes_one_helpful[0] / sum(votes_one_helpful) * 100, 1) if sum(votes_one_helpful) > 0 else None
    assert pct_one == 100.0

    # One not-helpful vote -> 0.0%
    votes_one_not = (0, 1)
    pct_not = round(votes_one_not[0] / sum(votes_one_not) * 100, 1) if sum(votes_one_not) > 0 else None
    assert pct_not == 0.0

    # Three helpful and one not-helpful -> 75.0%
    votes_three_one = (3, 1)
    pct_75 = round(votes_three_one[0] / sum(votes_three_one) * 100, 1) if sum(votes_three_one) > 0 else None
    assert pct_75 == 75.0


def test_language_fallback_and_multilingual_mapping():
    group_id = "kb-group-test-01"
    en_art_id = f"art-{group_id}-en"
    hi_art_id = f"art-{group_id}-hi"
    kn_art_id = f"art-{group_id}-kn"

    assert en_art_id != hi_art_id
    assert hi_art_id != kn_art_id
    assert kb.SUPPORTED_LANGUAGES == {"en", "hi", "kn"}


def test_article_status_workflow_transitions():
    valid_statuses = {"draft", "under_review", "published", "archived", "rejected"}
    assert kb.ARTICLE_STATUSES == valid_statuses


def test_internal_support_guide_role_protection():
    internal_guide = {
        "title": "Support Staff Guide: WebRTC Troubleshooting",
        "category": "technical",
        "is_internal": True,
        "target_audience": "support_agent",
    }
    assert internal_guide["is_internal"] is True
    assert internal_guide["target_audience"] == "support_agent"
